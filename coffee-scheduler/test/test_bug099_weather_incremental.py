"""BUG-099 — incremental --weather-only ETL preserves prior weeks and prunes nothing.

Offline tests pin the read/CLI contract; DB-gated tests (DATABASE_URL set, schema
migrated, maven-demo tenant present) prove the headline guarantee: a weekly partial
weather load never deletes prior weeks or any other tenant table.

Run: python3 -m unittest coffee-scheduler/test/test_bug099_weather_incremental.py
"""
import datetime as dt
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

import pandas as pd

try:
    import psycopg
except Exception:  # pragma: no cover - psycopg always present in CI
    psycopg = None

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"
SCRIPT = ROOT / "scripts" / "etl_excel_to_postgres.py"
REAL_WEATHER = DATA / "weather_forecast.xlsx"


def load_etl():
    spec = importlib.util.spec_from_file_location("etl_excel_to_postgres", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_weather_workbook(path, hourly, daily, codes=None):
    """Write a weather_forecast.xlsx with the three sheets the ETL reads."""
    if codes is None:
        codes = pd.DataFrame({"weather_code": [0], "description": ["Clear sky"], "bucket": ["Dry"]})
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        codes.to_excel(writer, sheet_name="Weather_Codes", index=False)
        hourly.to_excel(writer, sheet_name="Hourly_Sales_Weather", index=False)
        daily.to_excel(writer, sheet_name="Daily_Sales_Weather", index=False)


def _minimal_frames(location_id=5, day=dt.date(2026, 1, 5), hours=(6, 7)):
    hourly = pd.DataFrame([
        {"location_id": location_id, "store_location": "Lower Manhattan", "date": day,
         "day_of_week": "Monday", "hour": h, "line_items": 1, "items": 1, "revenue": 1.0,
         "temperature_2m": 40.0, "weather_code": 0, "weather_desc": "Clear sky",
         "weather_bucket": "Dry", "in_trading_hours": True}
        for h in hours
    ])
    daily = pd.DataFrame([
        {"location_id": location_id, "store_location": "Lower Manhattan", "date": day,
         "day_of_week": "Monday", "line_items": len(hours), "items": len(hours),
         "revenue": float(len(hours)), "temp_max_f": 42.0, "dominant_weather": "Dry"}
    ])
    return hourly, daily


class ReadWeatherSnapshotOffline(unittest.TestCase):
    # spec: F44.ac2 — incremental weather load is idempotent and reconciles without a full snapshot.
    def test_reads_only_the_three_weather_tables_and_drops_label_columns(self):
        etl = load_etl()
        hourly, daily = _minimal_frames()
        with tempfile.TemporaryDirectory() as tmp:
            write_weather_workbook(Path(tmp) / "weather_forecast.xlsx", hourly, daily)
            snap = etl.read_weather_snapshot(tmp)
        self.assertEqual(set(snap.tables), {"weather_codes", "weather_hourly", "weather_daily"})
        row = snap.tables["weather_hourly"][0]
        self.assertNotIn("day_of_week", row)
        self.assertNotIn("store_location", row)
        self.assertEqual(row["tenant_id"], etl.TENANT)  # with_tenant applied

    def test_missing_workbook_raises(self):
        etl = load_etl()
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(etl.ETLValidationError):
                etl.read_weather_snapshot(tmp)

    def test_duplicate_hour_key_raises(self):
        etl = load_etl()
        hourly, daily = _minimal_frames(hours=(6, 6))  # same (location,date,hour) twice
        with tempfile.TemporaryDirectory() as tmp:
            write_weather_workbook(Path(tmp) / "weather_forecast.xlsx", hourly, daily)
            with self.assertRaises(etl.ETLValidationError):
                etl.read_weather_snapshot(tmp)

    def test_weather_only_rejects_include_pii(self):
        etl = load_etl()
        import contextlib
        import io
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            # argparse .error() raises SystemExit after the mutual-exclusion check.
            self._run_main(etl, ["--database-url", "x", "--weather-only", "--include-pii"])

    @staticmethod
    def _run_main(etl, argv):
        import sys
        old = sys.argv
        sys.argv = ["etl", *argv]
        try:
            etl.main()
        finally:
            sys.argv = old


@unittest.skipUnless(os.environ.get("DATABASE_URL"), "DATABASE_URL required for PostgreSQL integration")
class WeatherIncrementDb(unittest.TestCase):
    """Reproduce against CI's migrated Postgres + maven-demo tenant."""

    # spec: F44.ac2 — a partial weather re-load upserts the window and preserves prior rows.

    @classmethod
    def setUpClass(cls):
        cls.etl = load_etl()
        cls.dsn = os.environ["DATABASE_URL"]
        # Seed the full snapshot so stores/weather exist, then measure the baseline.
        cls.etl.load_snapshot(cls.dsn, "maven-demo", DATA)

    def _counts(self, conn):
        tid = "(SELECT id FROM tenants WHERE slug='maven-demo')"
        return {
            "weather_hourly": conn.execute(f"SELECT count(*) FROM weather_hourly WHERE tenant_id={tid}").fetchone()[0],
            "weather_daily": conn.execute(f"SELECT count(*) FROM weather_daily WHERE tenant_id={tid}").fetchone()[0],
            "transactions": conn.execute(f"SELECT count(*) FROM transactions WHERE tenant_id={tid}").fetchone()[0],
        }

    def _subset_workbook(self, tmp, shift_days=0):
        """A weather workbook = a strict subset of DB rows (one location/date), optionally date-shifted."""
        hourly = pd.read_excel(REAL_WEATHER, sheet_name="Hourly_Sales_Weather")
        daily = pd.read_excel(REAL_WEATHER, sheet_name="Daily_Sales_Weather")
        codes = pd.read_excel(REAL_WEATHER, sheet_name="Weather_Codes")
        loc = sorted(hourly["location_id"].unique())[0]
        day = sorted(hourly.loc[hourly["location_id"] == loc, "date"].unique())[0]
        hourly = hourly[(hourly["location_id"] == loc) & (hourly["date"] == day)].copy()
        daily = daily[(daily["location_id"] == loc) & (daily["date"] == day)].copy()
        if shift_days:
            for frame in (hourly, daily):
                frame["date"] = pd.to_datetime(frame["date"]) + pd.Timedelta(days=shift_days)
        path = Path(tmp) / "weather_forecast.xlsx"
        write_weather_workbook(path, hourly, daily, codes)
        return tmp, len(hourly), len(daily)

    def test_increment_preserves_prior_weeks_and_other_tables(self):
        with psycopg.connect(self.dsn) as conn:
            before = self._counts(conn)
        with tempfile.TemporaryDirectory() as tmp:
            data_dir, _, _ = self._subset_workbook(tmp)  # subset already in DB
            report = self.etl.load_weather_increment(self.dsn, "maven-demo", data_dir)
        with psycopg.connect(self.dsn) as conn:
            after = self._counts(conn)
        self.assertEqual(report.anomalies, [])
        # No prune: a partial weather load deleted nothing — prior weeks and other tables intact.
        self.assertEqual(after["weather_hourly"], before["weather_hourly"])
        self.assertEqual(after["weather_daily"], before["weather_daily"])
        self.assertEqual(after["transactions"], before["transactions"])

    def test_increment_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir, _, _ = self._subset_workbook(tmp)
            self.etl.load_weather_increment(self.dsn, "maven-demo", data_dir)
            with psycopg.connect(self.dsn) as conn:
                mid = self._counts(conn)
            self.etl.load_weather_increment(self.dsn, "maven-demo", data_dir)
            with psycopg.connect(self.dsn) as conn:
                end = self._counts(conn)
        self.assertEqual(mid, end)

    def test_increment_adds_a_new_window_without_losing_the_old(self):
        far_future = dt.date(2026, 1, 5) + dt.timedelta(days=3650)
        self.addCleanup(self._delete_from_date, far_future)
        with psycopg.connect(self.dsn) as conn:
            before = self._counts(conn)
        with tempfile.TemporaryDirectory() as tmp:
            data_dir, n_hourly, n_daily = self._subset_workbook(tmp, shift_days=3650)  # far-future, unused dates
            self.etl.load_weather_increment(self.dsn, "maven-demo", data_dir)
        with psycopg.connect(self.dsn) as conn:
            after = self._counts(conn)
        self.assertEqual(after["weather_hourly"], before["weather_hourly"] + n_hourly)
        self.assertEqual(after["weather_daily"], before["weather_daily"] + n_daily)
        self.assertEqual(after["transactions"], before["transactions"])

    def _delete_from_date(self, cutoff):
        """Remove this test's far-future rows so they never leak into other tests' counts."""
        tid = "(SELECT id FROM tenants WHERE slug='maven-demo')"
        with psycopg.connect(self.dsn) as conn:
            conn.execute(f"DELETE FROM weather_hourly WHERE tenant_id={tid} AND date >= %s", (cutoff,))
            conn.execute(f"DELETE FROM weather_daily WHERE tenant_id={tid} AND date >= %s", (cutoff,))
            conn.commit()


if __name__ == "__main__":
    unittest.main()
