"""CS-113 browser cookie paths in the canonical development tenant topology."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

SCHEDULER_ROOT = Path(__file__).resolve().parents[1]
if str(SCHEDULER_ROOT) not in sys.path:
    sys.path.insert(0, str(SCHEDULER_ROOT))

from fastapi.testclient import TestClient

from api.app import create_app
from api.routing import TenantRoutingConfig
from auth.api import BrowserCookieConfig
from auth.service import TenantAuthService


class RecoveryPathTests(unittest.TestCase):
    def setUp(self) -> None:
        self.service = TenantAuthService.for_contract_fixture()
        self.app = create_app(
            self.service,
            routing_config=TenantRoutingConfig(
                mode="development", platform_suffix="coffeescheduler.com", development_host="localhost",
            ),
            tenant_lookup=lambda slug: {
                "maven-demo": "00000000-0000-0000-0000-000000000001",
                "other": "00000000-0000-0000-0000-000000000002",
            }.get(slug),
        )
        self.client = TestClient(self.app, base_url="https://localhost")
        credential = "correct horse battery staple"
        payload = {"tenant_slug": "maven-demo", "email": "owner@maven.example"}
        payload["password"] = credential
        self.login = self.client.post("/t/maven-demo/auth/browser/login", json=payload)
        self.assertEqual(self.login.status_code, 200, self.login.text)
        self.cfg = BrowserCookieConfig()

    def remove_access_cookie(self) -> None:
        for cookie in list(self.client.cookies.jar):
            if cookie.name == self.cfg.access_name:
                self.client.cookies.delete(cookie.name, domain=cookie.domain, path=cookie.path)

    # spec: F61.ac14 — the browser actually attaches the refresh cookie at the tenant path.
    def test_expired_access_cookie_renews_at_canonical_development_path(self) -> None:
        self.remove_access_cookie()
        self.assertEqual(self.client.get("/t/maven-demo/me").status_code, 401)
        response = self.client.post("/t/maven-demo/auth/browser/refresh", headers={"origin": "https://localhost"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.client.get("/t/maven-demo/me").status_code, 200)

    # spec: F61.ac14 — both login and rotation retain a narrowly scoped HttpOnly refresh cookie.
    def test_cookie_path_survives_rotation(self) -> None:
        name = self.cfg.refresh_name
        for response in (
            self.login,
            self.client.post("/t/maven-demo/auth/browser/refresh", headers={"origin": "https://localhost"}),
        ):
            self.assertEqual(response.status_code, 200, response.text)
            self.assertNotIn(name, response.json())
            cookie = next(cookie for cookie in response.cookies.jar if cookie.name == name)
            self.assertEqual(cookie.path, "/t/maven-demo/auth/browser")
            self.assertTrue(cookie.secure)
            self.assertIn("HttpOnly", cookie._rest)

    # spec: F70.ac5 — another tenant path never receives the original tenant's refresh cookie.
    def test_foreign_tenant_refresh_is_rejected_without_consuming_original(self) -> None:
        self.remove_access_cookie()
        foreign = self.client.post("/t/other/auth/browser/refresh")
        self.assertEqual(foreign.status_code, 401)
        own = self.client.post("/t/maven-demo/auth/browser/refresh")
        self.assertEqual(own.status_code, 200, own.text)


if __name__ == "__main__":
    unittest.main()
