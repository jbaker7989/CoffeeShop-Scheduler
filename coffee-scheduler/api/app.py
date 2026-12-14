"""Same-origin API gateway for the manager UI, on the CS-061a auth boundary.

BUG-035 cutover: the reachable gateway now mounts the CS-061a auth router (RS256 access
tokens, opaque rotating refresh, JSON vs browser transports) and its JWKS, and authenticates
protected endpoints from *validated, reconciled* CS-061a claims. The legacy CS-030 demo
``POST /auth/login`` (HS256 ``session`` cookie, ``DEMO_MANAGER_*`` credentials) is removed —
exactly one production handler owns each ``/auth/*`` route, and no duplicate ``/auth/login``
exists for Starlette to shadow.

CS-070 resolves tenant context from the validated public authority/path before authentication;
the reconciled access-token tenant must then match that immutable route.  Request body, query,
cookie, forwarding, or JWT claims cannot select or override the routed tenant.  Protected reads
then open an RLS transaction with that resolved-and-bound identity.

CS-030 compatibility: the Next.js manager shell still authenticates with the legacy ``session``
cookie; migrating it to the CS-061a browser ``access_token`` cookie is CS-070 (frontend session
UX + CSRF/CORS), tracked separately. This change fixes the backend boundary without weakening any
CS-061a contract.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import asynccontextmanager, suppress
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Annotated, Any
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Path, Query, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from opentelemetry.trace import SpanKind
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from starlette.datastructures import Headers

from agents.explanation.grounding import ShiftNotFound
from agents.explanation.model import AnthropicExplainer
from agents.explanation.service import Explanation, explain_assignment
from auth.api import BrowserCookieConfig, _set_browser_cookies, create_auth_router
from auth.ratelimit import LoginAttemptKey
from auth.repository import OnboardingConflictError
from auth.service import (
    AuthenticationError,
    InvitationError,
    InvitationPermissionError,
    Principal,
    TenantAuthService,
    TenantSuspendedError,
)
from compliance.expiry import UPCOMING_EXPIRY_DAYS
from otel.boundary import boundary_span, incoming_context, mark_error

from .attendance_request import CorrectionRequest, PunchRequest, UnscheduledApprovalDecision
from .auth_gateway import ACCESS_COOKIE_NAME, build_auth_service_from_env, extract_access_credential
from .availability import AvailabilityQuery, AvailabilityReplacement, EmployeeAvailability
from .callouts import CalloutReceipt, CalloutReport
from .config import gateway_cors_origins_from_env
from .credentials_request import CredentialCreate
from .employee_schedule import EmployeeSchedule, ScheduleWeekQuery
from .onboarding import (
    EmailNotVerifiedError,
    InvalidSignupError,
    OnboardingError,
    OnboardingService,
    ProvisioningError,
    VerificationError,
)
from .open_shift_claims import ClaimDecision, ClaimQuoteUpdate, ClaimRequest
from .open_shifts import OpenShiftCreate, OpenShiftPost, OpenShiftSolverPost
from .routing import TenantResolver, TenantRoutingConfig, TenantRoutingMiddleware
from .schedule_edit_request import AssignmentAdd, AssignmentSpan, parse_assignment_id, parse_revision
from .schedule_publish import ReviewedPublication
from .time_off_request import TimeOffCreate, TimeOffDecision

if TYPE_CHECKING:
    from .db import GatewayDatabase

BROWSER_REFRESH_COOKIE = "refresh_token"
BROWSER_REFRESH_PATH = "/auth/browser"

class InvitationCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=3, max_length=320)
    role: str = Field(min_length=1, max_length=32)
class InvitationAcceptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=1, max_length=4096)
    password: str = Field(min_length=1, max_length=1024)
    display_name: str | None = Field(default=None, max_length=255)


class SignupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slug: str = Field(min_length=1, max_length=63)
    name: str = Field(min_length=1, max_length=255)
    jurisdiction: str = Field(min_length=1, max_length=128)
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=1024)
    timezone: str = Field(default="America/New_York", min_length=1, max_length=128)


class VerifyEmailRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=1, max_length=4096)

class _GatewayRequestSpan:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        with boundary_span(
            "http.server.request", SpanKind.SERVER, "manager-gateway", "request",
            parent=incoming_context(Headers(scope=scope)),
        ) as span:
            async def observe_response(message):
                if message["type"] == "http.response.start" and message["status"] >= 400:
                    mark_error(span)
                await send(message)

            await self.app(scope, receive, observe_response)


def current_principal(request: Request) -> Principal:
    """Resolve the authenticated identity and bind it to the tenant route."""
    token = extract_access_credential(request)
    if token is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized")
    try:
        principal = request.app.state.auth_service.authorize_access_request(token)
    except TenantSuspendedError:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden") from None
    except AuthenticationError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized") from None
    route = request.scope.get("tenant_route")
    if route is not None and principal.tenant_id != route.tenant_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
    return principal


def require_employee():
    """Require a staff principal bound to a roster employee."""
    def dependency(principal: Principal = Depends(current_principal)) -> Principal:
        if principal.role != "staff" or principal.employee_id is None:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
        return principal

    return dependency


def create_app(
    auth_service: TenantAuthService,
    *,
    fetch_stores: Callable[[str], list[dict]] | None = None,
    fetch_employee_profile: Callable[[str, int], dict | None] | None = None,
    fetch_employee_schedule: Callable[[str, int, date], dict | None] | None = None,
    availability_database: GatewayDatabase | None = None,
    schedule_database: GatewayDatabase | None = None,
    routing_config: TenantRoutingConfig | None = None,
    tenant_lookup: Callable[[str], str | None] | None = None,
    onboarding_service: OnboardingService | None = None,
) -> FastAPI:
    """Build the gateway with app-owned database accessors or caller-supplied functions."""
    # BUG-031: instantiate a pool owner only when an accessor needs the gateway DB.
    database = None
    if (availability_database is None or fetch_stores is None or fetch_employee_profile is None
            or fetch_employee_schedule is None
            or (routing_config is not None and tenant_lookup is None)):
        from .db import GatewayDatabase

        database = GatewayDatabase()
        if fetch_stores is None:
            fetch_stores = database.fetch_stores
        if fetch_employee_profile is None:
            fetch_employee_profile = database.fetch_employee_profile
        if fetch_employee_schedule is None:
            fetch_employee_schedule = database.fetch_employee_schedule
        if tenant_lookup is None:
            tenant_lookup = database.resolve_active_slug
    availability_database = availability_database or database
    schedule_database = schedule_database or database

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            if database is not None:
                database.close()

    app = FastAPI(lifespan=lifespan)
    app.state.auth_service = auth_service
    if routing_config is not None:
        app.add_middleware(
            TenantRoutingMiddleware,
            resolver=TenantResolver(routing_config, tenant_lookup),
            config=routing_config,
        )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=gateway_cors_origins_from_env(),
        allow_methods=["DELETE", "GET", "PATCH", "POST", "PUT"],
        allow_headers=["Authorization", "If-Match"],
        expose_headers=["ETag"],
    )
    onboarding = onboarding_service or OnboardingService(auth_service)

    # The four CS-061a auth routes + /.well-known/jwks.json. This is the single owner of
    # /auth/login. BrowserCookieConfig remains Secure even in local development: TLS is a
    # deployment prerequisite, not a switch that may weaken bearer-cookie transport.
    app.include_router(create_auth_router(auth_service))

    @app.middleware("http")
    async def prevent_tenant_response_caching(request: Request, call_next):
        """Never let an intermediary replay an identity or tenant-scoped response.

        The routing middleware already puts these headers on responses it terminates
        before endpoint dispatch.  This covers normal endpoint and HTTPException
        responses as well, including the same-origin deployment where routing is off.
        """
        response = await call_next(request)
        response.headers.setdefault("Cache-Control", "no-store")
        if routing_config is not None:
            vary = response.headers.get("Vary")
            if vary is None:
                response.headers["Vary"] = "Host"
            elif "host" not in {value.strip().lower() for value in vary.split(",")}:
                response.headers["Vary"] = f"{vary}, Host"
        return response

    app.add_middleware(_GatewayRequestSpan)

    def require_role(*roles: str):
        def dependency(principal: Principal = Depends(current_principal)) -> Principal:
            if principal.role not in roles:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
            return principal
        return dependency

    def require_email_verified(principal: Principal = Depends(current_principal)) -> Principal:
        """Reusable F62.AC2 gate for future solver/schedule routes as well as provision."""
        if not onboarding.is_email_verified(principal):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="email not verified")
        return principal

    @app.post("/signup", status_code=status.HTTP_201_CREATED)
    def signup(body: SignupRequest) -> dict[str, Any]:
        try:
            issued = onboarding.signup(
                slug=body.slug, name=body.name, jurisdiction=body.jurisdiction,
                email=body.email, password=body.password, timezone_name=body.timezone,
            )
        except InvalidSignupError as exc:
            # Reserved and malformed labels are rejected before any DB operation.
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except OnboardingConflictError:
            raise HTTPException(status_code=409, detail="slug unavailable") from None
        return {
            "tenant_id": issued.tenant_id, "user_id": issued.user_id,
            "access_token": issued.access_token, "refresh_token": issued.refresh_token,
            "token_type": "bearer", "expires_in": issued.expires_in,
            "verify_url": issued.verify_url,
        }

    @app.post("/verify-email")
    def verify_email(body: VerifyEmailRequest) -> dict[str, bool]:
        try:
            onboarding.verify_email(body.token)
        except VerificationError:
            raise HTTPException(status_code=422, detail="verification failed") from None
        return {"ok": True}

    @app.post("/onboarding/resend-verification")
    def resend_verification(principal: Principal = Depends(require_role("owner"))) -> dict[str, str]:
        try:
            return {"verify_url": onboarding.resend_verification(principal)}
        except OnboardingError:
            raise HTTPException(status_code=403, detail="Forbidden") from None

    @app.post("/onboarding/provision")
    def provision(principal: Principal = Depends(require_email_verified)) -> dict[str, bool]:
        if principal.role != "owner":
            raise HTTPException(status_code=403, detail="Forbidden")
        try:
            return {"provisioned": onboarding.provision(principal)}
        except EmailNotVerifiedError:
            raise HTTPException(status_code=403, detail="email not verified") from None
        except ProvisioningError:
            raise HTTPException(status_code=422, detail="jurisdiction has no verified rule set") from None

    @app.post("/invitations")
    def create_invitation(
        body: InvitationCreateRequest,
        principal: Principal = Depends(require_role("owner", "manager")),
    ) -> dict[str, Any]:
        try:
            issued = auth_service.create_invitation(
                principal,
                body.email,
                body.role,
                accept_url_base="/invitations/accept",
            )
        except InvitationPermissionError:
            raise HTTPException(status_code=403, detail="Forbidden") from None
        except InvitationError:
            raise HTTPException(status_code=409, detail="invitation unavailable") from None
        return {
            "invitation_id": issued.invitation_id,
            "expires_at": issued.expires_at,
            "accept_url": f"/invitations/accept?token={issued.token}",
            "token": issued.token,
        }

    @app.get("/invitations")
    def list_invitations(
        principal: Principal = Depends(require_role("owner", "manager")),
    ) -> list[dict[str, Any]]:
        return [
            {
                "id": invitation.id,
                "email": invitation.email,
                "role": invitation.role,
                "status": invitation.status,
                "expires_at": invitation.expires_at,
            }
            for invitation in auth_service.list_invitations(principal)
        ]

    @app.get("/invitations/{invitation_id}")
    def get_invitation(
        invitation_id: str,
        principal: Principal = Depends(require_role("owner", "manager")),
    ) -> dict[str, Any]:
        # The repository list is already scoped by the reconciled principal's tenant.
        # Treat a foreign identifier exactly like an absent one: a 404 reveals neither
        # the row nor its existence to another tenant.
        for invitation in auth_service.list_invitations(principal):
            if invitation.id == invitation_id:
                return {
                    "id": invitation.id,
                    "email": invitation.email,
                    "role": invitation.role,
                    "status": invitation.status,
                    "expires_at": invitation.expires_at,
                }
        raise HTTPException(status_code=404, detail="Not found")

    @app.delete("/invitations/{invitation_id}")
    def revoke_invitation(
        invitation_id: str,
        principal: Principal = Depends(require_role("owner", "manager")),
    ) -> dict[str, bool]:
        try:
            auth_service.revoke_invitation(principal, invitation_id)
        except InvitationError:
            raise HTTPException(status_code=404, detail="Not found") from None
        return {"ok": True}

    @app.post("/invitations/accept")
    def accept_invitation(
        body: InvitationAcceptRequest,
        response: Response,
        request: Request,
    ) -> dict[str, Any]:
        if "client_ip" in request.scope:
            trusted_client_ip = request.scope["client_ip"]
            if not isinstance(trusted_client_ip, str) or not trusted_client_ip:
                raise HTTPException(status_code=503, detail="temporarily unavailable")
            ip = trusted_client_ip
        else:
            ip = request.client.host if request.client is not None else None
        if ip is None:
            raise HTTPException(status_code=503, detail="temporarily unavailable")
        key = LoginAttemptKey("invite", "accept", ip)
        try:
            ip = key.client_ip_bucket()[1]
        except ValueError:
            raise HTTPException(
                status_code=503,
                detail="temporarily unavailable",
            ) from None
        if ip in {"0.0.0.0", "::"}:
            raise HTTPException(status_code=503, detail="temporarily unavailable")
        attempted_at = datetime.now(UTC)
        try:
            locked = auth_service.reserve_invitation_accept_attempt(ip, now=attempted_at)
        except Exception:
            logging.getLogger(__name__).exception("invitation.accept.throttle_unavailable")
            raise HTTPException(status_code=503, detail="temporarily unavailable") from None
        if locked:
            raise HTTPException(status_code=429, detail="authentication failed")
        try:
            tokens = auth_service.accept_invitation(body.token, body.password, body.display_name)
        except InvitationError:
            raise HTTPException(status_code=401, detail="authentication failed") from None
        try:
            auth_service.mark_invitation_accept_success(ip, now=datetime.now(UTC))
        except Exception:
            # Redemption is already committed by auth_accept_invitation. Preserve its
            # success response if cleanup of the independent throttle row is unavailable;
            # the stale lock expires normally and no other IP's state is affected.
            logging.getLogger(__name__).exception("invitation.accept.throttle_cleanup_failed")
        _set_browser_cookies(response, tokens, BrowserCookieConfig())
        return {
            "access_token": tokens.access_token,
            "refresh_token": tokens.refresh_token,
            "token_type": tokens.token_type,
            "expires_in": tokens.expires_in,
        }

    employee_principal = require_employee()
    schedule_manager = require_role("owner", "manager")

    def publication_database():
        if schedule_database is None:
            raise HTTPException(status_code=503, detail="Schedule storage is unavailable.")
        return schedule_database

    def publication_call(call: Callable, *args, **kwargs):
        from .schedule_publish import PublicationError

        try:
            return call(*args, **kwargs)
        except PublicationError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.detail) from None

    @app.get("/me")
    def me(principal: Principal = Depends(current_principal)) -> dict[str, Any]:
        identity: dict[str, Any] = {
            "tenant_id": principal.tenant_id,
            "user_id": principal.user_id,
            "role": principal.role,
        }
        if principal.role == "staff":
            employee_id = employee_principal(principal).employee_id
            assert employee_id is not None
            profile = fetch_employee_profile(principal.tenant_id, employee_id)
            if profile is None:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
            identity.update(
                employee_id=employee_id,
                first_name=profile["first_name"],
                last_name=profile["last_name"],
                home_location_id=profile["home_location_id"],
            )
            if "timezone" in profile:
                identity["timezone"] = profile["timezone"]
        return identity

    @app.get("/me/schedule", response_model=EmployeeSchedule)
    def my_schedule(
        week: Annotated[ScheduleWeekQuery, Query()],
        response: Response,
        principal: Principal = Depends(employee_principal),
    ) -> dict[str, Any]:
        assert principal.employee_id is not None
        schedule = fetch_employee_schedule(principal.tenant_id, principal.employee_id, week.week_start)
        if schedule is None:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
        response.headers["Cache-Control"] = "no-store"
        return {
            **schedule,
            "tenant_id": principal.tenant_id,
            "employee_id": principal.employee_id,
            "week_start": week.week_start,
        }

    @app.get("/me/notifications")
    def my_notifications(principal: Principal = Depends(employee_principal)) -> dict[str, list[dict]]:
        assert principal.employee_id is not None
        notifications = publication_database().fetch_employee_notifications(principal.tenant_id, principal.employee_id)
        return {"notifications": notifications}

    @app.post("/me/notifications/{notice_id}/read")
    def read_notification(notice_id: UUID, principal: Principal = Depends(employee_principal)) -> dict:
        assert principal.employee_id is not None
        notice = publication_database().mark_employee_notification_read(
            principal.tenant_id, principal.employee_id, notice_id,
        )
        if notice is None:
            raise HTTPException(status_code=404, detail="Notification not found.")
        return notice

    @app.get("/me/availability", response_model=EmployeeAvailability)
    def get_availability(
        span: Annotated[AvailabilityQuery, Query()],
        principal: Principal = Depends(employee_principal),
    ) -> dict[str, Any]:
        assert principal.employee_id is not None
        return {"windows": availability_database.fetch_employee_availability(
            principal.tenant_id, principal.employee_id, span,
        )}

    @app.put("/me/availability", response_model=EmployeeAvailability)
    def put_availability(
        replacement: AvailabilityReplacement,
        principal: Principal = Depends(employee_principal),
    ) -> dict[str, Any]:
        from .db import AvailabilityConflict

        assert principal.employee_id is not None
        try:
            windows = availability_database.replace_employee_availability(
                principal.tenant_id, principal.employee_id, replacement,
            )
        except AvailabilityConflict:
            raise HTTPException(status_code=409, detail="Availability windows overlap") from None
        return {"windows": windows}

    def _time_off_or_http(call):
        from .time_off import TimeOffError
        try:
            return call()
        except TimeOffError as exc:
            raise HTTPException(status_code=exc.status, detail={"code": exc.code, "message": exc.message,
                                                               "conflicts": exc.conflicts}) from None

    @app.post("/me/time-off")
    def create_time_off(body: TimeOffCreate, principal: Principal = Depends(employee_principal)) -> dict:
        assert principal.employee_id is not None
        return _time_off_or_http(
            lambda: availability_database.create_time_off(principal.tenant_id, principal.employee_id, body))

    @app.get("/me/time-off")
    def list_my_time_off(principal: Principal = Depends(employee_principal)) -> dict[str, list[dict]]:
        assert principal.employee_id is not None
        return {"requests": availability_database.list_own_time_off(principal.tenant_id, principal.employee_id)}

    @app.post("/me/time-off/{request_id}/cancel")
    def cancel_my_time_off(request_id: UUID, principal: Principal = Depends(employee_principal)) -> dict:
        assert principal.employee_id is not None
        return _time_off_or_http(
            lambda: availability_database.cancel_time_off(principal.tenant_id, principal.employee_id, request_id))

    @app.get("/time-off")
    def list_time_off(status_filter: str | None = None,
                      principal: Principal = Depends(require_role("owner", "manager"))) -> dict[str, list[dict]]:
        return _time_off_or_http(
            lambda: {"requests": availability_database.list_time_off(principal.tenant_id, status_filter)})

    @app.post("/time-off/{request_id}/approve")
    def approve_time_off(request_id: UUID, body: TimeOffDecision,
                         principal: Principal = Depends(require_role("owner", "manager"))) -> dict:
        return _time_off_or_http(lambda: availability_database.decide_time_off(
            principal.tenant_id, principal.user_id, request_id, approve=True, note=body.note))

    @app.post("/time-off/{request_id}/deny")
    def deny_time_off(request_id: UUID, body: TimeOffDecision,
                      principal: Principal = Depends(require_role("owner", "manager"))) -> dict:
        return _time_off_or_http(lambda: availability_database.decide_time_off(
            principal.tenant_id, principal.user_id, request_id, approve=False, note=body.note))

    def credential_call(call: Callable, *args, **kwargs):
        from .credentials import CredentialError

        try:
            return call(*args, **kwargs)
        except CredentialError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.detail) from None

    @app.get("/me/credentials")
    def my_credentials(principal: Principal = Depends(employee_principal)) -> dict[str, list[dict]]:
        return {"credentials": credential_call(
            availability_database.fetch_credentials, principal.tenant_id, principal.employee_id, own=True,
        )}

    @app.get("/employees/{employee_id}/credentials")
    def employee_credentials(
        employee_id: Annotated[int, Path(ge=-(2**31), lt=2**31)],
        principal: Principal = Depends(schedule_manager),
    ) -> dict[str, list[dict]]:
        return {"credentials": credential_call(
            availability_database.fetch_credentials, principal.tenant_id, employee_id,
        )}

    @app.post("/employees/{employee_id}/credentials", status_code=status.HTTP_201_CREATED)
    def create_credential(
        employee_id: Annotated[int, Path(ge=-(2**31), lt=2**31)],
        body: CredentialCreate,
        principal: Principal = Depends(schedule_manager),
    ) -> dict:
        return credential_call(availability_database.add_credential, principal.tenant_id, employee_id, body)

    @app.get("/credentials/expiring")
    def expiring_credentials(
        principal: Principal = Depends(schedule_manager),
        within: Annotated[int, Query(ge=1, le=365)] = UPCOMING_EXPIRY_DAYS,
    ) -> dict:
        return credential_call(availability_database.fetch_expiring_credentials, principal.tenant_id, within)

    def attendance_call(call: Callable, *args, **kwargs):
        from .attendance import AttendanceError

        try:
            return call(*args, **kwargs)
        except AttendanceError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.detail) from None

    @app.post("/me/punch")
    def employee_punch(body: PunchRequest, principal: Principal = Depends(employee_principal)) -> dict:
        return attendance_call(availability_database.record_punch, principal.tenant_id, principal.employee_id, body)

    @app.get("/me/timesheet")
    def employee_timesheet(
        principal: Principal = Depends(employee_principal),
        week: Annotated[date | None, Query(ge=date(2, 1, 1), le=date(9998, 12, 31))] = None,
        clock: bool = False,
    ) -> dict:
        return attendance_call(
            availability_database.fetch_timesheet, principal.tenant_id, principal.employee_id, week, clock=clock,
        )

    @app.get("/me/managers")
    def employee_managers(principal: Principal = Depends(employee_principal)) -> dict[str, list[dict]]:
        # The managers an employee may route an unscheduled clock-in to for approval.
        return {"managers": availability_database.fetch_tenant_managers(
            principal.tenant_id, principal.employee_id)}

    @app.get("/attendance")
    def attendance_board(
        principal: Principal = Depends(schedule_manager),
        store: Annotated[int | None, Query(ge=-(2**31), lt=2**31)] = None,
        day: Annotated[date | None, Query(ge=date(2, 1, 1), le=date(9998, 12, 31))] = None,
    ) -> dict:
        return attendance_call(availability_database.fetch_attendance, principal.tenant_id, store, day)

    @app.get("/attendance/unscheduled-approvals")
    def unscheduled_approvals(principal: Principal = Depends(schedule_manager)) -> dict[str, list[dict]]:
        return {"approvals": availability_database.fetch_unscheduled_approvals(principal.tenant_id)}

    @app.post("/attendance/unscheduled-approvals/{approval_id}/decide")
    def decide_unscheduled_approval(
        approval_id: UUID, body: UnscheduledApprovalDecision,
        principal: Principal = Depends(schedule_manager),
    ) -> dict:
        decided = attendance_call(
            availability_database.decide_unscheduled_approval,
            principal.tenant_id, approval_id, body.decision, principal.user_id)
        if decided is None:
            raise HTTPException(status_code=404, detail="Approval request not found.")
        expected = "approved" if body.decision == "approve" else "rejected"
        if decided["status"] != expected:
            raise HTTPException(status_code=409, detail={
                "message": "This request already has a recorded decision.",
                "approval": TypeAdapter(dict).dump_python(decided, mode="json"),
            })
        return decided

    @app.post("/attendance/evaluate-no-shows")
    def evaluate_no_shows(principal: Principal = Depends(schedule_manager)) -> dict:
        return attendance_call(availability_database.evaluate_no_shows, principal.tenant_id)

    @app.post("/attendance/auto-logout/run")
    def run_auto_logout(principal: Principal = Depends(schedule_manager)) -> dict:
        return attendance_call(availability_database.run_auto_logout, principal.tenant_id)

    @app.get("/attendance/auto-logout-alerts")
    def auto_logout_alerts(principal: Principal = Depends(schedule_manager)) -> dict:
        return attendance_call(availability_database.fetch_auto_logout_alerts, principal.tenant_id)

    @app.post("/attendance/auto-logout-alerts/{alert_id}/read")
    def read_auto_logout_alert(
        alert_id: UUID, principal: Principal = Depends(schedule_manager),
    ) -> dict:
        alert = availability_database.mark_auto_logout_alert_read(principal.tenant_id, alert_id)
        if alert is None:
            raise HTTPException(status_code=404, detail="Alert not found.")
        return alert

    @app.get("/attendance/cover-requests")
    def cover_requests(principal: Principal = Depends(schedule_manager)) -> dict:
        return attendance_call(availability_database.fetch_cover_requests, principal.tenant_id)

    @app.post("/attendance/{shift_id}/correct/preview")
    def preview_punch_correction(
        shift_id: UUID, body: CorrectionRequest, principal: Principal = Depends(schedule_manager),
    ) -> dict:
        return attendance_call(
            availability_database.preview_correction, principal.tenant_id, principal.user_id, shift_id, body,
        )

    @app.get("/attendance/{shift_id}/correct/{punch_id}")
    def correction_chain(
        shift_id: UUID, punch_id: UUID,
        employee_id: Annotated[int, Query(ge=-(2**31), lt=2**31)],
        principal: Principal = Depends(schedule_manager),
    ) -> dict:
        return attendance_call(
            availability_database.fetch_correction_chain, principal.tenant_id, principal.user_id,
            shift_id, employee_id, punch_id,
        )

    @app.post("/attendance/{shift_id}/correct")
    def correct_punch(
        shift_id: UUID, body: CorrectionRequest, principal: Principal = Depends(schedule_manager),
    ) -> dict:
        return attendance_call(
            availability_database.correct_punch, principal.tenant_id, principal.user_id, shift_id, body,
        )

    @app.get("/employees")
    def employees(
        principal: Principal = Depends(require_role("owner", "manager", "read_only")),
    ) -> dict[str, list[dict]]:
        # The active roster, ascending by employee_id, for manager selection lists.
        return {"employees": availability_database.fetch_employees(principal.tenant_id)}

    @app.get("/stores")
    def stores(principal: Principal = Depends(require_role("owner", "manager", "read_only"))) -> dict[str, list[dict]]:
        # tenant_id is the reconciled claim, never request input; fetch_stores opens app_rw RLS.
        return {"stores": fetch_stores(principal.tenant_id)}

    @app.get("/schedule")
    def schedule(
        location_id: Annotated[int, Query(ge=-(2**31), le=2**31 - 1)],
        week_start: date | None = None,
        include_draft: bool = False,
        principal: Principal = Depends(schedule_manager),
        _verified: Principal = Depends(require_email_verified),
    ) -> dict[str, Any]:
        return publication_database().fetch_schedule(
            principal.tenant_id, location_id=location_id, week_start=week_start, include_draft=include_draft,
        )

    def edit_draft(schedule_id, response, principal, if_match, **edit):
        revision = parse_revision(if_match)
        result = publication_call(
            publication_database().edit_schedule_assignment,
            principal.tenant_id, principal.user_id, schedule_id, revision, **edit,
        )
        response.headers["ETag"] = f'"{result["row_version"]}"'
        return result

    @app.post("/schedule/{schedule_id}/assignments")
    def add_assignment(
        schedule_id: UUID,
        payload: AssignmentAdd,
        response: Response,
        principal: Principal = Depends(schedule_manager),
        if_match: Annotated[str | None, Header()] = None,
    ) -> dict:
        return edit_draft(schedule_id, response, principal, if_match, operation="add", payload=payload)

    @app.patch("/schedule/{schedule_id}/assignments/{assignment_id}")
    def move_assignment(
        schedule_id: UUID,
        assignment_id: str,
        payload: AssignmentSpan,
        response: Response,
        principal: Principal = Depends(schedule_manager),
        if_match: Annotated[str | None, Header()] = None,
    ) -> dict:
        return edit_draft(
            schedule_id, response, principal, if_match,
            operation="move", assignment=parse_assignment_id(assignment_id), payload=payload,
        )

    @app.delete("/schedule/{schedule_id}/assignments/{assignment_id}")
    def remove_assignment(
        schedule_id: UUID,
        assignment_id: str,
        response: Response,
        principal: Principal = Depends(schedule_manager),
        if_match: Annotated[str | None, Header()] = None,
    ) -> dict:
        return edit_draft(
            schedule_id, response, principal, if_match,
            operation="remove", assignment=parse_assignment_id(assignment_id),
        )

    @app.post("/schedule/{schedule_id}/open-shifts")
    def create_schedule_vacancy(
        schedule_id: UUID, payload: OpenShiftCreate, principal: Principal = Depends(schedule_manager),
    ) -> dict:
        return publication_call(
            publication_database().create_open_shift, principal.tenant_id, principal.user_id, schedule_id, payload,
        )

    @app.post("/schedule/{schedule_id}/solver-open-shifts")
    def create_solver_vacancy(
        schedule_id: UUID, payload: OpenShiftSolverPost, principal: Principal = Depends(schedule_manager),
    ) -> dict:
        return publication_call(
            publication_database().post_solver_vacancy, principal.tenant_id, principal.user_id, schedule_id, payload,
        )

    @app.post("/schedule/shifts/{shift_id}/open-posting")
    def create_open_shift(
        shift_id: UUID, payload: OpenShiftPost, principal: Principal = Depends(schedule_manager),
    ) -> dict:
        return publication_call(
            publication_database().post_open_shift, principal.tenant_id, principal.user_id, shift_id, payload,
        )

    @app.post("/me/call-outs")
    def employee_callout(body: CalloutReport, principal: Principal = Depends(employee_principal)) -> CalloutReceipt:
        assert principal.employee_id is not None
        return publication_call(
            publication_database().report_callout, principal.tenant_id, principal.user_id,
            principal.employee_id, body,
        )

    @app.get("/me/open-shifts")
    def employee_open_shifts(principal: Principal = Depends(employee_principal)) -> dict:
        return {"open_shifts": publication_database().fetch_open_shifts(principal.tenant_id, principal.employee_id)}

    @app.get("/me/open-shifts/{posting_id}/preview")
    def preview_open_shift(posting_id: UUID, principal: Principal = Depends(employee_principal)) -> dict:
        return publication_call(
            publication_database().preview_open_shift,
            principal.tenant_id, principal.user_id, principal.employee_id, posting_id,
        )

    @app.post("/me/open-shifts/{posting_id}/claim")
    def claim_open_shift(
        posting_id: UUID, payload: ClaimRequest, principal: Principal = Depends(employee_principal),
    ) -> dict:
        return publication_call(
            publication_database().claim_open_shift, principal.tenant_id, principal.user_id, principal.employee_id,
            posting_id, payload.request_id, payload.quote,
        )

    @app.get("/schedule/open-shift-claims")
    def list_open_shift_claims(principal: Principal = Depends(schedule_manager)) -> dict:
        return {"claims": publication_call(
            publication_database().fetch_open_shift_claims, principal.tenant_id, principal.user_id,
        )}

    @app.get("/me/open-shift-claims")
    def list_own_open_shift_claims(principal: Principal = Depends(employee_principal)) -> dict:
        return {"claims": publication_call(
            publication_database().fetch_own_open_shift_claims, principal.tenant_id,
            principal.user_id, principal.employee_id,
        )}

    @app.get("/me/open-shift-notifications")
    def list_open_shift_notices(principal: Principal = Depends(employee_principal)) -> dict:
        return {"notifications": publication_call(
            publication_database().fetch_own_open_shift_notices, principal.tenant_id,
            principal.user_id, principal.employee_id,
        )}

    @app.post("/me/open-shift-notifications/{notice_id}/read")
    def read_open_shift_notice(notice_id: UUID, principal: Principal = Depends(employee_principal)) -> dict:
        return publication_call(
            publication_database().mark_open_shift_notice_read, principal.tenant_id,
            principal.user_id, principal.employee_id, notice_id,
        )

    @app.get("/me/open-shift-claims/{claim_id}/quote")
    def preview_pending_claim_quote(claim_id: UUID, principal: Principal = Depends(employee_principal)) -> dict:
        return publication_call(
            publication_database().review_open_shift_quote, principal.tenant_id,
            principal.user_id, principal.employee_id, claim_id,
        )

    @app.patch("/me/open-shift-claims/{claim_id}/quote")
    def accept_pending_claim_quote(
        claim_id: UUID, payload: ClaimQuoteUpdate, principal: Principal = Depends(employee_principal),
    ) -> dict:
        return publication_call(
            publication_database().review_open_shift_quote, principal.tenant_id,
            principal.user_id, principal.employee_id, claim_id, payload,
        )

    @app.delete("/me/open-shift-claims/{claim_id}")
    def withdraw_open_shift_claim(claim_id: UUID, principal: Principal = Depends(employee_principal)) -> dict:
        return publication_call(
            publication_database().withdraw_open_shift, principal.tenant_id, principal.user_id,
            principal.employee_id, claim_id,
        )

    @app.post("/schedule/open-shift-claims/{claim_id}/decision")
    def decide_open_shift(
        claim_id: UUID, payload: ClaimDecision, principal: Principal = Depends(schedule_manager),
    ) -> dict:
        return publication_call(
            publication_database().decide_open_shift, principal.tenant_id, principal.user_id, claim_id, payload.approve,
        )

    @app.get("/schedule/{schedule_id}/publish-check")
    def check_publication(schedule_id: UUID, principal: Principal = Depends(schedule_manager)) -> dict:
        return publication_call(publication_database().check_schedule_publication, principal.tenant_id, schedule_id)

    @app.post("/schedule/{schedule_id}/publish")
    def publish_schedule(
        schedule_id: UUID, reviewed: ReviewedPublication, principal: Principal = Depends(schedule_manager),
    ) -> dict:
        return publication_call(
            publication_database().publish_schedule, principal.tenant_id, principal.user_id, schedule_id,
            reviewed.model_dump(mode="json"),
        )

    @app.get("/schedule/{schedule_id}/versions")
    def schedule_versions(schedule_id: UUID, principal: Principal = Depends(schedule_manager)) -> dict:
        history = publication_call(
            publication_database().fetch_schedule_versions, principal.tenant_id, schedule_id,
        )
        return {"versions": history}

    @app.get("/schedule/versions/{version}")
    def schedule_version(
        version: Annotated[int, Path(ge=1, le=2**31 - 1)],
        schedule_id: UUID,
        principal: Principal = Depends(schedule_manager),
    ) -> dict:
        history = publication_call(
            publication_database().fetch_schedule_versions, principal.tenant_id, schedule_id, version=version,
        )
        if not history:
            raise HTTPException(status_code=404, detail="Schedule version not found.")
        return history[0]

    @app.get("/schedule/shift/{shift_id}/rules")
    def shift_rules(
        shift_id: UUID,
        include_draft: bool = False,
        principal: Principal = Depends(require_role("owner", "manager")),
        _verified: Principal = Depends(require_email_verified),
    ) -> dict[str, list[dict]]:
        return {"rules": publication_database().fetch_shift_rule_evals(
            principal.tenant_id, shift_id, include_draft=include_draft,
        )}

    @app.get("/schedule/shift/{shift_id}/explain")
    def shift_explanation(
        shift_id: UUID,
        principal: Principal = Depends(require_role("owner", "manager")),
        _verified: Principal = Depends(require_email_verified),
    ) -> Explanation:
        try:
            with database._pool_for_request().connection() as conn:
                return explain_assignment(conn, principal.tenant_id, shift_id, model_client=AnthropicExplainer())
        except ShiftNotFound:
            raise HTTPException(status_code=404, detail="Shift not found") from None

    @app.post("/auth/logout")
    def logout(request: Request, response: Response) -> dict[str, bool]:
        access_token = extract_access_credential(request)
        refresh_token = request.cookies.get(BROWSER_REFRESH_COOKIE)
        if access_token is not None:
            with suppress(AuthenticationError):
                auth_service.revoke_token(access_token, refresh_token)
            # Logout is idempotent for expired or otherwise invalid credentials. A
            # persistence failure is deliberately not caught and cannot masquerade as success.
        response.delete_cookie(ACCESS_COOKIE_NAME, path="/", httponly=True, samesite="strict", secure=True)
        response.delete_cookie(
            BROWSER_REFRESH_COOKIE, path=BROWSER_REFRESH_PATH, httponly=True, samesite="strict", secure=True
        )
        return {"ok": True}

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app


# Production app, built lazily on first attribute access (``uvicorn api.app:app``). Deferring the
# build keeps the module importable — so create_app(...) is usable in the ASGI tests — while the
# production ``app`` still fails closed: accessing it without a valid CS-061a auth configuration
# raises GatewayAuthConfigError, never falling back to the demo/SESSION_SECRET boundary.
_production_app: FastAPI | None = None


def __getattr__(name: str) -> Any:
    if name == "app":
        global _production_app
        if _production_app is None:
            from .config import tenant_routing_config_from_env

            _production_app = create_app(
                build_auth_service_from_env(), routing_config=tenant_routing_config_from_env()
            )
        return _production_app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
