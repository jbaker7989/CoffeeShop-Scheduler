"""Scoped synthetic reviewed planned-supervision fixtures for CS-021d downstream tests.

After the canonical ``NYC-FPC-COVERAGE`` activation (migration 0047), the verified site-coverage
rule binds on every NYC store-day, and the solver/F10 entry points fail closed until reviewed
planned evidence is present. These helpers inject *explicitly synthetic* reviewed planned evidence
inside a caller-owned transaction (rollback-scoped). They never fabricate actual-presence
observations, never mutate canonical rule verification, and never touch the canonical workbook or
seed. Use them to exercise the eligible, missing and partial reviewed-evidence paths.
"""

from contextlib import contextmanager
from datetime import datetime, time, timedelta

_SOURCE = "cs021d-synthetic-review"


@contextmanager
def _writer(conn):
    """Seed reviewed evidence as the owning login, then restore the caller's transaction role.

    The ``store_supervision_*`` tables grant writes only to ``supervision_ops`` and force row
    security, so a test running under ``app_rw``/``app_ro`` cannot insert directly. Tests connect as
    the owning superuser login, so we drop the transaction-local role for the inserts and set it back
    afterwards. ``app.tenant_id`` is a local GUC and survives the role change unchanged.
    """
    role = conn.execute("SELECT current_user").fetchone()[0]
    conn.execute("RESET ROLE")
    try:
        yield
    finally:
        conn.execute(f"SET LOCAL ROLE {_ident(role)}")


def _ident(role):
    if not role.replace("_", "").isalnum():
        raise ValueError(f"unexpected role identifier {role!r}")
    return role


def _bounds(day, zone, window):
    open_hour, close_hour = window
    return (datetime.combine(day, time(open_hour), zone),
            datetime.combine(day, time(close_hour), zone))


def _adult_certified_at(conn, tenant_id, location_id, day):
    """Return an adult employee at the store plus their food-protection credential id.

    The canonical seed backfills every ``food_protection_cert`` flag as an undated legacy credential
    (``valid_from`` 0001-01-01, no document reference), which the exact rule deliberately rejects. We
    reuse that credential id and upgrade it into a reviewed, dated credential, so the synthetic
    supervisor is eligible without colliding with the unique active-credential key.
    """
    cutoff = day.replace(year=day.year - 18)
    row = conn.execute(
        """
        SELECT e.employee_id, c.id FROM employees e
        JOIN employee_credentials c ON (c.tenant_id, c.employee_id) = (e.tenant_id, e.employee_id)
        WHERE e.tenant_id = %s AND e.home_location_id = %s AND e.deleted_at IS NULL
          AND e.dob IS NOT NULL AND e.dob <= %s
          AND c.credential_type = 'food_protection' AND c.valid_to IS NULL
        ORDER BY e.employee_id LIMIT 1
        """,
        (tenant_id, location_id, cutoff),
    ).fetchone()
    if row is None:
        raise AssertionError(f"no adult certified employee at location {location_id} for synthetic supervision")
    return row[0], row[1]


def seed_planned_coverage(conn, *, tenant_id, location_id, day, zone, window=(9, 11),
                          operating=None, supervisor_employee_id=None, with_duty=True,
                          document_reference="reviewed-credential-fixture"):
    """Record one eligible reviewed store-day.

    Inserts a dated food-protection credential with a document reference for an adult supervisor and
    an operating interval fully covered by that supervisor's on-duty time, so the verified rule
    resolves to continuous coverage. ``window`` gives the operating block as local ``(open_hour,
    close_hour)``; pass ``operating=(start, end)`` with timezone-aware datetimes instead to seed an
    exact instant span (for example a DST day where local hours do not map cleanly). Pass
    ``with_duty=False`` for the *partial* path (operating hours reviewed but no eligible supervisor on
    duty), which is a real coverage gap. Returns the supervisor employee id (or ``None`` when
    ``with_duty`` is false).
    """
    start, end = operating if operating is not None else _bounds(day, zone, window)
    with _writer(conn):
        conn.execute(
            """
            INSERT INTO store_supervision_operating_days
                (tenant_id, location_id, local_day, operating, source_ref)
            VALUES (%s, %s, %s, tstzmultirange(tstzrange(%s, %s, '[)')), %s)
            """,
            (tenant_id, location_id, day, start, end, _SOURCE),
        )
        if not with_duty:
            return None
        if supervisor_employee_id is None:
            supervisor_employee_id, credential = _adult_certified_at(conn, tenant_id, location_id, day)
        else:
            existing = conn.execute(
                """SELECT id FROM employee_credentials
                   WHERE tenant_id = %s AND employee_id = %s AND credential_type = 'food_protection'
                     AND valid_to IS NULL ORDER BY id LIMIT 1""",
                (tenant_id, supervisor_employee_id),
            ).fetchone()
            credential = existing[0] if existing else None
        if credential is None:
            # The supervisor carries no legacy credential (e.g. a bespoke fixture employee), so mint
            # a fresh dated reviewed credential rather than upgrading an existing undated one.
            credential, = conn.execute(
                """INSERT INTO employee_credentials
                       (tenant_id, employee_id, credential_type, valid_from, document_reference)
                   VALUES (%s, %s, 'food_protection', %s, %s) RETURNING id""",
                (tenant_id, supervisor_employee_id, day - timedelta(days=365), document_reference),
            ).fetchone()
        else:
            conn.execute(
                """
                UPDATE employee_credentials SET valid_from = %s, document_reference = %s
                WHERE tenant_id = %s AND id = %s
                """,
                (day - timedelta(days=365), document_reference, tenant_id, credential),
            )
        conn.execute(
            """
            INSERT INTO store_supervision_duty
                (tenant_id, location_id, local_day, employee_id, credential_id, on_duty, source_ref)
            VALUES (%s, %s, %s, %s, %s, tstzmultirange(tstzrange(%s, %s, '[)')), %s)
            """,
            (tenant_id, location_id, day, supervisor_employee_id, credential, start, end, _SOURCE),
        )
    return supervisor_employee_id


def seed_reviewed_closure(conn, *, tenant_id, location_id, day):
    """Record one reviewed closure (empty operating), which supersedes the legacy certificate proxy
    without imposing any supervision obligation for the day."""
    with _writer(conn):
        conn.execute(
            """
            INSERT INTO store_supervision_operating_days
                (tenant_id, location_id, local_day, operating, source_ref)
            VALUES (%s, %s, %s, '{}'::tstzmultirange, %s)
            """,
            (tenant_id, location_id, day, _SOURCE),
        )


def _tenant_stores(conn, tenant_id):
    return [row[0] for row in conn.execute(
        "SELECT location_id FROM stores WHERE tenant_id = %s ORDER BY location_id", (tenant_id,),
    ).fetchall()]


def seed_all_stores(conn, *, tenant_id, days, zone, closure=False, **kwargs):
    """Seed every tenant store across ``days`` so ``assemble_solver_inputs`` finds complete reviewed
    evidence for the whole requested horizon. Uses closures when ``closure`` is set, otherwise
    eligible coverage."""
    for location_id in _tenant_stores(conn, tenant_id):
        for day in days:
            if closure:
                seed_reviewed_closure(conn, tenant_id=tenant_id, location_id=location_id, day=day)
            else:
                seed_planned_coverage(conn, tenant_id=tenant_id, location_id=location_id,
                                      day=day, zone=zone, **kwargs)
