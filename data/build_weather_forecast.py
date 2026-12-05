"""Build weather_forecast.xlsx from Open-Meteo historical weather and local sales."""

import argparse
import logging
import os
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

import pandas as pd
import requests
from openpyxl import load_workbook
from openpyxl.styles import Font, PatternFill

HERE = Path(__file__).resolve().parent
TIMEZONE = "America/New_York"
OPERATING_HOURS = frozenset(range(6, 23))
logger = logging.getLogger("weather-ingest")

STORES = {
    5: ("Lower Manhattan", 40.7075, -74.0113),
    8: ("Hell's Kitchen", 40.7638, -73.9918),
    3: ("Astoria", 40.7644, -73.9235),
}
HOURLY = "temperature_2m,apparent_temperature,relative_humidity_2m,precipitation,rain,snowfall,snow_depth,cloud_cover,wind_speed_10m,wind_gusts_10m,weather_code"
WMO = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    56: "Light freezing drizzle",
    57: "Dense freezing drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    66: "Light freezing rain",
    67: "Heavy freezing rain",
    71: "Slight snow",
    73: "Moderate snow",
    75: "Heavy snow",
    77: "Snow grains",
    80: "Slight rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    85: "Slight snow showers",
    86: "Heavy snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm, slight hail",
    99: "Thunderstorm, heavy hail",
}


@dataclass(frozen=True)
class BuildResult:
    hourly_rows: int
    daily_rows: int
    missing_hours: int
    stores: int


class WeatherIngestError(ValueError):
    def __init__(self, message, *, missing_hours=0):
        super().__init__(message)
        self.missing_hours = missing_hours


def bucket(code):
    if pd.isna(code):
        return None
    if code >= 95:
        return "Storm"
    if code in (71, 73, 75, 77, 85, 86):
        return "Snow"
    if code in (56, 57, 66, 67):
        return "Freezing"
    if code >= 51:
        return "Rain"
    if code in (45, 48):
        return "Fog"
    return "Dry"


def dominant_weather(values):
    modes = values.mode()
    return modes.iloc[0] if not modes.empty else None


def _resolve_window(start, end):
    if end is None:
        today = datetime.now(ZoneInfo(TIMEZONE)).date()
        # Leave five full days for the ERA5 archive to publish.
        end = today - timedelta(days=6)
    elif isinstance(end, str):
        end = date.fromisoformat(end)
    if start is None:
        start = end - timedelta(days=6)
    elif isinstance(start, str):
        start = date.fromisoformat(start)
    return start, end


def check_completeness(df, start=None, end=None) -> list[tuple[int, date, list[int]]]:
    """Return an empty list on success, or raise with every missing store/date/hour."""
    start = df.date.min().date() if start is None else start
    end = df.date.max().date() if end is None else end
    weather_present = df[HOURLY.split(",")].notna().any(axis=1)
    valid = df.loc[weather_present & df.hour.isin(OPERATING_HOURS)]
    observed = valid.groupby(["location_id", "date"])["hour"].agg(set).to_dict()
    missing = []
    for store in sorted(STORES):
        for day in pd.date_range(start, end):
            hours = sorted(OPERATING_HOURS.difference(observed.get((store, day), ())))
            if hours:
                missing.append((store, day.date(), hours))

    if missing:
        details = "; ".join(
            f"store {store} ({STORES[store][0]}) on {day} missing {', '.join(f'{hour:02d}:00' for hour in hours)}"
            for store, day, hours in missing
        )
        raise WeatherIngestError(details, missing_hours=sum(len(hours) for _, _, hours in missing))
    return missing


def _load_telemetry():
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return None
    sys.path.insert(0, str(HERE.parent / "coffee-scheduler"))
    try:
        from otel import telemetry

        return telemetry
    finally:
        sys.path.pop(0)


def _fetch_weather(start, end):
    frames = []
    for sid, (name, lat, lon) in STORES.items():
        response = requests.get(
            "https://archive-api.open-meteo.com/v1/archive",
            params=dict(
                latitude=lat,
                longitude=lon,
                start_date=str(start),
                end_date=str(end),
                hourly=HOURLY,
                timezone=TIMEZONE,
                temperature_unit="fahrenheit",
                wind_speed_unit="mph",
                precipitation_unit="inch",
            ),
            timeout=60,
        )
        response.raise_for_status()
        h = pd.DataFrame(response.json()["hourly"])
        h["time"] = pd.to_datetime(h.time)
        h.insert(0, "store_location", name)
        h.insert(0, "location_id", sid)
        frames.append(h)
    w = pd.concat(frames)
    w["date"] = w.time.dt.normalize()
    w["hour"] = w.time.dt.hour
    w["day_of_week"] = w.time.dt.day_name()
    w = w.loc[w.hour.isin(OPERATING_HOURS) & w.date.between(pd.Timestamp(start), pd.Timestamp(end))].copy()
    check_completeness(w, start, end)
    if w.duplicated(["location_id", "date", "hour"]).any():
        raise WeatherIngestError("Open-Meteo returned duplicate operating-hour keys")
    w["weather_desc"] = w.weather_code.map(WMO)
    w["weather_bucket"] = w.weather_code.apply(bucket)
    return w


def _workbook_frames(s, w):
    g = (
        s.groupby(["store_id", "transaction_date", "hour"])
        .agg(
            line_items=("transaction_id", "count"),
            items=("transaction_qty", "sum"),
            revenue=("unit_price", lambda x: (x * s.loc[x.index, "transaction_qty"]).sum()),
        )
        .reset_index()
    )
    j = w.merge(
        g, left_on=["location_id", "date", "hour"], right_on=["store_id", "transaction_date", "hour"], how="left"
    ).drop(columns=["store_id", "transaction_date"])
    for c in ["line_items", "items", "revenue"]:
        j[c] = j[c].fillna(0)
    j["in_trading_hours"] = j.line_items > 0
    cols = [
        "location_id",
        "store_location",
        "date",
        "day_of_week",
        "hour",
        "line_items",
        "items",
        "revenue",
        "temperature_2m",
        "apparent_temperature",
        "relative_humidity_2m",
        "precipitation",
        "rain",
        "snowfall",
        "snow_depth",
        "cloud_cover",
        "wind_speed_10m",
        "wind_gusts_10m",
        "weather_code",
        "weather_desc",
        "weather_bucket",
        "in_trading_hours",
    ]
    j = j[cols].sort_values(["location_id", "date", "hour"])
    d = (
        j.groupby(["location_id", "store_location", "date", "day_of_week"])
        .agg(
            line_items=("line_items", "sum"),
            items=("items", "sum"),
            revenue=("revenue", "sum"),
            temp_max_f=("temperature_2m", "max"),
            temp_min_f=("temperature_2m", "min"),
            temp_mean_f=("temperature_2m", "mean"),
            precip_in=("precipitation", "sum"),
            snow_in=("snowfall", "sum"),
            max_wind_mph=("wind_speed_10m", "max"),
            rain_hours=("weather_bucket", lambda x: (x == "Rain").sum()),
            dominant_weather=("weather_bucket", dominant_weather),
        )
        .reset_index()
    )
    # Source and license attribution are also recorded in coffee-scheduler/ATTRIBUTION.md.
    readme = pd.DataFrame(
        {
            "field": ["Source", "Units", "Hours", "Join", "weather_bucket", "Purpose", "License"],
            "value": [
                "Open-Meteo Historical Weather API (ERA5 reanalysis), pulled per store coordinate",
                "°F, inches, mph, % (local time America/New_York)",
                "06:00–22:59 local (store operating window incl. 22:30 close)",
                "location_id = store_id; date + hour = transaction_date + hour(transaction_time)",
                "Dry / Fog / Rain / Freezing / Snow / Storm from WMO weather_code",
                "Training data for the Demand Forecast agent and calibration of Demand_Adjustments multipliers",
                "Open-Meteo data CC BY 4.0 — attribution required; free API is non-commercial",
            ],
        }
    )
    wmo = pd.DataFrame([(k, v, bucket(k)) for k, v in WMO.items()], columns=["weather_code", "description", "bucket"])
    return readme, j, d, wmo


def _write_workbook(out_path, readme, hourly, daily, wmo):
    with NamedTemporaryFile(dir=out_path.parent, suffix=".xlsx", delete=False) as tmp:
        temp_path = Path(tmp.name)
    try:
        with pd.ExcelWriter(temp_path, engine="openpyxl") as writer:
            readme.to_excel(writer, sheet_name="README", index=False)
            hourly.to_excel(writer, sheet_name="Hourly_Sales_Weather", index=False)
            daily.to_excel(writer, sheet_name="Daily_Sales_Weather", index=False)
            wmo.to_excel(writer, sheet_name="Weather_Codes", index=False)
        _format_workbook(temp_path)
        os.replace(temp_path, out_path)
    finally:
        temp_path.unlink(missing_ok=True)


def _format_workbook(path):
    wb = load_workbook(path)
    try:
        for ws in wb:
            for row in ws.iter_rows():
                for c in row:
                    c.font = Font(name="Arial", size=10)
            for c in ws[1]:
                c.font = Font(name="Arial", size=10, bold=True, color="FFFFFF")
                c.fill = PatternFill("solid", fgColor="5B3A29")
            ws.freeze_panes = "A2"
            for col in ws.columns:
                ws.column_dimensions[col[0].column_letter].width = max(10, min(60, len(str(col[0].value)) + 2))
            for row in ws.iter_rows(min_row=2):
                for c in row:
                    if hasattr(c.value, "year"):
                        c.number_format = "yyyy-mm-dd"
                    if ws[f"{c.column_letter}1"].value == "revenue":
                        c.number_format = "$#,##0.00"
        wb["README"].column_dimensions["B"].width = 95
        wb.save(path)
    finally:
        wb.close()


def _emit(operation, *args):
    try:
        return operation(*args)
    except Exception:
        logger.warning("weather.ingest telemetry operation failed", exc_info=True)


def _mark_failed(span, exc):
    from opentelemetry.trace import StatusCode

    span.set_status(StatusCode.ERROR)
    span.record_exception(exc)


def build(data_dir, out_path, start=None, end=None) -> BuildResult:
    """Fetch and validate the inclusive window, then atomically publish the workbook."""
    attrs = {"stores": len(STORES), "start": "", "end": "", "hourly_rows": 0, "daily_rows": 0, "missing_hours": 0}
    sdk = span = meter = None
    try:
        sdk = _emit(_load_telemetry)
        if sdk is not None:
            providers = _emit(sdk.init_telemetry, "weather-ingest")
            if providers is not None:
                tracer, meter = providers
                span = _emit(tracer.start_span, "weather.ingest")

        start, end = _resolve_window(start, end)
        attrs.update(start=str(start), end=str(end))
        if start > end:
            raise WeatherIngestError("start date must be on or before end date")
        sales = pd.read_excel(Path(data_dir) / "coffee_shop_sales.xlsx")
        sales["transaction_date"] = pd.to_datetime(sales.transaction_date).dt.normalize()
        sales["hour"] = sales.transaction_time.apply(lambda t: t.hour)
        sales = sales.loc[sales.transaction_date.between(pd.Timestamp(start), pd.Timestamp(end))]
        readme, hourly, daily, wmo = _workbook_frames(sales, _fetch_weather(start, end))
        attrs.update(hourly_rows=len(hourly), daily_rows=len(daily))
        _write_workbook(Path(out_path), readme, hourly, daily, wmo)
        if meter is not None:
            counter = _emit(meter.create_counter, "weather.rows_upserted")
            if counter is not None:
                _emit(counter.add, len(hourly) + len(daily))
        logger.info(
            "weather.ingest status=success stores=%(stores)s start=%(start)s end=%(end)s "
            "hourly_rows=%(hourly_rows)s daily_rows=%(daily_rows)s missing_hours=%(missing_hours)s",
            attrs,
        )
        return BuildResult(len(hourly), len(daily), 0, len(STORES))
    except Exception as exc:
        if isinstance(exc, WeatherIngestError):
            attrs["missing_hours"] = exc.missing_hours
        if span is not None:
            _emit(_mark_failed, span, exc)
        logger.error(
            "weather.ingest status=failure stores=%(stores)s start=%(start)s end=%(end)s "
            "hourly_rows=%(hourly_rows)s daily_rows=%(daily_rows)s missing_hours=%(missing_hours)s error=%(error)r",
            {**attrs, "error": str(exc)},
        )
        raise
    finally:
        if meter is not None:
            histogram = _emit(meter.create_histogram, "weather.missing_hours")
            if histogram is not None:
                _emit(histogram.record, attrs["missing_hours"])
        if span is not None:
            _emit(span.set_attributes, attrs)
            _emit(span.end)
        if sdk is not None:
            _emit(sdk.shutdown)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=HERE)
    parser.add_argument("--out", type=Path, help="Defaults to weather_forecast.xlsx in --data-dir.")
    parser.add_argument("--start", type=date.fromisoformat, help="Inclusive start date (YYYY-MM-DD).")
    parser.add_argument("--end", type=date.fromisoformat, help="Inclusive end date (YYYY-MM-DD).")
    args = parser.parse_args(argv)
    start, end = _resolve_window(args.start, args.end)
    build(args.data_dir, args.out or args.data_dir / "weather_forecast.xlsx", start, end)
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if log_file := os.environ.get("WEATHER_INGEST_LOG_FILE"):
        try:
            handler = logging.FileHandler(log_file, encoding="utf-8")
            handler.setFormatter(logging.getLogger().handlers[0].formatter)
            logger.addHandler(handler)
        except OSError:
            logger.warning("weather.ingest could not open the configured log file", exc_info=True)
    raise SystemExit(main())
