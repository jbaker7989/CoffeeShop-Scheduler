"""BUG-057 regression: routed production must configure a usable trusted proxy.

The BUG-045 client-IP fix only works when ``TRUSTED_PROXY_CIDRS`` names the real
ingress/Next hop.  With routing enabled in production but no (or an unusable)
trusted network, ``extract_client_ip`` can never trust the forwarding chain, so
every client collapses onto the proxy's own address and the per-client login
throttle and audit attribution silently degrade to a shared bucket.  The opt-in
production startup path must therefore reject missing, blank, all-delimiter or
global-catch-all trusted networks with the established ``RoutingConfigurationError``
*before* the gateway starts.  Development and routing-disabled startup keep their
existing local behaviour, and the reviewed untrusted-peer forwarding boundary is
unchanged.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

SCHEDULER_ROOT = Path(__file__).resolve().parents[1]
if str(SCHEDULER_ROOT) not in sys.path:
    sys.path.insert(0, str(SCHEDULER_ROOT))


LOGIN = {"tenant_slug": "maven-demo", "email": "owner@maven.example", "password": "correct horse battery staple"}


class TrustedProxyStartupTests(unittest.TestCase):
    """The environment/startup path fails closed on unusable trusted networks."""

    def _env(self, **overrides):
        env = {
            "TENANT_ROUTING_ENABLED": "true",
            "TENANT_ROUTING_MODE": "production",
            "TENANT_PLATFORM_SUFFIX": "coffeescheduler.com",
            "TENANT_HTTPS_ENABLED": "true",
            "TRUSTED_PROXY_CIDRS": "10.0.0.0/8",
        }
        env.update(overrides)
        return env

    # spec: F70.ac1 — routed production attributes the real client before any data access.
    def test_production_with_explicit_cidr_starts(self) -> None:
        from api.routing import TenantRoutingConfig

        config = TenantRoutingConfig.from_environment(self._env())
        self.assertEqual("production", config.mode)
        self.assertEqual(("10.0.0.0/8",), config.trusted_proxy_cidrs)

    # spec: F70.ac1 — "prod" normalizes to production and is still validated.
    def test_normalized_production_mode_is_validated(self) -> None:
        from api.routing import RoutingConfigurationError, TenantRoutingConfig

        with self.assertRaises(RoutingConfigurationError):
            TenantRoutingConfig.from_environment(self._env(TENANT_ROUTING_MODE="prod", TRUSTED_PROXY_CIDRS=""))

    # spec: F70.ac1 — missing/blank/all-delimiter trusted networks refuse at startup.
    def test_missing_blank_or_all_delimiter_cidrs_refuse(self) -> None:
        from api.routing import RoutingConfigurationError, TenantRoutingConfig

        for value in ("", "   ", ",", ", ,,"):
            with self.subTest(value=repr(value)):
                env = self._env()
                env.pop("TRUSTED_PROXY_CIDRS") if value is None else env.__setitem__("TRUSTED_PROXY_CIDRS", value)
                with self.assertRaises(RoutingConfigurationError):
                    TenantRoutingConfig.from_environment(env)

    # spec: F70.ac1 — an entirely absent variable also refuses in routed production.
    def test_absent_cidr_variable_refuses(self) -> None:
        from api.routing import RoutingConfigurationError, TenantRoutingConfig

        env = self._env()
        env.pop("TRUSTED_PROXY_CIDRS")
        with self.assertRaises(RoutingConfigurationError):
            TenantRoutingConfig.from_environment(env)

    # spec: F70.ac1 — a global catch-all would trust every peer and is rejected.
    def test_global_catch_all_ranges_refuse(self) -> None:
        from api.routing import RoutingConfigurationError, TenantRoutingConfig

        for value in ("0.0.0.0/0", "::/0", "10.0.0.0/8,0.0.0.0/0"):
            with self.subTest(value=value):
                with self.assertRaises(RoutingConfigurationError):
                    TenantRoutingConfig.from_environment(self._env(TRUSTED_PROXY_CIDRS=value))

    # spec: F70.ac1 — an invalid CIDR still raises the established configuration error.
    def test_invalid_cidr_refuses(self) -> None:
        from api.routing import RoutingConfigurationError, TenantRoutingConfig

        with self.assertRaises(RoutingConfigurationError):
            TenantRoutingConfig.from_environment(self._env(TRUSTED_PROXY_CIDRS="not-a-cidr"))

    # spec: F70.ac1 — development startup keeps its existing local behaviour (no trusted proxy needed).
    def test_development_startup_without_trusted_proxy_is_allowed(self) -> None:
        from api.routing import TenantRoutingConfig

        config = TenantRoutingConfig.from_environment(self._env(TENANT_ROUTING_MODE="development", TRUSTED_PROXY_CIDRS=""))
        self.assertEqual("development", config.mode)
        self.assertEqual((), config.trusted_proxy_cidrs)

    # spec: F70.ac1 — routing disabled returns no config and never consults the trusted networks.
    def test_routing_disabled_returns_none(self) -> None:
        import os
        from unittest import mock

        from api.config import tenant_routing_config_from_env

        with mock.patch.dict(os.environ, {"TENANT_ROUTING_ENABLED": "false"}, clear=False):
            self.assertIsNone(tenant_routing_config_from_env())

    # spec: F70.ac1 — the production startup helper refuses an unusable trusted network.
    def test_startup_helper_refuses_routed_production_without_cidr(self) -> None:
        import os
        from unittest import mock

        from api.config import tenant_routing_config_from_env
        from api.routing import RoutingConfigurationError

        env = {
            "TENANT_ROUTING_ENABLED": "true",
            "TENANT_ROUTING_MODE": "production",
            "TENANT_PLATFORM_SUFFIX": "coffeescheduler.com",
            "TENANT_HTTPS_ENABLED": "true",
            "TRUSTED_PROXY_CIDRS": "",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            with self.assertRaises(RoutingConfigurationError):
                tenant_routing_config_from_env()


class TrustedProxyGatewayAttributionTests(unittest.TestCase):
    """The real gateway attributes distinct synthetic clients behind a trusted proxy."""

    def _client(self, *, peer, trusted, base_url="https://maven-demo.coffeescheduler.com"):
        from fastapi.testclient import TestClient

        from api.app import create_app
        from api.routing import TenantRoutingConfig
        from auth.service import TenantAuthService

        self.service = TenantAuthService.for_contract_fixture()
        app = create_app(
            self.service,
            fetch_stores=lambda _: [],
            routing_config=TenantRoutingConfig(
                mode="production", platform_suffix="coffeescheduler.com", trusted_proxy_cidrs=trusted,
            ),
            tenant_lookup=lambda _: "00000000-0000-0000-0000-000000000001",
        )
        return TestClient(app, base_url=base_url, client=peer)

    # spec: F70.ac1 — two trusted-proxy clients get independent throttle/audit attribution (IPv4).
    def test_distinct_ipv4_clients_audited_independently(self) -> None:
        client = self._client(peer=("203.0.113.8", 4444), trusted=("203.0.113.0/24",))
        ok = client.post("/auth/login", json=LOGIN, headers={"x-forwarded-for": "198.51.100.10"})
        self.assertEqual(200, ok.status_code, ok.text)
        self.assertEqual("198.51.100.10", self.service._repo.audit_entries[-1].ip)
        # A second distinct client behind the same proxy is attributed to its own address.
        client.post("/auth/login", json=LOGIN, headers={"x-forwarded-for": "198.51.100.11"})
        self.assertEqual("198.51.100.11", self.service._repo.audit_entries[-1].ip)

    # spec: F70.ac1 — IPv6 clients behind an IPv6-CIDR proxy are attributed to the forwarded address.
    def test_trusted_ipv6_proxy_uses_forwarded_client(self) -> None:
        client = self._client(peer=("2001:db8::1", 4444), trusted=("2001:db8::/32",))
        ok = client.post("/auth/login", json=LOGIN, headers={"x-forwarded-for": "2001:db8:abcd::10"})
        self.assertEqual(200, ok.status_code, ok.text)
        self.assertEqual("2001:db8:abcd::10", self.service._repo.audit_entries[-1].ip)

    # spec: F70.ac1 — an untrusted direct peer cannot spoof the client via forwarding headers.
    def test_untrusted_peer_ignores_forwarded_values(self) -> None:
        client = self._client(peer=("198.51.100.44", 4444), trusted=("203.0.113.0/24",))
        ok = client.post("/auth/login", json=LOGIN, headers={"x-forwarded-for": "192.0.2.77"})
        self.assertEqual(200, ok.status_code, ok.text)
        self.assertEqual("198.51.100.44", self.service._repo.audit_entries[-1].ip)


class BUG089ConfigBoundaryTests(unittest.TestCase):
    """BUG-089: an explicit production config object is the same unavoidable boundary.

    The earlier fix only guarded ``from_environment``, so a caller could build
    ``TenantRoutingConfig(mode="production", ...)`` directly and hand it to ``create_app``,
    standing up a routed-production gateway with no trusted networks.  Validation now lives
    in ``__post_init__`` so every construction path — the environment builder and an explicit
    object — fails closed identically.
    """

    # spec: F70.ac1 — a directly-constructed production config without trusted networks refuses.
    def test_direct_production_construction_without_cidr_refuses(self) -> None:
        from api.routing import RoutingConfigurationError, TenantRoutingConfig

        with self.assertRaises(RoutingConfigurationError):
            TenantRoutingConfig(mode="production", platform_suffix="coffeescheduler.com")

    # spec: F70.ac1 — a directly-constructed production config with a catch-all refuses.
    def test_direct_production_construction_with_catch_all_refuses(self) -> None:
        from api.routing import RoutingConfigurationError, TenantRoutingConfig

        for value in ("0.0.0.0/0", "::/0"):
            with self.subTest(value=value):
                with self.assertRaises(RoutingConfigurationError):
                    TenantRoutingConfig(
                        mode="production", platform_suffix="coffeescheduler.com", trusted_proxy_cidrs=(value,)
                    )

    # spec: F70.ac1 — the app factory cannot build a routed-production gateway without a usable proxy.
    def test_create_app_refuses_production_without_trusted_proxy(self) -> None:
        from api.routing import RoutingConfigurationError, TenantRoutingConfig

        # The config object is the boundary: it raises before it can reach ``create_app``.
        with self.assertRaises(RoutingConfigurationError):
            TenantRoutingConfig(mode="production", platform_suffix="coffeescheduler.com", trusted_proxy_cidrs=())

    # spec: F70.ac1 — a valid explicit production config builds a working gateway (green).
    def test_create_app_builds_with_valid_production_config(self) -> None:
        from fastapi.testclient import TestClient

        from api.app import create_app
        from api.routing import TenantRoutingConfig
        from auth.service import TenantAuthService

        app = create_app(
            TenantAuthService.for_contract_fixture(),
            fetch_stores=lambda _: [],
            routing_config=TenantRoutingConfig(
                mode="production", platform_suffix="coffeescheduler.com", trusted_proxy_cidrs=("203.0.113.0/24",)
            ),
            tenant_lookup=lambda _: "00000000-0000-0000-0000-000000000001",
        )
        client = TestClient(app, base_url="https://maven-demo.coffeescheduler.com", client=("203.0.113.8", 4444))
        ok = client.post("/auth/login", json=LOGIN, headers={"x-forwarded-for": "198.51.100.10"})
        self.assertEqual(200, ok.status_code, ok.text)

    # spec: F70.ac1 — a directly-constructed development config needs no trusted proxy.
    def test_direct_development_construction_without_cidr_is_allowed(self) -> None:
        from api.routing import TenantRoutingConfig

        config = TenantRoutingConfig(mode="development", platform_suffix="coffeescheduler.com")
        self.assertEqual("development", config.mode)
        self.assertEqual((), config.trusted_proxy_cidrs)


if __name__ == "__main__":
    unittest.main()
