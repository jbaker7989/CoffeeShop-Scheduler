"""FastAPI-compatible auth routes for CS-061a (F61 AC2).

Four auth endpoints, two transports, no crossover, plus a public JWKS document:

* ``POST /auth/login`` / ``POST /auth/refresh`` — programmatic/bearer. JSON request **and**
  JSON response; the access and refresh tokens travel in the body. No cookie is set or read.
* ``POST /auth/browser/login`` / ``POST /auth/browser/refresh`` — browser sessions. **Both**
  tokens are delivered only as ``HttpOnly; Secure; SameSite`` cookies — the refresh cookie
  scoped to ``Path=/auth/browser``, the short-lived access cookie to ``Path=/`` so later
  requests can present it without JavaScript ever touching a token (XSS defence). The
  response body carries token metadata (``token_type``/``expires_in``) only — never a token.
  The browser refresh route reads the refresh **cookie** only; a request that also carries a
  body is rejected as mixed transport rather than silently accepted.
* ``GET /.well-known/jwks.json`` — the public verification keys (kid-indexed) so a verifier
  can validate access tokens across a key rotation. Public key material only.

Keeping the programmatic and browser paths separate lets CS-070 enforce CSRF and
token-exposure rules on each independently. Route handlers hold no security policy; they
translate transport to/from :class:`~auth.service.TenantAuthService` and map its errors to
HTTP status. No raw token is ever logged.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from fastapi import APIRouter, Cookie, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field

from .jwt import ACCESS_TOKEN_TTL_SECONDS
from .reset import PasswordResetError
from .service import AuthenticationError, IssuedTokens, TenantAuthService
from .tokens import MAX_REFRESH_TOKEN_BYTES, REFRESH_TOKEN_TTL_SECONDS


@dataclass(frozen=True)
class BrowserCookieConfig:
    """Cookie attributes for the browser transport.

    The refresh cookie is path-scoped to ``/auth/browser`` so it is only ever sent to the
    browser refresh route. The access cookie is scoped to ``/`` so every API request can
    present it, and is short-lived (access-token TTL) so a stolen cookie expires fast.
    """

    refresh_name: str = "refresh_token"
    refresh_path: str = "/auth/browser"
    access_name: str = "access_token"
    access_path: str = "/"
    secure: bool = True
    httponly: bool = True
    samesite: str = "strict"
    refresh_max_age: int = REFRESH_TOKEN_TTL_SECONDS
    access_max_age: int = ACCESS_TOKEN_TTL_SECONDS


class LoginRequest(BaseModel):
    # extra="forbid": reject unknown fields rather than ignore them; bounded lengths cap
    # input size so a crafted giant field cannot force wasted work.
    model_config = ConfigDict(extra="forbid")
    tenant_slug: str = Field(min_length=1, max_length=255)
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=1024)


class RefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    refresh_token: str = Field(min_length=1, max_length=MAX_REFRESH_TOKEN_BYTES)


class PasswordResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_slug: str = Field(min_length=1, max_length=255)
    email: str = Field(min_length=3, max_length=320)


class PasswordResetRedeem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    secret: str = Field(min_length=1, max_length=8192)
    new_password: str = Field(min_length=8, max_length=1024)


class TokenResponse(BaseModel):
    """Programmatic/bearer response: carries both tokens in the body."""

    access_token: str
    token_type: str
    expires_in: int
    refresh_token: str


class BrowserTokenResponse(BaseModel):
    """Browser response: token *metadata* only. Both tokens are cookie-borne and
    deliberately absent from the body, so no token is ever reachable from JavaScript."""

    token_type: str
    expires_in: int


def _json_body(tokens: IssuedTokens) -> TokenResponse:
    return TokenResponse(
        access_token=tokens.access_token,
        token_type=tokens.token_type,
        expires_in=tokens.expires_in,
        refresh_token=tokens.refresh_token,
    )


def _browser_body(tokens: IssuedTokens) -> BrowserTokenResponse:
    return BrowserTokenResponse(token_type=tokens.token_type, expires_in=tokens.expires_in)


def _set_cookie(response: Response, *, name: str, value: str, path: str, max_age: int, cfg: BrowserCookieConfig) -> None:
    response.set_cookie(
        key=name,
        value=value,
        max_age=max_age,
        path=path,
        secure=cfg.secure,
        httponly=cfg.httponly,
        samesite=cfg.samesite,
    )


def _browser_cookie_config(request: Request, cfg: BrowserCookieConfig) -> BrowserCookieConfig:
    # CS-113: this prefix comes only from the canonical tenant resolver, never browser input.
    prefix = request.scope.get("tenant_path_prefix", "")
    return replace(cfg, refresh_path=f"{prefix}{cfg.refresh_path}") if prefix else cfg


def _set_browser_cookies(response: Response, tokens: IssuedTokens, cfg: BrowserCookieConfig) -> None:
    _set_cookie(response, name=cfg.refresh_name, value=tokens.refresh_token, path=cfg.refresh_path, max_age=cfg.refresh_max_age, cfg=cfg)
    # Access cookie tracks the token's real lifetime (expires_in), never longer.
    _set_cookie(response, name=cfg.access_name, value=tokens.access_token, path=cfg.access_path, max_age=tokens.expires_in, cfg=cfg)


def cookie_pair_count(request: Request, name: str) -> int:
    """Count raw pairs because Request.cookies collapses duplicate credential names."""
    count = 0
    for header in request.headers.getlist("cookie"):
        for pair in header.split(";"):
            cookie_name, separator, _ = pair.strip().partition("=")
            if separator and cookie_name == name:
                count += 1
    return count


def _client_ip(request: Request) -> str:
    """Use the CS-070 middleware's trusted boundary, never raw XFF here."""
    trusted = request.scope.get("client_ip")
    if isinstance(trusted, str) and trusted:
        return trusted
    return request.client.host if request.client is not None else "0.0.0.0"


def _route_slug(request: Request, supplied_slug: str) -> str:
    """The CS-070 authority/path wins over a legacy login-body slug.

    The body field remains temporarily for JSON compatibility, but cannot select
    or override the tenant whenever the gateway routing middleware is active.
    """
    route = request.scope.get("tenant_route")
    return route.slug if route is not None else supplied_slug


def create_auth_router(
    service: TenantAuthService, *, cookie_config: BrowserCookieConfig | None = None
) -> APIRouter:
    """Build the auth router bound to ``service``."""
    cfg = cookie_config or BrowserCookieConfig()
    router = APIRouter()

    @router.post("/auth/login", response_model=TokenResponse)
    def login(body: LoginRequest, request: Request) -> TokenResponse:
        try:
            tokens = service.login_json(
                tenant_slug=_route_slug(request, body.tenant_slug), email=body.email, password=body.password,
                client_ip=_client_ip(request),
            )
        except AuthenticationError:
            raise _unauthorized() from None
        return _json_body(tokens)

    @router.post("/auth/refresh", response_model=TokenResponse)
    def refresh(body: RefreshRequest, request: Request) -> TokenResponse:
        try:
            tokens = service.refresh_json(refresh_token=body.refresh_token, client_ip=_client_ip(request))
        except AuthenticationError:
            raise _unauthorized() from None
        return _json_body(tokens)

    @router.post("/auth/browser/login", response_model=BrowserTokenResponse)
    def browser_login(body: LoginRequest, response: Response, request: Request) -> BrowserTokenResponse:
        try:
            tokens = service.login_browser(
                tenant_slug=_route_slug(request, body.tenant_slug), email=body.email, password=body.password,
                client_ip=_client_ip(request),
            )
        except AuthenticationError:
            raise _unauthorized() from None
        _set_browser_cookies(response, tokens, _browser_cookie_config(request, cfg))
        return _browser_body(tokens)

    @router.post("/auth/browser/refresh", response_model=BrowserTokenResponse)
    async def browser_refresh(
        request: Request,
        response: Response,
        refresh_token: str | None = Cookie(default=None, alias=cfg.refresh_name),
    ) -> BrowserTokenResponse:
        # Cookie-only: a request that also carries a body is mixed transport (e.g. a valid
        # cookie plus a body refresh_token) and is rejected, not silently honoured.
        if (await request.body()).strip():
            raise _mixed_transport()
        if cookie_pair_count(request, cfg.refresh_name) != 1 or not refresh_token:
            raise _unauthorized()
        try:
            tokens = service.refresh_browser(refresh_token=refresh_token, client_ip=_client_ip(request))
        except AuthenticationError:
            raise _unauthorized() from None
        _set_browser_cookies(response, tokens, _browser_cookie_config(request, cfg))
        return _browser_body(tokens)

    @router.post("/auth/browser/password-reset/request")
    def password_reset_request(body: PasswordResetRequest, request: Request) -> dict:
        # Generic response (never reveal whether the account exists). In production the reset code is
        # emailed; the code is returned in the response ONLY when AUTH_DEV_RETURN_RESET_CODE=1, which
        # the local dev launcher sets and production never does (no email transport in the demo).
        import os

        before = len(service.sent_reset_secrets)
        service.request_password_reset(tenant_slug=_route_slug(request, body.tenant_slug), email=body.email)
        result: dict = {"ok": True}
        if os.environ.get("AUTH_DEV_RETURN_RESET_CODE") == "1" and len(service.sent_reset_secrets) > before:
            result["dev_reset_code"] = service.sent_reset_secrets[-1]
        return result

    @router.post("/auth/browser/password-reset/redeem")
    def password_reset_redeem(body: PasswordResetRedeem) -> dict:
        try:
            service.redeem_password_reset(secret=body.secret, new_password=body.new_password)
        except PasswordResetError:
            raise _unauthorized() from None
        return {"ok": True}

    @router.get("/.well-known/jwks.json")
    def jwks() -> dict:
        # Public verification keys only; the private signing key never leaves the process.
        return service.public_jwks()

    return router


def _unauthorized() -> HTTPException:
    # One opaque 401 for every auth failure (bad credentials, replay, expired). Replay is a
    # subclass of AuthenticationError, so both JSON and browser routes catch it here; the
    # detail never names which check failed and never echoes a token.
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="authentication failed")


def _mixed_transport() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="browser refresh accepts the refresh cookie only; a request body is not permitted",
    )
