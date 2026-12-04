"""BUG-089 / BUG-057: forwarding attribution reaches durable PostgreSQL throttle and audit.

Opt-in real-PostgreSQL proof.  Run with ``CS061B_DATABASE_INTEGRATION=1`` and ``DATABASE_URL``
pointing at a disposable owner URL whose 0001..head chain is applied (the test also runs
``alembic upgrade head`` in ``setUpClass``).

The earlier BUG-057/BUG-089 work makes a routed-production gateway refuse to start without a
usable trusted proxy.  This proves the *point* of that requirement end-to-end: with a trusted
proxy configured, two distinct synthetic clients behind the same ingress peer land in
**separate durable rows** — their forwarded address, never the shared proxy peer, is what the
``auth_login_attempts`` throttle buckets and the ``audit_log`` entries record.  So the per-client
throttle and audit attribution the production config guarantees is real against actual Postgres,
not just the in-memory contract fixture.

BUG-091: the application connection is a dedicated, uniquely-named ``auth_svc`` member with a
generated password, built by parsing the owner DSN with ``conninfo_to_dict`` / ``make_conninfo``
(never string replacement, which silently kept the superuser URL when the owner was passwordless)
and driven through the production :class:`api.auth_gateway.PooledAuthRepository`.  The fixture
asserts the gateway identity is non-superuser and an ``auth_svc`` member, registers its cleanup as
each resource is created so a setup error still drops the role, and leaves no fixture role behind.
"""
from __future__ import annotations

import os
import subprocess
import sys
import unittest
import uuid
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.sql import SQL, Identifier, Literal

try:
    from psycopg_pool import ConnectionPool
except ModuleNotFoundError:  # pragma: no cover - pool extra absent
    ConnectionPool = None  # type: ignore[assignment,misc]

SCHEDULER_ROOT = Path(__file__).resolve().parents[1]
if str(SCHEDULER_ROOT) not in sys.path:
    sys.path.insert(0, str(SCHEDULER_ROOT))

PASSWORD = "correct horse battery staple"
PROXY_PEER = "203.0.113.8"
TRUSTED_CIDRS = ("203.0.113.0/24",)
CLIENT_A = "198.51.100.10"
CLIENT_B = "198.51.100.11"
# The durable throttle has both an account bucket (tenant+email) and an IP bucket, so the two
# synthetic clients use distinct identities: that isolates the per-forwarded-IP attribution the
# trusted proxy guarantees from the account bucket, which is not what BUG-057/BUG-089 is about.
EMAIL_A = "owner@bug089.test"
EMAIL_B = "second@bug089.test"

_INTEGRATION_ENABLED = bool(os.environ.get("CS061B_DATABASE_INTEGRATION"))
if _INTEGRATION_ENABLED and ConnectionPool is None:
    raise RuntimeError("CS061B_DATABASE_INTEGRATION=1 requires psycopg_pool; install api/requirements.txt")


def _now() -> datetime:
    return datetime.now(UTC)


@unittest.skipUnless(_INTEGRATION_ENABLED, "set CS061B_DATABASE_INTEGRATION=1 with a disposable PostgreSQL DATABASE_URL")
class BUG089DatabaseProxyAttribution(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        result = subprocess.run(
            ["alembic", "-c", str(SCHEDULER_ROOT / "db/alembic.ini"), "upgrade", "head"],
            cwd=SCHEDULER_ROOT / "db", env=os.environ.copy(), capture_output=True, text=True,
        )
        if result.returncode:
            raise RuntimeError(result.stdout + result.stderr)

    def setUp(self) -> None:
        from auth.passwords import Argon2idPasswordService
        from auth.service import _build_contract_token_service

        self.owner_url = os.environ["DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://")
        self.tid = str(uuid.uuid4())
        self.slug = f"bug089-{uuid.uuid4().hex[:12]}"
        # Unique role name + generated password: no collision with a parallel worker and nothing
        # guessable.  Cleanup is registered immediately, so a failure below still drops the role.
        self.role_name = f"bug089_{uuid.uuid4().hex}"
        self.role_password = uuid.uuid4().hex + uuid.uuid4().hex
        password_hash = Argon2idPasswordService().hash(PASSWORD)
        with psycopg.connect(self.owner_url, autocommit=True) as conn:
            conn.execute(
                SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    Identifier(self.role_name), Literal(self.role_password),
                )
            )
            self.addCleanup(self._drop_role)
            conn.execute(SQL("GRANT auth_svc TO {}").format(Identifier(self.role_name)))
            conn.execute(
                "INSERT INTO tenants(id,slug,name,status,plan,jurisdiction) "
                "VALUES(%s,%s,'bug089','active','starter','NY')",
                (self.tid, self.slug),
            )
            self.addCleanup(self._delete_tenant)
            for email in (EMAIL_A, EMAIL_B):
                conn.execute(
                    "INSERT INTO tenant_users(id,tenant_id,email,password_hash,role) "
                    "VALUES(%s,%s,%s,%s,'owner')",
                    (str(uuid.uuid4()), self.tid, email, password_hash),
                )

        # Parse the owner DSN and override only the identity keys; never string-replace a URL,
        # which silently leaves a passwordless owner connecting as the superuser (BUG-091).
        info = conninfo_to_dict(self.owner_url)
        info.update(user=self.role_name, password=self.role_password)
        self.auth_conninfo = make_conninfo("", **info)
        self.auth_kwargs = {k: info[k] for k in info}
        self.pool = ConnectionPool(
            conninfo=self.auth_conninfo,
            kwargs={"autocommit": True, "prepare_threshold": None},
            min_size=1, max_size=8, open=True,
        )
        self.addCleanup(self.pool.close)

        self._token_service = _build_contract_token_service()
        self._pepper = uuid.uuid4().hex * 2

    def _drop_role(self) -> None:
        with psycopg.connect(self.owner_url, autocommit=True) as conn:
            conn.execute(SQL("DROP ROLE IF EXISTS {}").format(Identifier(self.role_name)))

    def _delete_tenant(self) -> None:
        with psycopg.connect(self.owner_url, autocommit=True) as conn:
            conn.execute("DELETE FROM tenants WHERE id=%s", (self.tid,))

    def _service(self):
        from api.auth_gateway import PooledAuthRepository
        from auth.passwords import Argon2idPasswordService
        from auth.service import TenantAuthService
        from auth.tokens import OpaqueRefreshTokenService

        return TenantAuthService(
            repository=PooledAuthRepository(self.pool),
            password_service=Argon2idPasswordService(),
            token_service=self._token_service,
            refresh_token_service=OpaqueRefreshTokenService(pepper=self._pepper),
        )

    def _client(self):
        from fastapi.testclient import TestClient

        from api.app import create_app
        from api.routing import TenantRoutingConfig

        app = create_app(
            self._service(),
            fetch_stores=lambda _tenant: [],
            routing_config=TenantRoutingConfig(
                mode="production", platform_suffix="coffeescheduler.com", trusted_proxy_cidrs=TRUSTED_CIDRS,
            ),
            tenant_lookup=lambda s: self.tid if s == self.slug else None,
        )
        return TestClient(app, base_url=f"https://{self.slug}.coffeescheduler.com", client=(PROXY_PEER, 4444))

    def _login(self, client, forwarded_ip, email, *, password=PASSWORD):
        return client.post(
            "/auth/login",
            json={"tenant_slug": self.slug, "email": email, "password": password},
            headers={"x-forwarded-for": forwarded_ip},
        )

    def _attempts_by_ip(self):
        # ``host(ip)`` drops the inet /32 suffix so comparisons are against plain addresses.
        with psycopg.connect(self.owner_url, autocommit=True) as conn:
            return conn.execute(
                "SELECT host(ip), succeeded, count(*) FROM auth_login_attempts "
                "WHERE tenant_id=%s GROUP BY host(ip), succeeded",
                (self.tid,),
            ).fetchall()

    def _audit_login_ips(self):
        with psycopg.connect(self.owner_url, autocommit=True) as conn:
            return conn.execute(
                "SELECT action, host(ip) FROM audit_log WHERE tenant_id=%s AND action LIKE 'auth.login.%%'",
                (self.tid,),
            ).fetchall()

    # spec: F70.ac1 — the gateway's DB identity is a non-superuser auth_svc member, not postgres.
    def test_gateway_identity_is_non_superuser_auth_svc_member(self) -> None:
        # Two verification DSN shapes resolve to the same dedicated identity: the keyword
        # conninfo string and the parsed-kwargs mapping.  Neither falls back to the superuser.
        for label, connect in (
            ("conninfo-string", lambda: psycopg.connect(self.auth_conninfo, autocommit=True)),
            ("kwargs", lambda: psycopg.connect(autocommit=True, **self.auth_kwargs)),
        ):
            with self.subTest(dsn=label), connect() as conn:
                current_user, is_super, is_member = conn.execute(
                    "SELECT current_user, "
                    "(SELECT rolsuper FROM pg_roles WHERE rolname=current_user), "
                    "pg_has_role(current_user, 'auth_svc', 'MEMBER')"
                ).fetchone()
                self.assertEqual(self.role_name, current_user)
                self.assertFalse(is_super, "gateway connection must not be a superuser")
                self.assertTrue(is_member, "gateway connection must be an auth_svc member")

        # No fixture role leaks: exactly our one dedicated role exists now, and its registered
        # cleanup removes it.  Close the pool first so the DROP runs with no live session, then
        # assert the role is gone (the LIFO cleanups re-run DROP ROLE IF EXISTS harmlessly).
        with psycopg.connect(self.owner_url, autocommit=True) as conn:
            self.assertEqual(
                1, conn.execute("SELECT count(*) FROM pg_roles WHERE rolname=%s", (self.role_name,)).fetchone()[0]
            )
        self.pool.close()
        self._drop_role()
        with psycopg.connect(self.owner_url, autocommit=True) as conn:
            self.assertEqual(
                0, conn.execute("SELECT count(*) FROM pg_roles WHERE rolname=%s", (self.role_name,)).fetchone()[0]
            )

    # spec: F70.ac1 — distinct forwarded clients produce distinct durable audit rows (real Postgres).
    def test_audit_records_forwarded_client_not_proxy_peer(self) -> None:
        client = self._client()
        self.assertEqual(200, self._login(client, CLIENT_A, EMAIL_A).status_code)
        self.assertEqual(200, self._login(client, CLIENT_B, EMAIL_B).status_code)

        succeeded = {ip for action, ip in self._audit_login_ips() if action == "auth.login.succeeded"}
        # The forwarded client address is durably audited, never the shared proxy peer.
        self.assertEqual({CLIENT_A, CLIENT_B}, succeeded)
        self.assertNotIn(PROXY_PEER, {ip for _, ip in self._audit_login_ips()})

    # spec: F70.ac1 — distinct forwarded clients produce distinct durable throttle rows (real Postgres).
    def test_throttle_buckets_are_keyed_by_forwarded_client(self) -> None:
        client = self._client()
        for _ in range(5):
            self.assertEqual(401, self._login(client, CLIENT_A, EMAIL_A, password="wrong").status_code)
        for _ in range(2):
            self.assertEqual(401, self._login(client, CLIENT_B, EMAIL_B, password="wrong").status_code)

        failed = {ip: count for ip, succeeded, count in self._attempts_by_ip() if not succeeded}
        self.assertEqual(5, failed.get(CLIENT_A))
        self.assertEqual(2, failed.get(CLIENT_B))
        self.assertNotIn(PROXY_PEER, failed)

        # The durable per-client IP bucket is real and forwarding-attributed: a fresh service
        # sees the forwarded CLIENT_A address locked at five failures while CLIENT_B (two) is
        # not.  Reusing CLIENT_A against the other, under-threshold account (EMAIL_B) still
        # locks — the lock follows the forwarded client IP, not the account or the proxy peer.
        repo = self._service()._repo
        self.assertTrue(repo.login_locked(self.tid, EMAIL_A, CLIENT_A, _now(), 5, 900))
        self.assertFalse(repo.login_locked(self.tid, EMAIL_B, CLIENT_B, _now(), 5, 900))
        self.assertTrue(repo.login_locked(self.tid, EMAIL_B, CLIENT_A, _now(), 5, 900))


if __name__ == "__main__":
    unittest.main()
