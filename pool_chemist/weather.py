"""Weather data fetching: Official BOM XML forecast (primary), Open-Meteo (secondary/archive), and offline fallbacks."""

from __future__ import annotations

import csv
import ftplib
import io
import json
import re
import xml.etree.ElementTree as ET
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import requests

from .models import LocationConfig, WeatherDay

BOM_FTP_HOST = "ftp.bom.gov.au"
BOM_FTP_DIR = "/anon/gen/fwo"
OPEN_METEO_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
OPEN_METEO_ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"

# Typical monthly climate averages for Booragoon / Perth, WA (BoM / ARPANSA norms)
# Tuple: (uv_index_max, temp_max_c, temp_min_c, avg_daily_rain_mm)
BOORAGOON_SEASONAL_DEFAULTS: Dict[int, Tuple[float, float, float, float]] = {
    1: (11.5, 31.5, 18.0, 0.5),   # Jan
    2: (10.8, 31.8, 18.3, 0.5),   # Feb
    3: (8.8, 29.5, 16.7, 0.7),    # Mar
    4: (6.3, 25.9, 13.7, 1.3),    # Apr
    5: (4.3, 22.3, 10.7, 3.0),    # May
    6: (3.3, 19.4, 8.7, 4.5),     # Jun
    7: (3.5, 18.4, 7.9, 5.0),     # Jul
    8: (4.8, 19.1, 8.2, 4.0),     # Aug
    9: (6.8, 20.6, 9.6, 2.8),     # Sep
    10: (8.8, 23.3, 11.6, 1.5),   # Oct
    11: (10.5, 26.8, 14.3, 0.9),  # Nov
    12: (11.4, 29.4, 16.4, 0.5),  # Dec
}

# BOM forecast_icon_code -> approximate UV cloud-attenuation multiplier
BOM_ICON_UV_FACTOR: Dict[int, float] = {
    1: 1.00,   # Sunny
    2: 1.00,   # Clear
    3: 0.85,   # Partly cloudy / Mostly sunny
    4: 0.65,   # Cloudy
    6: 0.90,   # Hazy
    8: 0.70,   # Light rain
    9: 0.95,   # Windy
    10: 0.75,  # Fog
    11: 0.68,  # Shower
    12: 0.55,  # Rain
    13: 0.85,  # Dusty
    14: 0.90,  # Frost
    16: 0.58,  # Storm
    17: 0.75,  # Light shower
    18: 0.50,  # Heavy shower
}


def load_weather_file(path: Path) -> Dict[date, WeatherDay]:
    """Load daily weather records from a local CSV or JSON file."""
    if not path.exists():
        raise FileNotFoundError(f"Weather file not found: {path}")

    records: Dict[date, WeatherDay] = {}
    suffix = path.suffix.lower()

    if suffix == ".json":
        raw = json.loads(path.read_text(encoding="utf-8"))
        items = raw["days"] if isinstance(raw, dict) and "days" in raw else raw
        for item in items:
            d = date.fromisoformat(str(item["date"]))
            records[d] = WeatherDay(
                date=d,
                uv_index_max=float(item["uv_index_max"]),
                temp_max_c=float(item["temp_max_c"]),
                temp_min_c=float(item["temp_min_c"]),
                rainfall_mm=float(item.get("rainfall_mm", 0.0)),
                source=f"file:{path.name}",
            )
    elif suffix == ".csv":
        with path.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                d = date.fromisoformat(row["date"].strip())
                records[d] = WeatherDay(
                    date=d,
                    uv_index_max=float(row["uv_index_max"]),
                    temp_max_c=float(row["temp_max_c"]),
                    temp_min_c=float(row["temp_min_c"]),
                    rainfall_mm=float(row.get("rainfall_mm") or 0.0),
                    source=f"file:{path.name}",
                )
    else:
        raise ValueError(f"Unsupported weather file format '{suffix}'. Use .csv or .json.")

    return records


def _parse_bom_precipitation_mm(precip_range: Optional[str], pop_text: Optional[str]) -> float:
    """Convert BOM precipitation_range (e.g. '1 to 5 mm') and PoP% into expected daily mm."""
    if not precip_range:
        return 0.0
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", precip_range)]
    if not nums:
        return 0.0
    midpoint = sum(nums) / len(nums)
    if pop_text:
        m_pop = re.search(r"(\d+)", pop_text)
        if m_pop:
            pop = min(100.0, max(0.0, float(m_pop.group(1)))) / 100.0
            return round(midpoint * max(0.25, pop), 1)
    return round(midpoint, 1)


def parse_bom_forecast_xml(
    xml_bytes: bytes,
    location_aac: str = "WA_PT053",
    metro_aac: str = "WA_ME001",
    product_id: str = "IDW12300",
) -> Dict[date, WeatherDay]:
    """Parse official BOM XML forecast (e.g. IDW12300.xml) into WeatherDay records."""
    root = ET.fromstring(xml_bytes)

    # 1. Extract official UV Index alert values from the metro area (typically day 0)
    uv_by_date: Dict[date, float] = {}
    metro_area = root.find(f".//area[@aac='{metro_aac}']")
    if metro_area is not None:
        for fp in metro_area.findall("forecast-period"):
            start_local = fp.attrib.get("start-time-local", "")
            if len(start_local) < 10:
                continue
            d = date.fromisoformat(start_local[:10])
            for txt in fp.findall("text"):
                if txt.attrib.get("type") == "uv_alert" and txt.text:
                    m_uv = re.search(r"UV\s+Index\s+predicted\s+to\s+reach\s+(\d+(?:\.\d+)?)", txt.text, re.IGNORECASE)
                    if m_uv:
                        uv_by_date[d] = float(m_uv.group(1))

    # Reference clear-sky UV from today's BOM alert if available
    bom_ref_uv: Optional[float] = next(iter(uv_by_date.values()), None)

    # 2. Extract daily max/min temps, rainfall, and icon code for the target town area
    loc_area = root.find(f".//area[@aac='{location_aac}']")
    if loc_area is None:
        raise ValueError(f"BOM area '{location_aac}' not found in product '{product_id}'.")

    days_map: Dict[date, WeatherDay] = {}
    for fp in loc_area.findall("forecast-period"):
        start_local = fp.attrib.get("start-time-local", "")
        if len(start_local) < 10:
            continue
        d = date.fromisoformat(start_local[:10])

        elems = {el.attrib.get("type"): (el.text or "").strip() for el in fp.findall("element")}
        texts = {tx.attrib.get("type"): (tx.text or "").strip() for tx in fp.findall("text")}

        seasonal_uv, seasonal_tmax, seasonal_tmin, _ = BOORAGOON_SEASONAL_DEFAULTS[d.month]

        tmax_str = elems.get("air_temperature_maximum")
        tmin_str = elems.get("air_temperature_minimum")
        if tmax_str is None and tmin_str is None:
            continue

        tmax = float(tmax_str) if tmax_str else seasonal_tmax
        # BOM omits today's minimum temp after early morning; estimate from seasonal spread if missing
        tmin = float(tmin_str) if tmin_str else round(min(tmax - 8.0, seasonal_tmin), 1)
        rain_mm = _parse_bom_precipitation_mm(
            elems.get("precipitation_range"), texts.get("probability_of_precipitation")
        )

        # UV: use official BOM UV alert when present; otherwise attenuate clear-sky UV by BOM icon code
        if d in uv_by_date:
            uv_val = uv_by_date[d]
        else:
            icon_code = int(elems["forecast_icon_code"]) if elems.get("forecast_icon_code", "").isdigit() else 1
            cloud_factor = BOM_ICON_UV_FACTOR.get(icon_code, 0.85)
            clear_sky_base = bom_ref_uv if bom_ref_uv is not None else seasonal_uv
            uv_val = round(max(1.0, clear_sky_base * cloud_factor), 1)

        days_map[d] = WeatherDay(
            date=d,
            uv_index_max=uv_val,
            temp_max_c=tmax,
            temp_min_c=tmin,
            rainfall_mm=rain_mm,
            source=f"bom:{product_id}",
        )

    return days_map


def _fetch_bom_forecast(location: LocationConfig, timeout_s: float = 12.0) -> Dict[date, WeatherDay]:
    """Download and parse the official BOM XML forecast product from ftp.bom.gov.au."""
    remote_path = f"{BOM_FTP_DIR}/{location.bom_product_id}.xml"
    last_exc: Optional[Exception] = None
    for _ in range(2):
        try:
            buf = io.BytesIO()
            with ftplib.FTP(BOM_FTP_HOST, timeout=timeout_s) as ftp:
                ftp.login()
                ftp.retrbinary(f"RETR {remote_path}", buf.write)
            return parse_bom_forecast_xml(
                buf.getvalue(),
                location_aac=location.bom_location_aac,
                metro_aac=location.bom_metro_aac,
                product_id=location.bom_product_id,
            )
        except Exception as exc:
            last_exc = exc
    raise last_exc  # type: ignore[misc]


def _fetch_open_meteo_range(
    location: LocationConfig,
    start_date: date,
    end_date: date,
    timeout_s: float = 15.0,
) -> Dict[date, WeatherDay]:
    """Fetch daily weather from Open-Meteo Forecast (and Archive if needed) with retry."""
    today = date.today()
    days_map: Dict[date, WeatherDay] = {}

    def _get_json(url: str, params: dict) -> dict:
        last_exc: Optional[Exception] = None
        for attempt in range(2):
            try:
                resp = requests.get(url, params=params, timeout=timeout_s)
                resp.raise_for_status()
                return resp.json()
            except Exception as exc:
                last_exc = exc
        raise last_exc  # type: ignore[misc]

    archive_cutoff = today - timedelta(days=5)
    if start_date < archive_cutoff:
        hist_end = min(end_date, archive_cutoff - timedelta(days=1))
        params = {
            "latitude": location.latitude,
            "longitude": location.longitude,
            "start_date": start_date.isoformat(),
            "end_date": hist_end.isoformat(),
            "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum,shortwave_radiation_sum",
            "timezone": location.timezone,
        }
        daily = _get_json(OPEN_METEO_ARCHIVE_URL, params).get("daily", {})
        dates = daily.get("time", [])
        tmaxs = daily.get("temperature_2m_max", [])
        tmins = daily.get("temperature_2m_min", [])
        rains = daily.get("precipitation_sum", [])
        rads = daily.get("shortwave_radiation_sum", [])
        for i, d_str in enumerate(dates):
            d = date.fromisoformat(d_str)
            rad = rads[i] if i < len(rads) and rads[i] is not None else None
            est_uv = max(1.0, min(14.0, round(rad * 0.40, 1))) if rad is not None else BOORAGOON_SEASONAL_DEFAULTS[d.month][0]
            days_map[d] = WeatherDay(
                date=d,
                uv_index_max=est_uv,
                temp_max_c=float(tmaxs[i]),
                temp_min_c=float(tmins[i]),
                rainfall_mm=float(rains[i] or 0.0),
                source="open-meteo-archive",
            )

    forecast_start = max(start_date, archive_cutoff)
    if forecast_start <= end_date:
        params = {
            "latitude": location.latitude,
            "longitude": location.longitude,
            "start_date": forecast_start.isoformat(),
            "end_date": end_date.isoformat(),
            "daily": "uv_index_max,temperature_2m_max,temperature_2m_min,precipitation_sum",
            "timezone": location.timezone,
        }
        daily = _get_json(OPEN_METEO_FORECAST_URL, params).get("daily", {})
        dates = daily.get("time", [])
        uvs = daily.get("uv_index_max", [])
        tmaxs = daily.get("temperature_2m_max", [])
        tmins = daily.get("temperature_2m_min", [])
        rains = daily.get("precipitation_sum", [])
        for i, d_str in enumerate(dates):
            d = date.fromisoformat(d_str)
            uv_val = uvs[i] if i < len(uvs) and uvs[i] is not None else BOORAGOON_SEASONAL_DEFAULTS[d.month][0]
            days_map[d] = WeatherDay(
                date=d,
                uv_index_max=float(uv_val),
                temp_max_c=float(tmaxs[i]),
                temp_min_c=float(tmins[i]),
                rainfall_mm=float(rains[i] or 0.0),
                source="open-meteo",
            )

    return days_map


def seasonal_fallback_day(d: date) -> WeatherDay:
    """Return a Booragoon, WA monthly climate average WeatherDay."""
    uv, tmax, tmin, rain = BOORAGOON_SEASONAL_DEFAULTS[d.month]
    return WeatherDay(
        date=d,
        uv_index_max=uv,
        temp_max_c=tmax,
        temp_min_c=tmin,
        rainfall_mm=rain,
        source="booragoon-seasonal-fallback",
    )


def get_weather_series(
    location: LocationConfig,
    start_date: date,
    num_days: int,
    weather_file: Optional[Path] = None,
    allow_network: bool = True,
) -> Tuple[List[WeatherDay], str]:
    """Return a contiguous list of WeatherDay entries and a summary of the data source.

    Resolution order:
      1. Explicit local CSV/JSON file (if provided)
      2. Official Australian Bureau of Meteorology (BOM) XML forecast (ftp.bom.gov.au)
      3. Open-Meteo Forecast/Archive API for any dates outside BOM's 7-day window (or if BOM fails)
      4. Booragoon seasonal climate fallback for any remaining missing/offline dates
    """
    if num_days <= 0:
        return [], "none"

    requested_dates = [start_date + timedelta(days=i) for i in range(num_days)]
    end_date = requested_dates[-1]
    by_date: Dict[date, WeatherDay] = {}
    sources_used: List[str] = []

    if weather_file is not None:
        by_date = load_weather_file(weather_file)
        sources_used.append(f"file:{weather_file.name}")
    elif allow_network:
        # 1. Primary: Official BOM XML forecast
        try:
            bom_days = _fetch_bom_forecast(location)
            matched_bom = {d: bom_days[d] for d in requested_dates if d in bom_days}
            if matched_bom:
                by_date.update(matched_bom)
                sources_used.append(f"bom:{location.bom_product_id}")
        except Exception:
            pass

        # 2. Secondary: Fill any remaining dates (e.g. historical or day +7 beyond BOM) via Open-Meteo
        missing_dates = [d for d in requested_dates if d not in by_date]
        if missing_dates:
            try:
                om_days = _fetch_open_meteo_range(location, missing_dates[0], missing_dates[-1])
                matched_om = {d: om_days[d] for d in missing_dates if d in om_days}
                if matched_om:
                    by_date.update(matched_om)
                    sources_used.append("open-meteo")
            except Exception:
                pass

    series: List[WeatherDay] = []
    used_fallback = False
    for d in requested_dates:
        if d in by_date:
            series.append(by_date[d])
        else:
            series.append(seasonal_fallback_day(d))
            used_fallback = True

    if used_fallback:
        sources_used.append("booragoon-seasonal-fallback")

    summary = " + ".join(sources_used) if sources_used else "booragoon-seasonal-fallback"
    return series, summary
