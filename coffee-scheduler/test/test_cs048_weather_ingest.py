"""CS-048 weather ingestion tests. Open-Meteo and telemetry are stubbed."""

import importlib
import json
import logging
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, time
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

import requests
from openpyxl import Workbook, load_workbook

ROOT = Path(__file__).resolve().parents[2]
with (
    patch.object(sys, "path", [str(ROOT), *sys.path]),
    patch.object(requests, "get", side_effect=AssertionError("import must not fetch weather")),
):
    weather = importlib.import_module("data.build_weather_forecast")

FALLBACK_DAY = date(2023, 11, 5)


class WeatherIngestTests(unittest.TestCase):
    def setUp(self):
        self.data_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(weather.logger, "handlers", [logging.NullHandler()]))
        self.enterContext(patch.object(weather.logger, "propagate", False))
        self.out = self.data_dir / "weather_forecast.xlsx"
        self.sdk = self.enterContext(patch.object(weather, "_load_telemetry", return_value=None))
        self.api = self.enterContext(patch.object(weather.requests, "get", side_effect=self.archive))
        self.hours = list(range(6, 23))
        self.gap = None
        self.null_hour = None
        self.empty_store = None
        book = Workbook()
        sheet = book.active
        sheet.append(
            ["transaction_id", "transaction_date", "transaction_time", "transaction_qty", "store_id", "unit_price"]
        )
        sheet.append([1, datetime.combine(FALLBACK_DAY, time()), time(14, 30), 2, 5, 3.25])
        book.save(self.data_dir / "coffee_shop_sales.xlsx")

    def archive(self, url, *, params, timeout):
        self.assertEqual(url, "https://archive-api.open-meteo.com/v1/archive")
        self.assertEqual(params["timezone"], "America/New_York")
        self.assertEqual(params["start_date"], str(FALLBACK_DAY))
        self.assertEqual(params["end_date"], str(FALLBACK_DAY))
        store = next(
            sid
            for sid, (_, lat, lon) in weather.STORES.items()
            if (lat, lon) == (params["latitude"], params["longitude"])
        )
        hours = [] if store == self.empty_store else [h for h in self.hours if (store, h) != self.gap]
        data = {"time": [f"{FALLBACK_DAY}T{h:02}:00" for h in hours]}
        for field in weather.HOURLY.split(","):
            data[field] = [None if (store, h) == self.null_hour else 0 for h in hours]
        data["temperature_2m"] = [None if (store, h) == self.null_hour else 50 for h in hours]
        response = MagicMock()
        response.json.return_value = {"hourly": data}
        return response

    def build(self, out=None):
        return weather.build(self.data_dir, out or self.out, FALLBACK_DAY, FALLBACK_DAY)

    def cells(self, path, sheet):
        book = load_workbook(path, read_only=True)
        try:
            return list(book[sheet].values)
        finally:
            book.close()

    def test_build_is_idempotent(self):
        second = self.data_dir / "second.xlsx"
        self.assertEqual(self.build(), self.build(second))
        for sheet in ("Hourly_Sales_Weather", "Daily_Sales_Weather"):
            with self.subTest(sheet=sheet):
                self.assertEqual(self.cells(self.out, sheet), self.cells(second, sheet))
        keys = [(row[0], row[2], row[4]) for row in self.cells(self.out, "Hourly_Sales_Weather")[1:]]
        self.assertEqual(keys, sorted(set(keys)))

    def test_missing_hours_raises(self):
        self.gap = (5, 14)
        with self.assertRaisesRegex(weather.WeatherIngestError, "5.*2023-11-05.*14"):
            self.build()
        self.assertFalse(self.out.exists())

    def test_all_null_hour_counts_as_missing(self):
        self.null_hour = (5, 14)
        with self.assertRaisesRegex(weather.WeatherIngestError, "5.*2023-11-05.*14"):
            self.build()

    def test_only_operating_hours_required(self):
        result = self.build()
        self.assertEqual(result.hourly_rows, 51)
        self.assertEqual(result.daily_rows, 3)
        self.assertEqual(result.missing_hours, 0)

    def test_attribution_preserved(self):
        self.build()
        readme = dict(self.cells(self.out, "README")[1:])
        self.assertEqual(
            readme["License"], "Open-Meteo data CC BY 4.0 — attribution required; free API is non-commercial"
        )
        self.assertEqual(
            readme["Source"], "Open-Meteo Historical Weather API (ERA5 reanalysis), pulled per store coordinate"
        )
        self.assertIn("Open-Meteo", (ROOT / "coffee-scheduler" / "ATTRIBUTION.md").read_text())

    # spec: F36.ac11 — use the shared tracer and meter bootstrap.
    def test_telemetry_emitted(self):
        sdk = self.sdk.return_value = MagicMock()
        tracer, meter = MagicMock(), MagicMock()
        sdk.init_telemetry.return_value = tracer, meter
        span = tracer.start_span.return_value
        with self.assertLogs(weather.logger, "INFO") as success:
            self.build()
        self.assertIn("hourly_rows=51", success.output[0])
        sdk.init_telemetry.assert_called_once_with("weather-ingest")
        tracer.start_span.assert_called_once_with("weather.ingest")
        span.set_attributes.assert_called_once_with(
            {
                "stores": 3,
                "start": str(FALLBACK_DAY),
                "end": str(FALLBACK_DAY),
                "hourly_rows": 51,
                "daily_rows": 3,
                "missing_hours": 0,
            }
        )
        meter.create_counter.assert_called_once_with("weather.rows_upserted")
        meter.create_counter.return_value.add.assert_called_once_with(54)
        meter.create_histogram.assert_called_once_with("weather.missing_hours")
        meter.create_histogram.return_value.record.assert_called_once_with(0)
        span.end.assert_called_once()
        sdk.shutdown.assert_called_once()

        sdk.reset_mock()
        tracer.reset_mock()
        meter.reset_mock()
        previous = self.out.read_bytes()
        self.gap = (5, 14)
        with self.assertLogs(weather.logger, "ERROR") as failure, self.assertRaises(weather.WeatherIngestError):
            self.build()
        self.assertIn("missing_hours=1", failure.output[0])
        meter.create_histogram.return_value.record.assert_called_once_with(1)
        meter.create_counter.return_value.add.assert_not_called()
        span.end.assert_called_once()
        sdk.shutdown.assert_called_once()
        self.assertEqual(self.out.read_bytes(), previous)

    def test_telemetry_failure_does_not_mask_build_or_validation(self):
        sdk = self.sdk.return_value = MagicMock()
        sdk.init_telemetry.side_effect = RuntimeError("telemetry unavailable")
        sdk.shutdown.side_effect = RuntimeError("telemetry shutdown failed")
        self.assertEqual(self.build().missing_hours, 0)
        self.gap = (5, 14)
        with self.assertRaises(weather.WeatherIngestError):
            self.build()
        self.assertEqual(sdk.shutdown.call_count, 2)

    def test_cli_args(self):
        with patch.object(weather, "build") as build:
            self.assertEqual(
                weather.main(
                    [
                        "--data-dir",
                        str(self.data_dir),
                        "--out",
                        str(self.out),
                        "--start",
                        "2023-11-01",
                        "--end",
                        str(FALLBACK_DAY),
                    ]
                ),
                0,
            )
            build.assert_called_once_with(self.data_dir, self.out, date(2023, 11, 1), FALLBACK_DAY)

    def test_default_window_is_a_trailing_week(self):
        with patch.object(weather, "datetime", wraps=datetime) as clock, patch.object(weather, "build") as build:
            clock.now.return_value = datetime(2023, 11, 13, 6)
            self.assertEqual(weather.main(["--data-dir", str(self.data_dir)]), 0)
            build.assert_called_once_with(
                self.data_dir,
                self.out,
                date(2023, 11, 1),
                date(2023, 11, 7),
            )

    def test_http_error_preserves_existing_workbook(self):
        self.out.write_bytes(b"existing workbook")
        for status in (429, 503):
            with self.subTest(status=status):
                response = MagicMock()
                response.raise_for_status.side_effect = requests.HTTPError(str(status))
                self.api.side_effect = None
                self.api.return_value = response
                with self.assertLogs(weather.logger, "ERROR"), self.assertRaises(requests.HTTPError):
                    self.build()
                self.assertEqual(self.out.read_bytes(), b"existing workbook")

    def test_failed_publish_cleans_temp_file_and_preserves_existing_workbook(self):
        self.out.write_bytes(b"existing workbook")
        with patch.object(weather.os, "replace", side_effect=OSError("rename failed")), self.assertRaises(OSError):
            self.build()
        self.assertEqual(self.out.read_bytes(), b"existing workbook")
        self.assertEqual(set(self.data_dir.glob("*.xlsx")), {self.out, self.data_dir / "coffee_shop_sales.xlsx"})

    def test_dst_fallback_preserves_join_keys(self):
        self.hours = [0, 1, 1, *range(2, 24)]
        self.assertEqual(self.build().hourly_rows, 51)
        cells = self.cells(self.out, "Hourly_Sales_Weather")
        rows = [dict(zip(cells[0], row, strict=True)) for row in cells[1:]]
        for store in weather.STORES:
            self.assertEqual([r["hour"] for r in rows if r["location_id"] == store], list(range(6, 23)))
        sale = next(r for r in rows if r["location_id"] == 5 and r["hour"] == 14)
        self.assertEqual(sale["date"], datetime.combine(FALLBACK_DAY, time()))
        self.assertEqual((sale["line_items"], sale["items"], sale["revenue"]), (1, 2, 6.5))

    def test_zero_sales_store_still_requires_weather(self):
        self.build()
        cells = self.cells(self.out, "Hourly_Sales_Weather")
        rows = [dict(zip(cells[0], row, strict=True)) for row in cells[1:] if row[0] == 3]
        self.assertEqual(len(rows), 17)
        self.assertTrue(all(r["line_items"] == 0 and not r["in_trading_hours"] for r in rows))
        self.empty_store = 3
        with self.assertRaisesRegex(weather.WeatherIngestError, "3.*2023-11-05.*06.*22"):
            self.build()

    # spec: F44.ac2 — repeated loads of the same weather workbook keep natural-key counts stable.
    @unittest.skipUnless(
        os.environ.get("CS048_DATABASE_INTEGRATION") == "1" and os.environ.get("DATABASE_URL"),
        "set CS048_DATABASE_INTEGRATION=1 and DATABASE_URL for a disposable PostgreSQL database",
    )
    def test_etl_weather_rerun_no_duplicate(self):
        import psycopg

        with patch.object(sys, "path", [str(ROOT), *sys.path]):
            etl = importlib.import_module("scripts.etl_excel_to_postgres")

        self.build()
        url = os.environ["DATABASE_URL"]
        subprocess.run(
            ["alembic", "upgrade", "head"],
            cwd=ROOT / "coffee-scheduler" / "db",
            env={**os.environ, "DATABASE_URL": url.replace("postgresql://", "postgresql+psycopg://", 1)},
            check=True,
            capture_output=True,
            text=True,
        )
        tenant_id = uuid4()
        with psycopg.connect(url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO tenants (id, slug, name, status) VALUES (%s, %s, %s, 'active')",
                    (tenant_id, f"cs048-{tenant_id}", "Synthetic weather ETL test"),
                )
                cur.executemany(
                    "INSERT INTO stores (tenant_id, location_id) VALUES (%s, %s)",
                    [(tenant_id, store) for store in weather.STORES],
                )
                sheets = (
                    ("weather_codes", "Weather_Codes"),
                    ("weather_hourly", "Hourly_Sales_Weather"),
                    ("weather_daily", "Daily_Sales_Weather"),
                )
                # Exercise the existing COPY/upsert boundary using only the weather workbook.
                for _ in range(2):
                    for table, sheet in sheets:
                        rows = etl.rows(self.out, sheet)
                        if table != "weather_codes":
                            for row in rows:
                                row["tenant_id"] = tenant_id
                                del row["day_of_week"], row["store_location"]
                        etl.upsert(cur, table, *etl.copy_stage(cur, table, rows))
                        # Reset staging as the CLI does when its transaction commits.
                        cur.execute("DROP TABLE " + etl.ident(f"etl_{table}"))
                    self.assertEqual(etl.target_count(cur, "weather_hourly", tenant_id), 51)
                    self.assertEqual(etl.target_count(cur, "weather_daily", tenant_id), 3)
                    value = cur.execute(
                        "SELECT temperature_2m, revenue FROM weather_hourly "
                        "WHERE tenant_id=%s AND location_id=%s AND date=%s AND hour=%s",
                        (tenant_id, 5, FALLBACK_DAY, 14),
                    ).fetchone()
                    self.assertEqual(value, (50, 6.5))
            conn.rollback()

    def test_workflow_propagates_exit_status(self):
        workflow = json.loads((ROOT / "n8n" / "weather_ingest.json").read_text())
        command = next(node["parameters"]["command"] for node in workflow["nodes"] if "command" in node["parameters"])
        fake_python = self.data_dir / "python3"
        fake_python.write_text(
            '#!/bin/sh\nprintf "%s\\n" "$1"\n'
            'case "$1" in\n'
            '  data/build_weather_forecast.py) exit "$BUILD_EXIT" ;;\n'
            '  scripts/etl_excel_to_postgres.py) exit "$LOAD_EXIT" ;;\n'
            "esac\nexit 99\n"
        )
        fake_python.chmod(0o700)
        for builder_exit, etl_exit in [(7, 0), (0, 9), (0, 0)]:
            with self.subTest(builder_exit=builder_exit, etl_exit=etl_exit):
                run = subprocess.run(
                    ["sh", "-c", command],
                    env={
                        **os.environ,
                        "PATH": str(self.data_dir) + os.pathsep + os.environ["PATH"],
                        "COFFEE_SCHEDULER_REPO_DIR": str(ROOT),
                        "DATABASE_URL": "synthetic-dsn",
                        "BUILD_EXIT": str(builder_exit),
                        "LOAD_EXIT": str(etl_exit),
                    },
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(run.returncode, builder_exit or etl_exit, run.stderr)
                scripts = ["data/build_weather_forecast.py"]
                if not builder_exit:
                    scripts.append("scripts/etl_excel_to_postgres.py")
                self.assertEqual(run.stdout.splitlines(), scripts)


if __name__ == "__main__":
    unittest.main()
