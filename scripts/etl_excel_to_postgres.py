"""CS-044: idempotently load Excel fixtures into the F47 PostgreSQL schema.

Run: python3 scripts/etl_excel_to_postgres.py --database-url "$DATABASE_URL"
"""
import argparse
import json
import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pandas as pd
import psycopg
from psycopg.types.range import Range

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA = ROOT / "data"
# F26.ac11 canonical demo window: the approved maven-demo COV-FPC coverage window begins 2026-01-01
# (inclusive) so it reconciles against its verified NYC supervision rule without a spurious pre-window
# date gap. The approval covers ONLY the maven-demo tenant and the exact COV-FPC row, so the finite
# lower bound is applied to that tenant+row alone; every other coverage row (including any other LAW
# reference, and COV-FPC loaded for a different tenant) keeps the unbounded always-in-effect window
# (F34 AC3). This bounds the DEMO coverage window; it is not a claim about the statute's enactment date.
CANONICAL_TENANT_SLUG = "maven-demo"
FPC_COVERAGE_RULE = "COV-FPC"  # mirrors compliance.supervision.LEGACY_COVERAGE_RULE
DEMO_WINDOW_START = date(2026, 1, 1)


def coverage_validity(rule_id, tenant_slug):
    """Derive a coverage row's validity daterange.

    Business-assumption coverage is unbounded (always-in-effect). The ONE approved exception
    (F26.ac11) is the maven-demo COV-FPC LAW reference, which carries the finite supported demo
    window [2026-01-01,). The 2025-12-10 approval is scoped to the maven-demo tenant and the exact
    COV-FPC row, so the finite bound is applied ONLY for that tenant+rule_id; every other row
    (including another LAW reference, or COV-FPC loaded for a different tenant) stays unbounded.
    """
    approved = tenant_slug == CANONICAL_TENANT_SLUG and rule_id == FPC_COVERAGE_RULE
    return Range(DEMO_WINDOW_START if approved else None, None, "[)")


FPC_LABOR_RULE = "NYC-FPC-COVERAGE"
# The exact demo-approved NYC-FPC-COVERAGE verification signature carried by the DEFAULT workbook. The
# 2025-12-10 approval (CS-021d/CS-022) is scoped to the maven-demo seed. When the SAME default workbook is
# loaded for a NON-demo tenant, this demo approval must not leak into that tenant's labor_rules: the row is
# bound back to its unverified, demo-independent state (status VERIFY, verified_on/source_url cleared, note
# replaced) while the rule's legal ENCODING (metric/citation) stays, so the tenant must record its own
# approval before the gate treats it as verified. A row whose verification signature DIFFERS is an
# independently verified CUSTOMER input and is left untouched (mirrors the global-template boundary).
FPC_APPROVED_SIGNATURE = {
    "metric": "supervising_certified_staff_on_site",
    "verification_status": "VERIFIED",
    "verified_on": date(2025, 12, 10),
    "source_citation": "NYC Health Code Article 81 §81.15(a)",
    "source_url": "https://www.nyc.gov/assets/doh/downloads/pdf/about/healthcode/health-code-article81.pdf#page=19",
}
FPC_NON_DEMO_NOTE = (
    "Food Protection Certificate supervisor coverage (NYC Health Code Article 81 §81.15(a)). Loaded for a "
    "non-demo tenant: verification is NOT inherited. The maven-demo demo approval (2025-12-10) is scoped to "
    "that seed; this tenant must obtain and record its own approval before the rule is marked VERIFIED. "
    "Stays VERIFY until then."
)


def _as_date(value):
    return value.date() if isinstance(value, datetime) else value


def neutralize_non_demo_fpc(labor_rows, tenant_slug):
    """Strip the demo-approved NYC-FPC-COVERAGE verification for a non-demo tenant.

    Applies ONLY to the exact default demo-approved row (full verification-signature match) loaded for a
    tenant other than maven-demo, so an independently verified customer row is never stripped.
    """
    if tenant_slug == CANONICAL_TENANT_SLUG:
        return
    for row in labor_rows:
        if row.get("rule_id") != FPC_LABOR_RULE:
            continue
        actual = {**row, "verified_on": _as_date(row.get("verified_on"))}
        if any(actual.get(field) != expected for field, expected in FPC_APPROVED_SIGNATURE.items()):
            continue  # a differing signature is independently verified customer input — leave it.
        row["verification_status"] = "VERIFY"
        row["verified_on"] = None
        row["source_url"] = None
        row["notes"] = FPC_NON_DEMO_NOTE


BULK_TABLES = {"transactions", "weather_hourly", "weather_daily", "rule_eval_log"}
TENANT = "00000000-0000-0000-0000-000000000001"
LEGACY_UUID_NAMESPACE = uuid.UUID("0d5e1989-2bc3-4d60-8ddc-1d65b3b6c044")

PUBLIC_TABLES = {
    "employer_config", "stores", "store_hours", "stations", "fixed_tasks", "coverage_rules",
    "shift_rules", "cost_targets", "throughput_standards", "demand_adjustments", "taxonomy_meta",
    "product_taxonomy", "calibration_log", "employees", "labor_rules", "consent_waivers",
    "school_calendars", "school_calendar_days", "holidays", "rule_eval_log", "schedules", "shifts",
    "transactions", "weather_codes", "weather_hourly", "weather_daily",
}
LOAD_ORDER = ["weather_codes", "taxonomy_meta", "stores", "store_hours", "school_calendars",
    "school_calendar_days", "holidays", "employer_config", "stations", "fixed_tasks", "coverage_rules",
    "shift_rules", "cost_targets", "throughput_standards", "demand_adjustments", "product_taxonomy",
    "calibration_log", "employees", "labor_rules", "consent_waivers", "schedules", "shifts",
    "rule_eval_log", "transactions", "weather_hourly", "weather_daily", "employee_pii"]

KEYS = {
    "employer_config": ("tenant_id", "employer_id"), "stores": ("tenant_id", "location_id"),
    "store_hours": ("tenant_id", "location_id", "day_of_week"), "stations": ("tenant_id", "station_id"),
    "fixed_tasks": ("tenant_id", "task_id"), "coverage_rules": ("tenant_id", "rule_id"),
    "shift_rules": ("tenant_id", "rule_id"), "cost_targets": ("tenant_id", "location_id"),
    "throughput_standards": ("tenant_id", "product_category"),
    "demand_adjustments": ("tenant_id", "adjustment_id"),
    "taxonomy_meta": ("tenant_id", "taxonomy_version"), "product_taxonomy": ("tenant_id", "product_id"),
    "calibration_log": ("tenant_id", "calibration_id"), "employees": ("tenant_id", "employee_id"),
    "employee_pii": ("tenant_id", "employee_id"),
    "labor_rules": ("tenant_id", "rule_id", "effective_from"),
    "consent_waivers": ("tenant_id", "waiver_id"),
    "school_calendars": ("tenant_id", "calendar_id"),
    "school_calendar_days": ("tenant_id", "calendar_id", "date"), "holidays": ("tenant_id", "holiday_id"),
    "rule_eval_log": ("tenant_id", "eval_id", "evaluated_at"), "schedules": ("tenant_id", "schedule_id"),
    "shifts": ("tenant_id", "shift_id"),
    "transactions": ("tenant_id", "transaction_id", "transaction_date"),
    "weather_codes": ("weather_code",), "weather_hourly": ("tenant_id", "location_id", "date", "hour"),
    "weather_daily": ("tenant_id", "location_id", "date"),
}


class ETLValidationError(ValueError):
    pass


@dataclass
class Snapshot:
    tables: dict


@dataclass
class LoadReport:
    source_counts: dict
    target_counts: dict
    anomalies: list


# BUG-005 / D7: read numeric-looking identifiers according to the destination column's
# declared text type (migration 0001), never according to their apparent value shape.
# A value preserved as an Excel text cell can retain leading zeros this way. If Excel
# stored it as a numeric cell, those zeros are already absent from the source and no
# reader can reconstruct them; this policy deliberately does not fabricate digits.
TEXT_SOURCE_COLUMNS = {
    "Staff_PII": {"ssn", "zipcode-address"},
}


def null(value):
    if value is None or pd.isna(value):
        return None
    # Coerce whole-number floats (pandas reads nullable integer columns as float, e.g.
    # 89250.0) back to int so they COPY into integer columns. Strings are left untouched,
    # so zero-padded text identifiers read as text keep their leading zeros (BUG-005).
    return int(value) if isinstance(value, float) and value.is_integer() else value


def rows(path, sheet):
    text_columns = TEXT_SOURCE_COLUMNS.get(sheet)
    dtype = {column: str for column in text_columns} if text_columns else None
    frame = pd.read_excel(path, sheet_name=sheet, dtype=dtype)
    return [{str(k): null(v) for k, v in row.items()} for row in frame.to_dict("records")]


def employee_id(value):
    value = null(value)
    if value is None:
        return None
    match = re.search(r"(\d+)$", str(value))
    if not match:
        raise ETLValidationError(f"employee_id {value!r} has no numeric suffix")
    return int(match.group(1))


def legacy_uuid(value):
    return None if null(value) is None else uuid.uuid5(LEGACY_UUID_NAMESPACE, str(value))


def rename(row, names):
    return {target: row.get(source) for source, target in names.items()}


def with_tenant(items):
    return [{"tenant_id": TENANT, **item} for item in items]


def read_snapshot(data_dir=DEFAULT_DATA, include_pii=False, tenant_slug=CANONICAL_TENANT_SLUG):
    data_dir = Path(data_dir)
    standards, rules, staff, sales, weather = (data_dir / "coffee_shop_labor_standards.xlsx",
        data_dir / "coffee_shop_labor_rules.xlsx", data_dir / "coffee_shop_staff.xlsx",
        data_dir / "coffee_shop_sales.xlsx", data_dir / "weather_forecast.xlsx")
    needed = [standards, rules, staff, sales, weather]
    if any(not path.exists() for path in needed):
        raise ETLValidationError(f"missing required workbook(s): {[str(p) for p in needed if not p.exists()]}")
    t = {}
    profile = rows(standards, "Store_Profile")
    t["stores"] = with_tenant([rename(r, {"location_id":"location_id", "store_location":"store_location",
        "max_staff_on_floor":"max_staff_on_floor", "stations":"stations", "profile_type":"profile_type", "basis":"basis"})
        for _, r in sorted({r["location_id"]: r for r in profile}.items())])
    t["store_hours"] = with_tenant([rename(r, {"location_id":"location_id", "day_of_week":"day_of_week",
        "open_time":"open_time", "close_time":"close_time", "pre_open_minutes":"pre_open_minutes",
        "post_close_minutes":"post_close_minutes", "first_staff_in":"first_staff_in", "last_staff_out":"last_staff_out"}) for r in profile])
    direct = {"Employer_Config":"employer_config", "Stations":"stations", "Fixed_Tasks":"fixed_tasks",
        "Coverage_Rules":"coverage_rules", "Shift_Rules":"shift_rules", "Cost_Targets":"cost_targets",
        "Demand_Adjustments":"demand_adjustments", "Calibration_Log":"calibration_log",
        "Product_Taxonomy":"product_taxonomy", "Taxonomy_Meta":"taxonomy_meta"}
    for sheet, table in direct.items():
        t[table] = with_tenant(rows(standards if sheet not in {"Employer_Config"} else rules, sheet))
    # The workbooks use ALL for rules/tasks applying across every location; F47 models that as NULL.
    for table in ("stations", "coverage_rules", "demand_adjustments"):
        for row in t[table]:
            if not isinstance(row.get("location_id"), (int, float)):
                row["location_id"] = None
    # Coverage rules carry no effective dates in the source, so their `validity` daterange is derived
    # here. Business-assumption rows apply whenever the store is open: unbounded (always-in-effect),
    # matching migration 0002's backfill and never NULL (F34 AC3). The ONE approved exception is the
    # maven-demo COV-FPC LAW reference (F26.ac11): its lower bound is the supported demo window start so
    # it reconciles against its verified NYC-FPC-COVERAGE rule without a spurious pre-window date gap.
    # The 2025-12-10 approval is scoped to the maven-demo tenant and the exact COV-FPC row, so the finite
    # bound is applied ONLY when loading that tenant and that rule_id — any other coverage row (including
    # another LAW reference, or COV-FPC loaded for a different tenant) stays unbounded. This bounds the
    # DEMO coverage window; it is not a claim about the statute's enactment date (the LAW marker/link in
    # the row text is left intact so the gate still resolves COV-FPC -> NYC-FPC-COVERAGE). See
    # `coverage_validity` for the exact tenant+row scope.
    for row in t["coverage_rules"]:
        row["validity"] = coverage_validity(row.get("rule_id"), tenant_slug)
    fixed = []
    for row in t["fixed_tasks"]:
        raw_locations = str(row.get("location_id"))
        locations = raw_locations.split(",") if raw_locations not in {"ALL", "None"} else [None]
        for location in locations:
            item = dict(row)
            item["location_id"] = int(location) if location is not None else None
            item["task_id"] = f"{location or 'ALL'}:{row['task_id']}"
            fixed.append(item)
    t["fixed_tasks"] = fixed
    # The source reuses labels such as ESPRESSO-1 at multiple locations, while migration 0001
    # keys stations by (tenant_id, station_id). Namespace the imported ID to retain every row.
    for row in t["stations"]:
        row["station_id"] = f"{row['location_id']}:{row['station_id']}"
    t["throughput_standards"] = with_tenant([rename(r, {"product_category":"product_category", "prep_role":"prep_role",
        "items_sold_jan–jun_2023":"items_sold_jan_jun_2023", "seconds_per_unit":"seconds_per_unit",
        "units_per_labor_hour":"units_per_labor_hour", "basis":"basis", "notes":"notes"}) for r in rows(standards, "Throughput_Standards")])
    staff_rows = rows(staff, "Staff")
    t["employees"] = with_tenant([{**r, "employee_id": employee_id(r["employee_id"])} for r in staff_rows])
    school = rows(rules, "School_Calendar")
    t["school_calendars"] = with_tenant([rename(r, {"calendar_id":"calendar_id", "calendar_source":"calendar_source",
        "source_url":"source_url", "effective_from":"effective_from", "effective_to":"effective_to",
        "is_assumption":"is_assumption", "notes":"notes"}) for _, r in sorted({r["calendar_id"]: r for r in school}.items())])
    t["school_calendar_days"] = with_tenant([rename(r, {"calendar_id":"calendar_id", "date":"date", "in_session":"in_session", "day_before_school_day":"day_before_school_day"}) for r in school])
    for sheet, table in (("Holiday_Calendar", "holidays"), ("Labor_Rules", "labor_rules"), ("Consent_Waivers", "consent_waivers")):
        source = rows(rules, sheet)
        for r in source:
            if "employee_id" in r:
                r["employee_id"] = employee_id(r["employee_id"])
            if table == "labor_rules" and isinstance(r.get("value_time"), str) and not re.fullmatch(r"\d{1,2}:\d{2}(:\d{2})?", r["value_time"]):
                r["value_text"] = r.get("value_text") or r["value_time"]
                r["value_time"] = None
            if table == "labor_rules" and isinstance(r.get("waiver_doc_required"), str):
                detail = r["waiver_doc_required"]
                r["waiver_doc_required"] = detail.strip().lower() not in {"", "no", "false", "n/a"}
                r["notes"] = f"{r.get('notes') or ''} waiver_doc_detail={detail}".strip()
            if table == "labor_rules" and r.get("premium_amount_usd") is not None:
                amount = r["premium_amount_usd"]
                if type(amount) not in (int, float, Decimal):
                    raise ETLValidationError(f"{r['rule_id']} premium_amount_usd must be a numeric cell")
                r["premium_amount_usd"] = Decimal(str(amount))
        t[table] = with_tenant(source)
    # The demo-approved FPC verification must not leak into a non-demo tenant's labor_rules (the coverage
    # window and global template are already guarded elsewhere); strip it for the exact default row only.
    neutralize_non_demo_fpc(t["labor_rules"], tenant_slug)
    log = rows(rules, "Rule_Eval_Log")
    t["rule_eval_log"] = with_tenant([{**r, "eval_id": legacy_uuid(r["eval_id"]), "schedule_id": legacy_uuid(r["schedule_id"]),
        "shift_id": legacy_uuid(r["shift_id"]), "employee_id": employee_id(r["employee_id"])} for r in log])
    t["schedules"], t["shifts"] = derive_legacy_schedule_rows(t["rule_eval_log"])
    t["transactions"] = with_tenant(rows(sales, "Transactions"))
    t["weather_codes"] = rows(weather, "Weather_Codes")
    t["weather_hourly"] = with_tenant([{k: v for k, v in r.items() if k not in {"day_of_week", "store_location"}} for r in rows(weather, "Hourly_Sales_Weather")])
    t["weather_daily"] = with_tenant([{k: v for k, v in r.items() if k not in {"day_of_week", "store_location"}} for r in rows(weather, "Daily_Sales_Weather")])
    if include_pii:
        pii = data_dir / "private" / "coffee_shop_staff_pii.xlsx"
        if not pii.exists():
            raise ETLValidationError("--include-pii requested but private PII workbook is missing")
        t["employee_pii"] = with_tenant([rename(r, {"employee_id":"employee_id", "ssn":"ssn", "line1-address":"line1",
            "line2-address":"line2", "city-address":"city", "state-address":"state", "zipcode-address":"zipcode"}) for r in rows(pii, "Staff_PII")])
        for r in t["employee_pii"]:
            r["employee_id"] = employee_id(r["employee_id"])
    snapshot = Snapshot(t)
    validate_snapshot(snapshot)
    return snapshot


def validate_snapshot(snapshot):
    for table in set(snapshot.tables) & set(KEYS):
        keys = KEYS[table]
        seen = set()
        for row in snapshot.tables[table]:
            key = tuple(row.get(k) for k in keys)
            if any(v is None for v in key):
                raise ETLValidationError(f"{table} has missing key {keys}")
            if key in seen:
                raise ETLValidationError(f"{table} has duplicate natural key {key}")
            seen.add(key)
    for rule in snapshot.tables["labor_rules"]:
        if not rule.get("rule_id"):
            raise ETLValidationError("labor_rules has missing rule_id")
    stores = {r["location_id"] for r in snapshot.tables["stores"]}
    for tx in snapshot.tables["transactions"]:
        if tx["store_id"] not in stores:
            raise ETLValidationError(f"transactions has invalid store_id {tx['store_id']}")
    categories = {r["product_category"] for r in snapshot.tables["product_taxonomy"]}
    throughput = {r["product_category"] for r in snapshot.tables["throughput_standards"] if not str(r["product_category"]).startswith("(per transaction")}
    if categories != throughput:
        raise ETLValidationError(f"taxonomy/throughput category mismatch: {categories ^ throughput}")


def columns(rows):
    return list(dict.fromkeys(key for row in rows for key in row))


def derive_legacy_schedule_rows(logs):
    schedules = {row["schedule_id"] for row in logs if row.get("schedule_id")}
    shifts = {(row["shift_id"], row.get("schedule_id")) for row in logs if row.get("shift_id")}
    return ([{"tenant_id": TENANT, "schedule_id": value, "status": "legacy-import", "solver_version": "excel-etl"}
             for value in schedules],
            [{"tenant_id": TENANT, "shift_id": shift_id, "schedule_id": schedule_id}
             for shift_id, schedule_id in shifts])


def tables_to_prune(tables):
    """Global reference data is shared; a tenant snapshot must never delete it."""
    return [table for table in tables if table != "weather_codes"]


def ident(name):
    return '"' + name.replace('"', '""') + '"'


def copy_stage(cur, table, data):
    cols = columns(data)
    stage = f"etl_{table}"
    cur.execute(f"CREATE TEMP TABLE {ident(stage)} (LIKE {ident(table)} INCLUDING DEFAULTS) ON COMMIT DROP")
    if data:
        with cur.copy(f"COPY {ident(stage)} ({', '.join(ident(c) for c in cols)}) FROM STDIN") as copy:
            for row in data:
                copy.write_row([row.get(c) for c in cols])
    return stage, cols


def upsert(cur, table, stage, cols):
    key = KEYS[table]
    updates = [c for c in cols if c not in key]
    conflict = ", ".join(ident(c) for c in key)
    action = "DO NOTHING" if not updates else "DO UPDATE SET " + ", ".join(f"{ident(c)}=EXCLUDED.{ident(c)}" for c in updates)
    cur.execute(f"INSERT INTO {ident(table)} ({', '.join(ident(c) for c in cols)}) SELECT {', '.join(ident(c) for c in cols)} FROM {ident(stage)} ON CONFLICT ({conflict}) {action}")


def target_count(cur, table, tenant_id):
    if table == "weather_codes":
        return cur.execute("SELECT count(*) FROM weather_codes").fetchone()[0]
    return cur.execute(f"SELECT count(*) FROM {table} WHERE tenant_id=%s", (tenant_id,)).fetchone()[0]


def load_snapshot(database_url, tenant_slug, data_dir=DEFAULT_DATA, include_pii=False, dry_run=False):
    snapshot = read_snapshot(data_dir, include_pii, tenant_slug=tenant_slug)
    source_counts = {table: len(rows) for table, rows in snapshot.tables.items()}
    with psycopg.connect(database_url) as conn, conn.cursor() as cur:
        tenant = cur.execute("SELECT id FROM tenants WHERE slug=%s", (tenant_slug,)).fetchone()
        if not tenant:
            raise ETLValidationError(f"unknown tenant slug {tenant_slug!r}")
        tenant_id = tenant[0]
        for table, data in snapshot.tables.items():
            if table != "weather_codes":
                for row in data:
                    row["tenant_id"] = tenant_id
        stages = {}
        load_order = [table for table in LOAD_ORDER if table in snapshot.tables]
        for table in load_order:
            data = snapshot.tables[table]
            stages[table] = copy_stage(cur, table, data)
            upsert(cur, table, *stages[table])
        for table in reversed(tables_to_prune(load_order)):
            stage, _ = stages[table]
            keys = KEYS[table]
            joins = " AND ".join(f"s.{ident(k)}=t.{ident(k)}" for k in keys)
            scope = "TRUE" if table == "weather_codes" else "t.tenant_id=%s"
            cur.execute(f"DELETE FROM {ident(table)} t WHERE {scope} AND NOT EXISTS (SELECT 1 FROM {ident(stage)} s WHERE {joins})", (() if table == "weather_codes" else (tenant_id,)))

        # Match migration 0036 for a fresh seed. A dated credential takes precedence over the legacy flag.
        # This derived target has no source sheet and is kept outside snapshot pruning and count reconciliation.
        cur.execute("""
            INSERT INTO employee_credentials (tenant_id, employee_id, credential_type, valid_from, valid_to)
            SELECT e.tenant_id, e.employee_id, 'food_protection', DATE '0001-01-01', NULL
            FROM employees e
            WHERE e.tenant_id = %s AND e.food_protection_cert IS TRUE
              AND NOT EXISTS (
                  SELECT 1 FROM employee_credentials c
                  WHERE (c.tenant_id, c.employee_id) = (e.tenant_id, e.employee_id)
                    AND c.credential_type = 'food_protection'
              )
            ON CONFLICT ON CONSTRAINT employee_credentials_no_overlap DO NOTHING
        """, (tenant_id,))
        counts = {table: target_count(cur, table, tenant_id) for table in snapshot.tables}
        anomalies = [f"{t}: source={source_counts[t]} target={counts[t]}" for t in counts if source_counts[t] != counts[t]]
        if anomalies:
            raise ETLValidationError("; ".join(anomalies))
        if dry_run:
            conn.rollback()
        return LoadReport(source_counts, counts, anomalies)


# Tables the incremental (--weather-only) path loads. weather_codes is global reference
# data; weather_hourly/weather_daily are tenant-scoped and accumulate across weekly runs.
WEATHER_TABLES = ("weather_codes", "weather_hourly", "weather_daily")


def read_weather_snapshot(data_dir=DEFAULT_DATA):
    """Read ONLY weather_forecast.xlsx into the three weather tables (BUG-099).

    The incremental n8n job's --data-dir is a temp dir holding only the freshly built
    weather workbook, so this deliberately does not require or read the other four
    workbooks and runs no cross-table validation — only weather natural-key uniqueness.
    """
    data_dir = Path(data_dir)
    weather = data_dir / "weather_forecast.xlsx"
    if not weather.exists():
        raise ETLValidationError(f"missing required workbook: {weather}")
    t = {}
    t["weather_codes"] = rows(weather, "Weather_Codes")
    t["weather_hourly"] = with_tenant([{k: v for k, v in r.items() if k not in {"day_of_week", "store_location"}} for r in rows(weather, "Hourly_Sales_Weather")])
    t["weather_daily"] = with_tenant([{k: v for k, v in r.items() if k not in {"day_of_week", "store_location"}} for r in rows(weather, "Daily_Sales_Weather")])
    snapshot = Snapshot(t)
    # Reuse the natural-key uniqueness guard, but only for the weather tables present.
    for table in set(snapshot.tables) & set(KEYS):
        keys = KEYS[table]
        seen = set()
        for row in snapshot.tables[table]:
            key = tuple(row.get(k) for k in keys)
            if any(v is None for v in key):
                raise ETLValidationError(f"{table} has missing key {keys}")
            if key in seen:
                raise ETLValidationError(f"{table} has duplicate natural key {key}")
            seen.add(key)
    return snapshot


def present_count(cur, table, stage):
    """Rows of `stage` (this run's window) that now exist in the target table.

    The natural-key join already carries `tenant_id` for the tenant-scoped weather
    tables (and `weather_codes` is global), so no extra tenant filter is needed — and
    the outer query only has `s` in scope. Unlike the whole-snapshot path this never
    compares against the target total, so accumulated prior weeks are neither flagged
    as an anomaly nor pruned (BUG-099).
    """
    keys = KEYS[table]
    joins = " AND ".join(f"s.{ident(k)}=t.{ident(k)}" for k in keys)
    sql = f"SELECT count(*) FROM {ident(stage)} s WHERE EXISTS (SELECT 1 FROM {ident(table)} t WHERE {joins})"
    return cur.execute(sql).fetchone()[0]


def load_weather_increment(database_url, tenant_slug, data_dir=DEFAULT_DATA, dry_run=False):
    """Incrementally upsert the window's weather rows WITHOUT pruning prior weeks (BUG-099).

    Upserts weather_codes/weather_hourly/weather_daily, skips the whole-snapshot prune,
    and verifies by "every window row is present in the target" rather than total-count
    equality. Fails closed if any staged row did not land.
    """
    snapshot = read_weather_snapshot(data_dir)
    source_counts = {table: len(data) for table, data in snapshot.tables.items()}
    with psycopg.connect(database_url) as conn, conn.cursor() as cur:
        tenant = cur.execute("SELECT id FROM tenants WHERE slug=%s", (tenant_slug,)).fetchone()
        if not tenant:
            raise ETLValidationError(f"unknown tenant slug {tenant_slug!r}")
        tenant_id = tenant[0]
        for table, data in snapshot.tables.items():
            if table != "weather_codes":
                for row in data:
                    row["tenant_id"] = tenant_id
        stages = {}
        for table in (t for t in WEATHER_TABLES if t in snapshot.tables):
            stages[table] = copy_stage(cur, table, snapshot.tables[table])
            upsert(cur, table, *stages[table])
        # Verify every window row landed; never prune, never assert target==source totals.
        present = {table: present_count(cur, table, stages[table][0]) for table in stages}
        anomalies = [f"{t}: source={source_counts[t]} present={present[t]}" for t in present if present[t] != source_counts[t]]
        if anomalies:
            raise ETLValidationError("; ".join(anomalies))
        if dry_run:
            conn.rollback()
        return LoadReport(source_counts, present, anomalies)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--tenant-slug", default="maven-demo")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--include-pii", action="store_true")
    parser.add_argument("--weather-only", action="store_true",
        help="Incremental mode: upsert only the weather tables and preserve prior weeks (BUG-099).")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--report-json", type=Path)
    args = parser.parse_args()
    if args.weather_only and args.include_pii:
        parser.error("--weather-only loads no PII; do not combine it with --include-pii")
    if args.weather_only:
        report = load_weather_increment(args.database_url, args.tenant_slug, args.data_dir, args.dry_run)
    else:
        report = load_snapshot(args.database_url, args.tenant_slug, args.data_dir, args.include_pii, args.dry_run)
    output = {"source_counts": report.source_counts, "target_counts": report.target_counts, "anomalies": report.anomalies}
    print(json.dumps(output, default=str, sort_keys=True))
    if args.report_json:
        args.report_json.write_text(json.dumps(output, default=str, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
