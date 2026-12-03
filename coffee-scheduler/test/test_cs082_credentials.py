"""Rollback-only CS-082 checks on a disposable PostgreSQL DB migrated to 0036."""

import os
import sys
import unittest
from contextlib import nullcontext
from datetime import UTC, date, datetime
from importlib import import_module
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    import psycopg
except ImportError:
    psycopg = None

DSN = os.environ.get("DATABASE_URL", "").replace("postgresql+psycopg://", "postgresql://")

_EMPLOYEES = """
    INSERT INTO employees (tenant_id, employee_id, role, skill_level, home_location_id,
        hourly_rate, availability_persona, min_hours_week, max_hours_week, dob, is_enrolled, food_protection_cert)
    VALUES (%s, 11, 'Barista', 3, 1, 20, 'open', 0, 40, '1990-01-01', false, true),
           (%s, 12, 'Barista', 3, 1, 20, 'open', 0, 40, '2010-01-01', false, false)
"""


def seed(execute):
    tenant = uuid4()
    execute(
        "INSERT INTO tenants (id, slug, name, status, timezone) VALUES (%s, %s, %s, 'active', 'America/New_York')",
        (tenant, f"credentials-{tenant.hex}", "Credential test"),
    )
    execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s, 1)", (tenant,))
    execute(_EMPLOYEES, (tenant, tenant))
    return tenant


@unittest.skipUnless(DSN and psycopg, "DATABASE_URL and psycopg are required")
class CredentialsDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.conn = self.enterContext(psycopg.connect(DSN))
        self.enterContext(self.conn.transaction(force_rollback=True))
        self.tenant, self.other_tenant = seed(self.conn.execute), seed(self.conn.execute)

    # spec: F77.ac8
    def test_manager_add_and_list_employee_read_only_and_rls(self):
        from fastapi.testclient import TestClient

        from api.app import create_app
        from api.db import GatewayDatabase
        from auth.service import Principal, TenantAuthService
        from data_access.session import open_session_context

        gateway = GatewayDatabase()
        pool = Mock()
        pool.connection.side_effect = lambda: nullcontext(self.conn)
        auth = Mock(spec=TenantAuthService)
        app = create_app(
            auth, fetch_employee_schedule=Mock(), fetch_stores=Mock(), fetch_employee_profile=Mock(),
            availability_database=gateway, onboarding_service=Mock(),
        )
        self.enterContext(patch.object(gateway, "_pool_for_request", return_value=pool))
        client = self.enterContext(TestClient(app, headers={"Authorization": "Bearer fixture"}))
        path = "/employees/11/credentials"
        body = {"credential_type": "food_protection", "valid_from": "2027-05-01", "valid_to": "2027-06-01",
                "document_reference": "FPC-001"}

        auth.authorize_access_request.return_value = Principal(str(self.other_tenant), str(uuid4()), "owner")
        self.assertEqual(client.post(path, json=body | {"document_reference": "Foreign"}).status_code, 201)
        auth.authorize_access_request.return_value = Principal(str(self.tenant), str(uuid4()), "manager")
        added = client.post(path, json=body)
        self.assertEqual(added.status_code, 201, added.text)
        self.assertEqual(client.post(path, json=body).status_code, 409)
        self.assertEqual(client.post(path, json=body | {"valid_to": "2027-05-01"}).status_code, 422)
        self.assertEqual(client.post("/employees/999/credentials", json=body).status_code, 404)
        self.assertEqual(client.post(path, json=body | {"valid_from": "2027-06-01", "valid_to": None}).status_code, 201)
        self.assertEqual(client.post("/employees/12/credentials", json=body).status_code, 201)
        records = client.get(path).json()["credentials"]
        self.assertEqual(len(records), 2)
        self.assertEqual(records[1]["id"], added.json()["id"])
        self.assertEqual(records[1]["document_reference"], "FPC-001")
        self.assertEqual(client.get("/credentials/expiring?within=0").status_code, 422)
        self.assertEqual(client.get("/credentials/expiring?within=30").status_code, 200)
        self.assertEqual(client.get("/me/credentials").status_code, 403)
        auth.authorize_access_request.return_value = Principal(str(self.tenant), str(uuid4()), "read_only")
        self.assertEqual(client.get(path).status_code, 403)
        self.assertEqual(client.get("/credentials/expiring").status_code, 403)

        for employee_id, count in ((11, 2), (12, 1)):
            auth.authorize_access_request.return_value = Principal(
                str(self.tenant), str(uuid4()), "staff", employee_id=employee_id,
            )
            response = client.get("/me/credentials")
            self.assertEqual(response.status_code, 200, response.text)
            own_records = response.json()["credentials"]
            self.assertEqual(len(own_records), count)
            self.assertEqual({record["employee_id"] for record in own_records}, {employee_id})
            self.assertEqual(client.get(path).status_code, 403)
            self.assertEqual(client.get("/credentials/expiring").status_code, 403)
            self.assertEqual(client.post(path, json=body).status_code, 403)
        with self.conn.transaction(force_rollback=True):
            open_session_context(self.conn, role="app_employee", tenant_id=self.tenant, employee_id=11)
            visible = self.conn.execute("SELECT DISTINCT tenant_id, employee_id FROM employee_credentials").fetchall()
            self.assertEqual(visible, [(self.tenant, 11)])
            for statement in (
                "DELETE FROM employee_credentials",
                "UPDATE employee_credentials SET valid_to = NULL",
                "INSERT INTO employee_credentials (tenant_id, employee_id, credential_type, valid_from) "
                "VALUES (app_current_tenant(), 11, 'minor_work_permit', '2027-05-01')",
            ):
                with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.conn.transaction():
                    self.conn.execute(statement)

    # spec: F77.ac8
    # spec: F77.ac2
    def test_expiry_warning_tiers_use_tenant_local_day(self):
        from agents.scheduler.inputs import CredentialPeriod, load_employees
        from api.credentials import expiring
        from data_access.session import open_session_context

        self.conn.execute("""
            INSERT INTO employee_credentials (tenant_id, employee_id, credential_type, valid_from, valid_to)
            VALUES (%s, 11, 'food_protection', '2027-01-01', '2027-06-01'),
                   (%s, 11, 'food_protection', '2027-06-01', '2027-06-08'),
                   (%s, 11, 'food_protection', '2027-06-08', '2027-06-10'),
                   (%s, 11, 'minor_work_permit', '2027-01-01', '2027-07-01'),
                   (%s, 12, 'food_protection', '2027-01-01', '2027-07-02'),
                   (%s, 12, 'minor_work_permit', '2027-01-01', NULL)
        """, (self.tenant,) * 6)
        now = datetime(2027, 6, 2, 2, tzinfo=UTC)
        open_session_context(self.conn, role="app_ro", tenant_id=self.tenant)
        result = expiring(self.conn, 30, now=now)
        self.assertEqual(result["today"], date(2027, 6, 1))
        self.assertEqual(
            [(row["days_until_expiry"], row["warning"]) for row in result["credentials"]],
            [(7, "Action required: expires in 7 day(s)"), (30, "Expires within 30 days")],
        )
        self.assertEqual(len(expiring(self.conn, 7, now=now)["credentials"]), 1)
        active_day = date(2027, 6, 1)
        employees = load_employees(self.conn, target_window=(active_day, active_day))
        employee = next(row for row in employees if row.employee_id == 11)
        self.assertEqual(employee.credentials, (
            CredentialPeriod("food_protection", active_day, date(2027, 6, 8)),
            CredentialPeriod("minor_work_permit", date(2027, 1, 1), date(2027, 7, 1)),
        ))



@unittest.skipUnless(DSN and psycopg, "DATABASE_URL and psycopg are required")
class CredentialsMigrationTests(unittest.TestCase):
    # spec: F77.ac6
    # spec: F77.ac8
    def test_round_trip_backfills_every_legacy_certified_employee(self):
        from alembic.migration import MigrationContext
        from alembic.operations import Operations
        from sqlalchemy import create_engine

        migration = import_module("db.migrations.versions.0036_cs082_credentials")
        engine = create_engine("postgresql+psycopg://", creator=lambda: psycopg.connect(DSN))
        self.addCleanup(engine.dispose)
        with engine.connect() as conn, Operations.context(MigrationContext.configure(conn)):
            execute = conn.exec_driver_sql
            try:
                tenant = seed(execute)
                import_module("db.migrations.versions.0046_cs079_due_reservation_lookup").downgrade()
                import_module("db.migrations.versions.0045_cs079_claim_outcome_inbox").downgrade()
                import_module("db.migrations.versions.0044_cs021d_actual_review_lookup").downgrade()
                import_module("db.migrations.versions.0043_cs079_quote_acknowledgement").downgrade()
                import_module("db.migrations.versions.0042_cs021d_actual_supervision").downgrade()
                import_module("db.migrations.versions.0041_cs021d_publication_evidence").downgrade()
                import_module("db.migrations.versions.0040_cs021d_supervision_intake").downgrade()
                import_module("db.migrations.versions.0039_cs021d_site_supervision").downgrade()
                migration.downgrade()
                self.assertIsNone(execute("SELECT to_regclass('public.employee_credentials')").scalar_one())
                self.assertTrue(execute(
                    "SELECT food_protection_cert FROM employees WHERE tenant_id = %s AND employee_id = 11",
                    (tenant,),
                ).scalar_one())
                migration.upgrade()
                rows = execute("""
                    SELECT credential_type, valid_from, valid_to FROM employee_credentials WHERE tenant_id = %s
                """, (tenant,)).all()
                self.assertEqual(rows, [("food_protection", date.min, None)])
                self.assertFalse(execute("""
                    SELECT EXISTS (
                        SELECT 1 FROM employees e WHERE e.food_protection_cert IS TRUE
                        AND NOT EXISTS (
                            SELECT 1 FROM employee_credentials c
                            WHERE (c.tenant_id, c.employee_id) = (e.tenant_id, e.employee_id)
                              AND c.credential_type = 'food_protection' AND c.valid_to IS NULL
                        )
                    )
                """).scalar_one())
            finally:
                conn.rollback()


if __name__ == "__main__":
    unittest.main()
