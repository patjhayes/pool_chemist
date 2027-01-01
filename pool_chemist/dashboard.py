"""Self-contained interactive HTML dashboard generator for pool_chemist."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List
from zoneinfo import ZoneInfo

from .models import AppConfig, ForecastOutput, PoolStore
from .plotting import CHLORINE_DOSE_KEYS, PH_DOSE_KEYS, _build_historical_series

AWST = ZoneInfo("Australia/Perth")


def _build_dashboard_payload(
    store: PoolStore, forecast: ForecastOutput, config: AppConfig
) -> Dict[str, Any]:
    """Assemble clean JSON payload embedded directly into output/dashboard.html."""
    today = forecast.current_estimated_state.as_of
    hist_dates, hist_fc, hist_ph, hist_temp, hist_weather, hist_cover = _build_historical_series(
        store, forecast, config, max_history_days=30
    )

    # Unified sorted date axis covering history + 7-day forecast
    weather_by_date = {w.date: (w, cov) for w, cov in zip(hist_weather, hist_cover)}
    for entry in forecast.forecast:
        weather_by_date[entry.date] = (entry.weather, entry.operations.cover_on)
    all_dates = sorted(weather_by_date.keys())
    date_labels = [d.strftime("%d %b") for d in all_dates]
    iso_dates = [d.isoformat() for d in all_dates]

    hist_fc_map = dict(zip(hist_dates, hist_fc))
    hist_ph_map = dict(zip(hist_dates, hist_ph))
    hist_temp_map = dict(zip(hist_dates, hist_temp))

    pred_fc_map = {today: forecast.current_estimated_state.free_chlorine_ppm}
    pred_ph_map = {today: forecast.current_estimated_state.ph}
    pred_temp_map = {today: forecast.current_estimated_state.water_temp_c}
    evap_l_map: Dict[Any, float] = {}
    rain_map: Dict[Any, float] = {}
    for entry in forecast.forecast:
        pred_fc_map[entry.date] = entry.state.free_chlorine_ppm
        pred_ph_map[entry.date] = entry.state.ph
        pred_temp_map[entry.date] = entry.state.water_temp_c
        evap_l_map[entry.date] = entry.breakdown.evaporation_litres
        rain_map[entry.date] = entry.weather.rainfall_mm

    x_min, x_max = all_dates[0], all_dates[-1]
    shop_fc_map = {s.date: s.free_chlorine_ppm for s in store.shop_tests if x_min <= s.date <= x_max}
    shop_ph_map = {s.date: s.ph for s in store.shop_tests if x_min <= s.date <= x_max}
    shop_temp_map = {
        s.date: s.water_temp_c
        for s in store.shop_tests
        if x_min <= s.date <= x_max and s.water_temp_c is not None
    }
    strip_fc_map = {
        s.date: s.free_chlorine_ppm
        for s in store.strip_tests
        if x_min <= s.date <= x_max and s.free_chlorine_ppm is not None
    }
    strip_ph_map = {
        s.date: s.ph
        for s in store.strip_tests
        if x_min <= s.date <= x_max and s.ph is not None
    }
    bulk_temp_map = {
        t.date: t.estimated_bulk_temp_c for t in store.temp_readings if x_min <= t.date <= x_max
    }
    raw_surface_map = {
        t.date: t.raw_surface_reading_c
        for t in store.temp_readings
        if x_min <= t.date <= x_max and t.stratification_offset_applied_c > 0
    }

    ts_ref = forecast.last_synced_at or forecast.generated_at
    ts_awst = ts_ref.astimezone(AWST) if ts_ref.tzinfo else datetime.now(AWST)

    ops = forecast.operational_assumptions
    cover_label = (
        "EnergyGuard SLA"
        if config.pool.cover_type == "energyguard_sla"
        else ("Solar Cover" if config.pool.cover_type == "standard_solar" else "None")
    )

    today_idx = all_dates.index(today) if today in all_dates else 0

    return {
        "updated_awst": ts_awst.strftime("%Y-%m-%d %H:%M AWST"),
        "pool": {
            "name": config.pool.name,
            "volume_litres": config.pool.volume_litres,
            "surface": config.pool.surface,
            "length_m": config.pool.length_m,
            "width_m": config.pool.width_m,
            "surface_area_m2": config.pool.surface_area_m2,
            "cover_type": config.pool.cover_type,
            "cover_label": cover_label,
        },
        "sanitiser": {
            "summary": forecast.sanitiser_summary,
            "rated_g_per_hr": config.sanitiser.effective_rated_g_per_hr,
            "min_salt": config.sanitiser.min_operating_salt_ppm,
            "rec_salt": config.sanitiser.recommended_salt_ppm,
            "max_salt": config.sanitiser.max_operating_salt_ppm,
            "low_salt_frac": config.sanitiser.low_salt_output_fraction,
        },
        "weather_source": forecast.weather_source,
        "next_shop_test_due": forecast.next_shop_test_due.isoformat() if forecast.next_shop_test_due else None,
        "operations": ops.model_dump(),
        "calibration": forecast.calibration.model_dump(mode="json"),
        "targets": {
            "fc": list(config.targets.free_chlorine_ppm),
            "ph": list(config.targets.ph),
            "ta": list(config.targets.total_alkalinity_ppm),
            "cya": list(config.targets.cya_ppm),
            "salt": list(config.targets.salt_ppm),
            "ch": list(config.targets.calcium_hardness_ppm),
            "phosphates": list(config.targets.phosphates_ppm),
            "water_temp": list(config.targets.water_temp_c),
            "vent_temp": config.targets.water_temp_vent_overnight_c,
        },
        "model_params": config.model_parameters.model_dump(),
        "current_state": forecast.current_estimated_state.model_dump(mode="json"),
        "today_index": today_idx,
        "series": {
            "labels": date_labels,
            "iso_dates": iso_dates,
            "hist_fc": [hist_fc_map.get(d) for d in all_dates],
            "pred_fc": [pred_fc_map.get(d) for d in all_dates],
            "shop_fc": [shop_fc_map.get(d) for d in all_dates],
            "strip_fc": [strip_fc_map.get(d) for d in all_dates],
            "hist_ph": [hist_ph_map.get(d) for d in all_dates],
            "pred_ph": [pred_ph_map.get(d) for d in all_dates],
            "shop_ph": [shop_ph_map.get(d) for d in all_dates],
            "strip_ph": [strip_ph_map.get(d) for d in all_dates],
            "hist_temp": [hist_temp_map.get(d) for d in all_dates],
            "pred_temp": [pred_temp_map.get(d) for d in all_dates],
            "shop_temp": [shop_temp_map.get(d) for d in all_dates],
            "bulk_temp": [bulk_temp_map.get(d) for d in all_dates],
            "raw_surface_temp": [raw_surface_map.get(d) for d in all_dates],
            "uv_max": [weather_by_date[d][0].uv_index_max for d in all_dates],
            "temp_max": [weather_by_date[d][0].temp_max_c for d in all_dates],
            "temp_min": [weather_by_date[d][0].temp_min_c for d in all_dates],
            "cover_on": [weather_by_date[d][1] for d in all_dates],
            "evap_litres": [evap_l_map.get(d, 0.0) for d in all_dates],
            "rainfall_mm": [rain_map.get(d, 0.0) for d in all_dates],
        },
        "doses": [
            {
                "date": d.date.isoformat(),
                "label": d.date.strftime("%d %b"),
                "chemical": d.chemical,
                "amount": d.amount,
                "unit": d.unit,
                "category": "chlorine" if d.chemical in CHLORINE_DOSE_KEYS else (
                    "ph" if d.chemical in PH_DOSE_KEYS else "other"
                ),
                "notes": d.notes,
            }
            for d in store.dose_events
            if x_min <= d.date <= x_max
        ],
        "history": {
            "shop_tests": [s.model_dump(mode="json") for s in sorted(store.shop_tests, key=lambda x: x.date)],
            "strip_tests": [s.model_dump(mode="json") for s in sorted(store.strip_tests, key=lambda x: x.date)],
            "temp_readings": [t.model_dump(mode="json") for t in sorted(store.temp_readings, key=lambda x: x.date)],
            "dose_events": [
                {
                    **d.model_dump(mode="json"),
                    "label": config.chemicals[d.chemical].label if d.chemical in config.chemicals else d.chemical,
                }
                for d in sorted(store.dose_events, key=lambda x: x.date)
            ],
            "chemical_totals": _summarize_chemical_totals(store, config),
        },
        "forecast": [entry.model_dump(mode="json") for entry in forecast.forecast],
        "alerts": [a.model_dump(mode="json") for a in forecast.alerts],
        "recommendations": [r.model_dump(mode="json") for r in forecast.recommendations],
    }


def _summarize_chemical_totals(store: PoolStore, config: AppConfig) -> List[Dict[str, Any]]:
    """Aggregate cumulative chemical doses across all logged history."""
    totals: Dict[str, Dict[str, Any]] = {}
    for d in store.dose_events:
        unit = d.unit.strip()
        amt = float(d.amount)
        # Normalize kg -> g and L -> mL for clean aggregation
        if unit.lower() == "kg":
            amt *= 1000.0
            unit = "g"
        elif unit.lower() == "l":
            amt *= 1000.0
            unit = "mL"
        entry = totals.setdefault(
            d.chemical,
            {
                "chemical": d.chemical,
                "label": config.chemicals[d.chemical].label if d.chemical in config.chemicals else d.chemical,
                "total_amount": 0.0,
                "unit": unit,
                "count": 0,
            },
        )
        entry["total_amount"] = round(entry["total_amount"] + amt, 1)
        entry["count"] += 1
    return sorted(totals.values(), key=lambda x: (-x["count"], x["chemical"]))


DASHBOARD_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Pool Chemist — Booragoon 20kL Dashboard</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.3/dist/chart.umd.min.js"></script>
<style>
  :root {
    --bg: #f4f7fb;
    --card: #ffffff;
    --border: #e2e8f0;
    --text: #1e293b;
    --muted: #64748b;
    --accent: #0284c7;
    --accent-soft: #e0f2fe;
    --ok: #16a34a;
    --ok-bg: #dcfce7;
    --warn: #d97706;
    --warn-bg: #fef3c7;
    --crit: #dc2626;
    --crit-bg: #fee2e2;
    --info: #2563eb;
    --info-bg: #dbeafe;
    --shadow: 0 1px 3px rgba(15, 23, 42, 0.06), 0 4px 14px rgba(15, 23, 42, 0.04);
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.45;
  }
  .container {
    max-width: 1220px;
    margin: 0 auto;
    padding: 20px 18px 40px;
  }
  header {
    background: linear-gradient(135deg, #0c4a6e 0%, #0369a1 60%, #0284c7 100%);
    color: #fff;
    border-radius: 16px;
    padding: 22px 26px;
    box-shadow: var(--shadow);
    margin-bottom: 16px;
  }
  .header-top {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: flex-start;
    gap: 12px;
  }
  header h1 {
    margin: 0 0 4px;
    font-size: 1.45rem;
    font-weight: 700;
    letter-spacing: -0.02em;
  }
  .subtitle {
    font-size: 0.88rem;
    color: #bae6fd;
  }
  .meta-pills {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    margin-top: 14px;
  }
  .pill {
    background: rgba(255, 255, 255, 0.14);
    border: 1px solid rgba(255, 255, 255, 0.22);
    backdrop-filter: blur(4px);
    padding: 5px 11px;
    border-radius: 999px;
    font-size: 0.8rem;
    font-weight: 500;
    color: #f8fafc;
  }
  .pill strong { color: #fff; }
  .kpi-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(165px, 1fr));
    gap: 12px;
    margin-bottom: 16px;
  }
  .kpi {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 14px 16px;
    box-shadow: var(--shadow);
  }
  .kpi-label {
    font-size: 0.76rem;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--muted);
    font-weight: 600;
  }
  .kpi-val {
    font-size: 1.5rem;
    font-weight: 700;
    margin: 4px 0 2px;
    color: var(--text);
  }
  .kpi-target {
    font-size: 0.76rem;
    color: var(--muted);
    display: flex;
    justify-content: space-between;
    align-items: center;
  }
  .badge {
    display: inline-block;
    padding: 2px 8px;
    border-radius: 999px;
    font-size: 0.7rem;
    font-weight: 700;
    letter-spacing: 0.02em;
  }
  .badge-ok { background: var(--ok-bg); color: var(--ok); }
  .badge-warn { background: var(--warn-bg); color: var(--warn); }
  .badge-crit { background: var(--crit-bg); color: var(--crit); }
  .badge-info { background: var(--info-bg); color: var(--info); }

  .sim-bar {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 16px 20px;
    box-shadow: var(--shadow);
    margin-bottom: 16px;
  }
  .sim-header {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    margin-bottom: 12px;
  }
  .sim-title {
    font-weight: 700;
    font-size: 0.96rem;
    color: #0c4a6e;
  }
  .sim-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
    gap: 14px;
    align-items: center;
  }
  .control label {
    display: flex;
    justify-content: space-between;
    font-size: 0.82rem;
    font-weight: 600;
    margin-bottom: 4px;
    color: var(--text);
  }
  .control input[type="range"] {
    width: 100%;
    accent-color: var(--accent);
  }
  .toggle-row {
    display: flex;
    align-items: center;
    gap: 8px;
    font-size: 0.84rem;
    font-weight: 600;
  }
  .btn-reset {
    background: var(--accent-soft);
    color: #0369a1;
    border: 1px solid #bae6fd;
    border-radius: 8px;
    padding: 5px 12px;
    font-size: 0.8rem;
    font-weight: 600;
    cursor: pointer;
  }
  .btn-reset:hover { background: #bae6fd; }

  .charts-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 16px;
    margin-bottom: 16px;
  }
  @media (max-width: 860px) {
    .charts-grid { grid-template-columns: 1fr; }
  }
  .card {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 16px 18px;
    box-shadow: var(--shadow);
  }
  .card h2 {
    margin: 0 0 10px;
    font-size: 0.98rem;
    font-weight: 700;
    color: #0f172a;
    display: flex;
    justify-content: space-between;
    align-items: center;
  }
  .card h2 span {
    font-size: 0.76rem;
    font-weight: 500;
    color: var(--muted);
  }
  .chart-wrap {
    position: relative;
    height: 265px;
    width: 100%;
  }

  .two-col {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 16px;
    margin-bottom: 16px;
  }
  @media (max-width: 860px) {
    .two-col { grid-template-columns: 1fr; }
  }
  .list-item {
    display: flex;
    gap: 10px;
    align-items: flex-start;
    padding: 9px 10px;
    border-radius: 10px;
    margin-bottom: 8px;
    border: 1px solid var(--border);
    font-size: 0.86rem;
  }
  .list-item:last-child { margin-bottom: 0; }
  .item-sub {
    font-size: 0.78rem;
    color: var(--muted);
    margin-top: 2px;
  }

  .table-wrap { overflow-x: auto; }
  table {
    width: 100%;
    border-collapse: collapse;
    font-size: 0.84rem;
  }
  th, td {
    padding: 9px 10px;
    text-align: left;
    border-bottom: 1px solid var(--border);
    white-space: nowrap;
  }
  th {
    font-size: 0.74rem;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--muted);
    background: #f8fafc;
  }
  tr:hover td { background: #f8fafc; }
  .advice-ON { background: #dcfce7; color: #15803d; }
  .advice-ON_DAY_OFF_NIGHT { background: #fef3c7; color: #b45309; }
  .advice-OFF { background: #e2e8f0; color: #334155; }

  .tab-bar {
    display: flex;
    gap: 8px;
    margin-bottom: 16px;
    background: var(--card);
    padding: 6px;
    border-radius: 12px;
    border: 1px solid var(--border);
    box-shadow: var(--shadow);
    width: fit-content;
  }
  .tab-btn {
    border: none;
    background: transparent;
    color: var(--muted);
    font-size: 0.88rem;
    font-weight: 700;
    padding: 8px 18px;
    border-radius: 8px;
    cursor: pointer;
    transition: all 0.15s ease;
  }
  .tab-btn:hover { color: var(--text); background: #f1f5f9; }
  .tab-btn.active {
    background: #0369a1;
    color: #ffffff;
    box-shadow: 0 2px 6px rgba(3, 105, 161, 0.25);
  }
  .tab-panel { display: none; }
  .tab-panel.active { display: block; }

  .filter-bar {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin-bottom: 12px;
  }
  .filter-btn {
    border: 1px solid var(--border);
    background: #f8fafc;
    color: var(--muted);
    font-size: 0.78rem;
    font-weight: 600;
    padding: 4px 11px;
    border-radius: 999px;
    cursor: pointer;
  }
  .filter-btn.active {
    background: #0369a1;
    color: #fff;
    border-color: #0369a1;
  }
  .type-shop { background: #dbeafe; color: #1d4ed8; }
  .type-strip { background: #ffedd5; color: #c2410c; }
  .type-dose { background: #dcfce7; color: #15803d; }
  .type-temp { background: #ccfbf1; color: #0f766e; }
  .type-cal { background: #f3e8ff; color: #7e22ce; }

  .log-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(310px, 1fr));
    gap: 14px;
    margin-bottom: 14px;
  }
  .log-card {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 15px 16px;
    box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
    transition: border-color 0.15s ease;
  }
  .log-card.enabled {
    border-color: #0284c7;
    box-shadow: 0 0 0 1px rgba(2, 132, 199, 0.18);
  }
  .log-card-head {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    margin-bottom: 10px;
    padding-bottom: 8px;
    border-bottom: 1px solid #f1f5f9;
  }
  .log-card-head label {
    display: flex;
    align-items: center;
    gap: 8px;
    font-size: 0.92rem;
    font-weight: 700;
    color: #0f172a;
    cursor: pointer;
    margin: 0;
  }
  .log-card-head input[type="checkbox"] {
    width: 17px;
    height: 17px;
    accent-color: #0284c7;
    cursor: pointer;
  }
  .field-row {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(125px, 1fr));
    gap: 10px;
    margin-bottom: 10px;
  }
  .field {
    display: flex;
    flex-direction: column;
    gap: 4px;
  }
  .field label {
    font-size: 0.76rem;
    font-weight: 600;
    color: var(--muted);
  }
  .field input[type="text"],
  .field input[type="number"],
  .field input[type="date"],
  .field input[type="time"],
  .field input[type="password"],
  .field select {
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 7px 10px;
    font-size: 0.86rem;
    color: var(--text);
    background: #fff;
    width: 100%;
  }
  .field input:focus, .field select:focus {
    outline: none;
    border-color: #0284c7;
    box-shadow: 0 0 0 2px rgba(2, 132, 199, 0.14);
  }
  .quick-pills {
    display: flex;
    flex-wrap: wrap;
    gap: 5px;
    margin-top: 4px;
  }
  .q-pill {
    border: 1px solid var(--border);
    background: #f8fafc;
    color: #334155;
    font-size: 0.72rem;
    font-weight: 600;
    padding: 3px 8px;
    border-radius: 999px;
    cursor: pointer;
  }
  .q-pill:hover { background: #e0f2fe; border-color: #7dd3fc; color: #0369a1; }
  .btn-primary {
    background: linear-gradient(135deg, #0369a1, #0284c7);
    color: #fff;
    border: none;
    border-radius: 9px;
    padding: 10px 18px;
    font-size: 0.9rem;
    font-weight: 700;
    cursor: pointer;
    box-shadow: 0 2px 6px rgba(2, 132, 199, 0.25);
  }
  .btn-primary:hover { filter: brightness(1.06); }
  .btn-primary:disabled { opacity: 0.55; cursor: not-allowed; }
  .btn-secondary {
    background: #f1f5f9;
    color: #334155;
    border: 1px solid var(--border);
    border-radius: 9px;
    padding: 9px 14px;
    font-size: 0.84rem;
    font-weight: 600;
    cursor: pointer;
  }
  .btn-secondary:hover { background: #e2e8f0; }
  .action-bar {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 14px 16px;
    margin-bottom: 14px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
  }
  .action-btns { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  .status-box {
    margin-top: 10px;
    padding: 10px 13px;
    border-radius: 9px;
    font-size: 0.84rem;
    display: none;
  }
  .status-box.show { display: block; }
  .status-info { background: #eff6ff; border: 1px solid #bfdbfe; color: #1e40af; }
  .status-ok { background: #f0fdf4; border: 1px solid #bbf7d0; color: #166534; }
  .status-err { background: #fef2f2; border: 1px solid #fecaca; color: #991b1b; }
  .gh-connect-bar {
    background: #f8fafc;
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 12px 15px;
    margin-bottom: 14px;
  }
  .gh-connect-head {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
  }
  .json-preview {
    background: #0f172a;
    color: #e2e8f0;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 0.76rem;
    padding: 11px 13px;
    border-radius: 8px;
    overflow-x: auto;
    margin-top: 8px;
    white-space: pre;
  }

  footer {
    text-align: center;
    font-size: 0.76rem;
    color: var(--muted);
    margin-top: 18px;
  }
</style>
</head>
<body>
<div class="container">
  <header>
    <div class="header-top">
      <div>
        <h1 id="poolTitle">Pool Chemist Dashboard</h1>
        <div class="subtitle" id="poolSubtitle"></div>
      </div>
      <div class="pill" id="updatedPill"></div>
    </div>
    <div class="meta-pills" id="assumptionsPills"></div>
  </header>

  <nav class="tab-bar" role="tablist">
    <button class="tab-btn active" id="btnTabForecast" data-tab="forecast" type="button">7-Day Forecast &amp; Simulator</button>
    <button class="tab-btn" id="btnTabHistory" data-tab="history" type="button">Historical Tests &amp; Dosing</button>
    <button class="tab-btn" id="btnTabLog" data-tab="log" type="button">Log &amp; Update Model</button>
  </nav>

  <!-- ==================== FORECAST TAB ==================== -->
  <div class="tab-panel active" id="tabForecast">
    <section class="kpi-grid" id="kpiGrid"></section>

    <section class="sim-bar">
      <div class="sim-header">
        <div class="sim-title">Interactive What-If Simulator (Live 7-Day Preview)</div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;">
          <button class="btn-reset" id="presetDayOnNightOffBtn" type="button">Day ON / Night OFF</button>
          <button class="btn-reset" id="resetSimBtn" type="button">Reset to Model Assumptions</button>
        </div>
      </div>
      <div class="sim-grid">
        <div class="control">
          <label><span>Madimack InverCHLOR Output</span><span id="lblSwc">35%</span></label>
          <input id="simSwc" type="range" min="0" max="100" step="5" />
        </div>
        <div class="control">
          <label><span>Pump Runtime</span><span id="lblPump">6.0 hr/day</span></label>
          <input id="simPump" type="range" min="1" max="12" step="0.5" />
        </div>
        <div class="control">
          <label><span>Day Cover On (UV + Solar)</span><span id="lblCover">100%</span></label>
          <input id="simCover" type="range" min="0" max="100" step="10" />
        </div>
        <div class="control">
          <label><span>Night Cover On (Cooling)</span><span id="lblCoverNight">100%</span></label>
          <input id="simCoverNight" type="range" min="0" max="100" step="10" />
        </div>
      </div>
    </section>

    <section class="charts-grid">
      <div class="card">
        <h2>1. Free Chlorine (FC) <span id="fcTargetLbl"></span></h2>
        <div class="chart-wrap"><canvas id="chartFc"></canvas></div>
      </div>
      <div class="card">
        <h2>2. pH Level <span id="phTargetLbl"></span></h2>
        <div class="chart-wrap"><canvas id="chartPh"></canvas></div>
      </div>
      <div class="card">
        <h2>3. Water Temperature <span id="wtTargetLbl"></span></h2>
        <div class="chart-wrap"><canvas id="chartTemp"></canvas></div>
      </div>
      <div class="card">
        <h2>4. Booragoon Weather &amp; Evaporation <span id="wxSourceLbl"></span></h2>
        <div class="chart-wrap"><canvas id="chartWx"></canvas></div>
      </div>
    </section>

    <section class="two-col">
      <div class="card">
        <h2>Alerts <span id="alertCount"></span></h2>
        <div id="alertsList"></div>
      </div>
      <div class="card">
        <h2>Prioritised Recommendations <span id="recCount"></span></h2>
        <div id="recsList"></div>
      </div>
    </section>

    <section class="card">
      <h2>7-Day Forecast &amp; EnergyGuard SLA Cover Advice <span id="tableSub"></span></h2>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Date</th>
              <th>Max UV</th>
              <th>Air (Min/Max)</th>
              <th>Water Temp</th>
              <th>Evap (L)</th>
              <th>FC (ppm)</th>
              <th>pH</th>
              <th>Salt (ppm)</th>
              <th>Cover Advice</th>
              <th>Flags</th>
            </tr>
          </thead>
          <tbody id="forecastTbody"></tbody>
        </table>
      </div>
    </section>
  </div>

  <!-- ==================== HISTORY TAB ==================== -->
  <div class="tab-panel" id="tabHistory">
    <section class="kpi-grid" id="histKpiGrid"></section>

    <section class="charts-grid">
      <div class="card">
        <h2>1. All-Time FC &amp; pH Readings <span>Shop Tests vs Strips</span></h2>
        <div class="chart-wrap"><canvas id="chartHistChem"></canvas></div>
      </div>
      <div class="card">
        <h2>2. Chemical Dosage Over Time <span>All Logged Additions</span></h2>
        <div class="chart-wrap"><canvas id="chartHistDoses"></canvas></div>
      </div>
      <div class="card">
        <h2>3. Water Temperature History <span>Est. Bulk vs Raw 100mm Surface</span></h2>
        <div class="chart-wrap"><canvas id="chartHistTemp"></canvas></div>
      </div>
      <div class="card">
        <h2>4. Balance &amp; Minerals History <span>Salt, CH, TA &amp; CYA</span></h2>
        <div class="chart-wrap"><canvas id="chartHistBalance"></canvas></div>
      </div>
    </section>

    <section class="two-col">
      <div class="card">
        <h2>Cumulative Chemical Totals <span id="chemTotalsCount"></span></h2>
        <div id="chemTotalsList"></div>
      </div>
      <div class="card">
        <h2>Learned Calibration Multipliers <span id="calLastLbl"></span></h2>
        <div id="calMultipliersList"></div>
      </div>
    </section>

    <section class="card">
      <h2>Chronological Event Log <span id="logCountLbl"></span></h2>
      <div class="filter-bar" id="logFilterBar">
        <button class="filter-btn active" data-filter="all" type="button">All</button>
        <button class="filter-btn" data-filter="shop" type="button">Shop Tests</button>
        <button class="filter-btn" data-filter="strip" type="button">Test Strips</button>
        <button class="filter-btn" data-filter="dose" type="button">Chemical Doses</button>
        <button class="filter-btn" data-filter="temp" type="button">Temperatures</button>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Date</th>
              <th>Type</th>
              <th>Measured / Action</th>
              <th>Details</th>
              <th>Notes</th>
            </tr>
          </thead>
          <tbody id="historyLogTbody"></tbody>
        </table>
      </div>
    </section>
  </div>

  <!-- ==================== LOG & UPDATE MODEL TAB ==================== -->
  <div class="tab-panel" id="tabLog">
    <section class="gh-connect-bar">
      <div class="gh-connect-head">
        <div>
          <strong style="font-size:0.9rem;">Live Model Sync (GitHub Actions)</strong>
          <span id="ghStatusBadge" class="badge flag-warn" style="margin-left:8px;">NOT CONNECTED</span>
        </div>
        <button class="btn-secondary" id="toggleGhSetupBtn" type="button" style="padding:5px 11px;font-size:0.78rem;">Configure Token</button>
      </div>
      <div id="ghSetupPanel" style="margin-top:10px;display:none;">
        <p style="font-size:0.8rem;color:#475569;margin-bottom:8px;">
          Paste a <strong>Fine-grained GitHub Personal Access Token</strong> scoped <em>only</em> to <code>patjhayes/pool_chemist</code> with <strong>Actions: Read and write</strong>. It is saved only in this browser's <code>localStorage</code> and never stored in the repo.
        </p>
        <div class="field-row" style="align-items:end;">
          <div class="field" style="grid-column:span 2;">
            <label for="ghTokenInput">GitHub Fine-Grained Token (PAT)</label>
            <input id="ghTokenInput" type="password" placeholder="github_pat_..." autocomplete="off" />
          </div>
          <div class="field">
            <label for="ghRepoInput">Repository</label>
            <input id="ghRepoInput" type="text" value="patjhayes/pool_chemist" />
          </div>
        </div>
        <div class="action-btns">
          <button class="btn-primary" id="saveGhTokenBtn" type="button" style="padding:7px 14px;font-size:0.82rem;">Save &amp; Test Connection</button>
          <button class="btn-secondary" id="clearGhTokenBtn" type="button" style="padding:7px 12px;font-size:0.8rem;">Disconnect / Clear</button>
        </div>
        <div id="ghConnectMsg" class="status-box"></div>
      </div>
    </section>

    <section class="card" style="margin-bottom:14px;">
      <h2>Timestamp &amp; Notes <span id="logAwstNow">AWST</span></h2>
      <div class="field-row">
        <div class="field">
          <label for="logDate">Date (Perth AWST)</label>
          <input id="logDate" type="date" />
        </div>
        <div class="field">
          <label for="logTime">Time (Perth AWST)</label>
          <input id="logTime" type="time" />
        </div>
        <div class="field" style="grid-column:span 2;">
          <label for="logNotes">Notes (optional)</label>
          <input id="logNotes" type="text" placeholder="e.g. Boosted after swim, pre-dissolved in bucket..." />
        </div>
      </div>
    </section>

    <div class="log-grid">
      <!-- 1. Operational Settings -->
      <section class="log-card" id="cardOps">
        <div class="log-card-head">
          <label><input type="checkbox" id="chkOps" /> 1. Chlorinator, Pump &amp; Cover (Ops)</label>
          <span class="badge type-cal">ops_update</span>
        </div>
        <div class="field-row">
          <div class="field">
            <label for="inpSwc">InverCHLOR Output (%)</label>
            <input id="inpSwc" type="number" min="0" max="100" step="5" />
            <div class="quick-pills">
              <button type="button" class="q-pill" data-set="inpSwc:0">0%</button>
              <button type="button" class="q-pill" data-set="inpSwc:35">35%</button>
              <button type="button" class="q-pill" data-set="inpSwc:55">55%</button>
              <button type="button" class="q-pill" data-set="inpSwc:75">75%</button>
              <button type="button" class="q-pill" data-set="inpSwc:100">100%</button>
            </div>
          </div>
          <div class="field">
            <label for="inpPump">Generator / Pump Duration (hr/day)</label>
            <input id="inpPump" type="number" min="0" max="24" step="0.5" />
            <div class="quick-pills">
              <button type="button" class="q-pill" data-set="inpPump:4">4h</button>
              <button type="button" class="q-pill" data-set="inpPump:6">6h</button>
              <button type="button" class="q-pill" data-set="inpPump:8">8h</button>
              <button type="button" class="q-pill" data-set="inpPump:10">10h</button>
            </div>
          </div>
        </div>
        <div class="field-row">
          <div class="field">
            <label for="inpCover">Day Cover On (%)</label>
            <input id="inpCover" type="number" min="0" max="100" step="5" />
            <div class="quick-pills">
              <button type="button" class="q-pill" data-set="inpCover:0">0%</button>
              <button type="button" class="q-pill" data-set="inpCover:75">75%</button>
              <button type="button" class="q-pill" data-set="inpCover:100">100%</button>
            </div>
          </div>
          <div class="field">
            <label for="inpCoverNight">Night Cover On (%)</label>
            <input id="inpCoverNight" type="number" min="0" max="100" step="5" />
            <div class="quick-pills">
              <button type="button" class="q-pill" data-set="inpCoverNight:0">OFF (0%)</button>
              <button type="button" class="q-pill" data-set="inpCoverNight:75">1/4 Vent</button>
              <button type="button" class="q-pill" data-set="inpCoverNight:100">ON (100%)</button>
            </div>
          </div>
        </div>
        <div class="quick-pills" style="margin-bottom:8px;">
          <button type="button" class="q-pill" id="opsPresetDayOnNightOff" style="background:#e0f2fe;border-color:#7dd3fc;color:#0369a1;">Day ON / Night OFF (100% / 0%)</button>
          <button type="button" class="q-pill" id="opsPresetBothOn">Both ON (100%)</button>
          <button type="button" class="q-pill" id="opsPresetBothOff">Both OFF (0%)</button>
        </div>
        <div class="field-row">
          <div class="field">
            <label for="inpAcidDoser">Auto Acid Doser (mL/day)</label>
            <input id="inpAcidDoser" type="number" min="0" max="1000" step="10" value="0" />
          </div>
        </div>
      </section>

      <!-- 2. Chemical Dosage -->
      <section class="log-card" id="cardDose">
        <div class="log-card-head">
          <label><input type="checkbox" id="chkDose" /> 2. Chemical Dosage</label>
          <span class="badge type-dose">dose</span>
        </div>
        <div class="field-row">
          <div class="field" style="grid-column:span 2;">
            <label for="inpChem">Chemical</label>
            <select id="inpChem">
              <option value="cal_hypo_70pct" data-unit="g">Granular Pool Chlorine (70% Cal-Hypo)</option>
              <option value="liquid_chlorine_12_5pct" data-unit="mL">Liquid Chlorine (12.5%)</option>
              <option value="hydrochloric_acid_32pct" data-unit="mL">Hydrochloric Acid (32%)</option>
              <option value="sodium_bicarbonate" data-unit="g">Buffer / Sodium Bicarbonate</option>
              <option value="soda_ash" data-unit="g">pH Increaser / Soda Ash</option>
              <option value="stabiliser_cya" data-unit="g">Stabiliser / Cyanuric Acid (CYA)</option>
              <option value="calcium_chloride_77pct" data-unit="g">Calcium Hardness Increaser (77%)</option>
              <option value="pool_salt" data-unit="g">Pool Salt (NaCl)</option>
              <option value="phosphate_remover" data-unit="mL">Phosphate Remover (Lanthanum)</option>
            </select>
          </div>
        </div>
        <div class="field-row">
          <div class="field">
            <label for="inpDoseAmt">Amount (<span id="lblDoseUnit">g</span>)</label>
            <input id="inpDoseAmt" type="number" min="0" step="10" placeholder="e.g. 100" />
          </div>
          <div class="field">
            <label for="inpDoseUnit">Unit</label>
            <select id="inpDoseUnit">
              <option value="g">g (grams)</option>
              <option value="kg">kg (kilograms)</option>
              <option value="mL">mL (millilitres)</option>
              <option value="L">L (litres)</option>
            </select>
          </div>
        </div>
      </section>

      <!-- 3. Water Temperature -->
      <section class="log-card" id="cardTemp">
        <div class="log-card-head">
          <label><input type="checkbox" id="chkTemp" /> 3. Thermometer Reading</label>
          <span class="badge type-temp">temp</span>
        </div>
        <div class="field-row">
          <div class="field">
            <label for="inpTempC">Floating Thermometer (°C)</label>
            <input id="inpTempC" type="number" min="5" max="45" step="0.5" placeholder="e.g. 31.5" />
          </div>
          <div class="field">
            <label for="inpTempPump">Pump Running?</label>
            <select id="inpTempPump">
              <option value="true">Yes (mixed bulk water)</option>
              <option value="false">No (surface stratified)</option>
            </select>
          </div>
        </div>
        <div class="field-row">
          <div class="field">
            <label for="inpTempTod">Time of Day</label>
            <select id="inpTempTod">
              <option value="morning">Morning</option>
              <option value="afternoon">Afternoon</option>
              <option value="evening">Evening</option>
            </select>
          </div>
        </div>
      </section>

      <!-- 4. Test Strip / Quick Test -->
      <section class="log-card" id="cardStrip">
        <div class="log-card-head">
          <label><input type="checkbox" id="chkStrip" /> 4. Test Strip Reading</label>
          <span class="badge type-strip">strip</span>
        </div>
        <div class="field-row">
          <div class="field">
            <label for="inpStripFc">Free Chlorine (ppm)</label>
            <input id="inpStripFc" type="number" min="0" max="20" step="0.1" placeholder="e.g. 3.0" />
          </div>
          <div class="field">
            <label for="inpStripPh">pH</label>
            <input id="inpStripPh" type="number" min="6.0" max="9.0" step="0.1" placeholder="e.g. 7.4" />
          </div>
        </div>
        <div class="field-row">
          <div class="field">
            <label for="inpStripTa">Total Alkalinity (ppm)</label>
            <input id="inpStripTa" type="number" min="0" max="300" step="5" placeholder="optional" />
          </div>
          <div class="field">
            <label for="inpStripCya">CYA (ppm)</label>
            <input id="inpStripCya" type="number" min="0" max="150" step="5" placeholder="optional" />
          </div>
        </div>
      </section>

      <!-- 5. Swim / Cover-Off Window -->
      <section class="log-card" id="cardSwim">
        <div class="log-card-head">
          <label><input type="checkbox" id="chkSwim" /> 5. Swim Load &amp; Timing Window</label>
          <span class="badge type-shop">swim</span>
        </div>
        <div class="field-row">
          <div class="field">
            <label for="inpSwimBathers">Number of Swimmers</label>
            <input id="inpSwimBathers" type="number" min="0" max="30" step="1" value="2" />
            <div class="quick-pills">
              <button type="button" class="q-pill" data-set="inpSwimBathers:1">1</button>
              <button type="button" class="q-pill" data-set="inpSwimBathers:2">2</button>
              <button type="button" class="q-pill" data-set="inpSwimBathers:4">4</button>
              <button type="button" class="q-pill" data-set="inpSwimBathers:6">6</button>
              <button type="button" class="q-pill" data-set="inpSwimBathers:8">8</button>
            </div>
          </div>
          <div class="field">
            <label for="inpSwimHrs">Duration (hr)</label>
            <input id="inpSwimHrs" type="number" min="0" max="12" step="0.25" value="1.0" />
            <div class="quick-pills">
              <button type="button" class="q-pill" data-set="inpSwimHrs:0.5">0.5h</button>
              <button type="button" class="q-pill" data-set="inpSwimHrs:1">1h</button>
              <button type="button" class="q-pill" data-set="inpSwimHrs:1.5">1.5h</button>
              <button type="button" class="q-pill" data-set="inpSwimHrs:2">2h</button>
            </div>
          </div>
        </div>
        <div class="field-row">
          <div class="field">
            <label for="inpSwimStart">Cover-Off Start (AWST)</label>
            <input id="inpSwimStart" type="time" value="16:00" />
          </div>
          <div class="field">
            <label for="inpSwimEnd">Cover-Off End (AWST)</label>
            <input id="inpSwimEnd" type="time" value="17:00" />
          </div>
        </div>
        <div class="quick-pills" style="margin-bottom:8px;">
          <button type="button" class="q-pill" data-swim-win="12:00,13:30">Midday 12:00–13:30</button>
          <button type="button" class="q-pill" data-swim-win="16:00,17:30">Afternoon 16:00–17:30</button>
          <button type="button" class="q-pill" data-swim-win="17:00,18:30">Evening 17:00–18:30</button>
        </div>
        <div id="swimImpactHint" style="font-size:0.76rem;color:#0369a1;font-weight:600;"></div>
      </section>
    </div>

    <section class="action-bar">
      <div class="action-btns">
        <button class="btn-primary" id="submitModelBtn" type="button">Submit &amp; Run Model Now</button>
        <button class="btn-secondary" id="copyJsonBtn" type="button">Copy JSON</button>
        <button class="btn-secondary" id="downloadJsonBtn" type="button">Download .json</button>
      </div>
      <div style="font-size:0.78rem;color:#64748b;" id="selectedCountLbl">Select one or more sections above</div>
    </section>

    <div id="submitStatusBox" class="status-box"></div>

    <details style="margin-top:8px;">
      <summary style="cursor:pointer;font-size:0.8rem;color:#475569;font-weight:600;">Preview JSON Payload</summary>
      <pre class="json-preview" id="jsonPreviewBox">[]</pre>
    </details>
  </div>

  <footer>
    Generated by <strong>pool_chemist</strong> • Booragoon, WA (6154) • Official BOM Perth Forecast + Open-Meteo
  </footer>
</div>

<script>
const DATA = __POOL_DASHBOARD_JSON__;

// Custom plugin: draw target-range shaded band & Today vertical reference line
const targetBandPlugin = {
  id: 'targetBandPlugin',
  beforeDatasetsDraw(chart, args, opts) {
    const { ctx, chartArea, scales } = chart;
    if (!chartArea) return;
    ctx.save();
    if (opts && opts.bandMin !== undefined && opts.bandMax !== undefined && scales.y) {
      const yTop = scales.y.getPixelForValue(opts.bandMax);
      const yBot = scales.y.getPixelForValue(opts.bandMin);
      ctx.fillStyle = opts.bandColor || 'rgba(34, 197, 94, 0.13)';
      ctx.fillRect(chartArea.left, yTop, chartArea.right - chartArea.left, yBot - yTop);
    }
    if (opts && opts.idealLine !== undefined && scales.y) {
      const yIdeal = scales.y.getPixelForValue(opts.idealLine);
      ctx.strokeStyle = '#15803d';
      ctx.lineWidth = 1.4;
      ctx.setLineDash([4, 4]);
      ctx.beginPath();
      ctx.moveTo(chartArea.left, yIdeal);
      ctx.lineTo(chartArea.right, yIdeal);
      ctx.stroke();
      ctx.setLineDash([]);
    }
    if (opts && opts.todayIndex !== undefined && scales.x) {
      const xToday = scales.x.getPixelForValue(opts.todayIndex);
      ctx.strokeStyle = '#64748b';
      ctx.lineWidth = 1.3;
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(xToday, chartArea.top);
      ctx.lineTo(xToday, chartArea.bottom);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = '#475569';
      ctx.font = 'bold 10px sans-serif';
      ctx.fillText('Today', xToday + 4, chartArea.top + 12);
    }
    ctx.restore();
  }
};
Chart.register(targetBandPlugin);

// Render header & assumptions pills
document.getElementById('poolTitle').textContent = DATA.pool.name;
document.getElementById('poolSubtitle').textContent =
  `${Math.round(DATA.pool.volume_litres).toLocaleString()} L ${DATA.pool.surface} (${DATA.pool.length_m}m × ${DATA.pool.width_m}m = ${DATA.pool.surface_area_m2} m²) • ${DATA.sanitiser.summary}`;
document.getElementById('updatedPill').innerHTML = `<strong>Updated:</strong> ${DATA.updated_awst}`;

function renderAssumptionsPills(ops) {
  const dayCov = Number(ops.cover_on ?? 0);
  const nightCov = (ops.cover_on_night === null || ops.cover_on_night === undefined) ? dayCov : Number(ops.cover_on_night);
  let coverStr;
  if (Math.abs(dayCov - nightCov) > 0.01) {
    coverStr = `Day ${Math.round(dayCov * 100)}% / Night ${Math.round(nightCov * 100)}% (${DATA.pool.cover_label})`;
  } else {
    coverStr = dayCov >= 0.99
      ? `ON (100% • ${DATA.pool.cover_label})`
      : (dayCov <= 0.01 ? 'OFF (0%)' : `PARTIAL (${Math.round(dayCov * 100)}% • ${DATA.pool.cover_label})`);
  }
  const pills = [
    `<strong>Cover:</strong> ${coverStr}`,
    `<strong>Chlorinator:</strong> ${Math.round(ops.swc_output_pct)}%`,
    `<strong>Pump Runtime:</strong> ${Number(ops.pump_hours).toFixed(1)} hr/day`,
    `<strong>Weather:</strong> ${DATA.weather_source}`,
    `<strong>Next Shop Test:</strong> ${DATA.next_shop_test_due || 'Not set'}`
  ];
  document.getElementById('assumptionsPills').innerHTML = pills.map(p => `<div class="pill">${p}</div>`).join('');
}
renderAssumptionsPills(DATA.operations);

// Render KPI cards
function kpiStatus(val, min, max, critLow = null) {
  if (critLow !== null && val < critLow) return ['CRITICAL', 'badge-crit'];
  if (val < min) return ['LOW', 'badge-warn'];
  if (val > max) return ['HIGH', 'badge-warn'];
  return ['IN RANGE', 'badge-ok'];
}
const st = DATA.current_state;
const t = DATA.targets;
const kpis = [
  { label: 'Free Chlorine', val: `${st.free_chlorine_ppm.toFixed(2)} ppm`, target: `${t.fc[0]}–${t.fc[1]} ppm`, status: kpiStatus(st.free_chlorine_ppm, t.fc[0], t.fc[1], 1.0) },
  { label: 'pH Level', val: st.ph.toFixed(2), target: `${t.ph[0]}–${t.ph[1]}`, status: kpiStatus(st.ph, t.ph[0], t.ph[1], 7.0) },
  { label: 'Water Temp', val: `${st.water_temp_c.toFixed(1)} °C`, target: `${t.water_temp[0]}–${t.water_temp[1]} °C`, status: kpiStatus(st.water_temp_c, t.water_temp[0], t.water_temp[1]) },
  { label: 'Salt', val: `${Math.round(st.salt_ppm).toLocaleString()} ppm`, target: '3,000 ppm (1.2k–6k)', status: (st.salt_ppm >= 1200 && st.salt_ppm <= 6000) ? ['OK', 'badge-ok'] : ['CHECK', 'badge-crit'] },
  { label: 'Calcium Hardness', val: `${Math.round(st.calcium_hardness_ppm)} ppm`, target: `${t.ch[0]}–${t.ch[1]} ppm`, status: kpiStatus(st.calcium_hardness_ppm, t.ch[0], t.ch[1]) },
  { label: 'TA / CYA / Phos', val: `${Math.round(st.total_alkalinity_ppm)} / ${Math.round(st.cya_ppm)}`, target: `Phos ${st.phosphates_ppm.toFixed(3)} ppm`, status: st.phosphates_ppm <= t.phosphates[1] ? ['OK', 'badge-ok'] : ['PHOS', 'badge-info'] }
];
document.getElementById('kpiGrid').innerHTML = kpis.map(k => `
  <div class="kpi">
    <div class="kpi-label">${k.label}</div>
    <div class="kpi-val">${k.val}</div>
    <div class="kpi-target"><span>${k.target}</span><span class="badge ${k.status[1]}">${k.status[0]}</span></div>
  </div>
`).join('');

// Labels
document.getElementById('fcTargetLbl').textContent = `Target ${t.fc[0].toFixed(1)}–${t.fc[1].toFixed(1)} ppm`;
document.getElementById('phTargetLbl').textContent = `Target ${t.ph[0].toFixed(1)}–${t.ph[1].toFixed(1)}`;
document.getElementById('wtTargetLbl').textContent = `Target ${t.water_temp[0].toFixed(0)}–${t.water_temp[1].toFixed(0)} °C (30 °C ideal)`;
document.getElementById('wxSourceLbl').textContent = DATA.weather_source;

const commonOpts = {
  responsive: true,
  maintainAspectRatio: false,
  interaction: { mode: 'index', intersect: false },
  plugins: { legend: { position: 'bottom', labels: { boxWidth: 12, font: { size: 11 } } } },
  scales: { x: { grid: { display: false } } }
};

// 1. FC Chart
const fcChart = new Chart(document.getElementById('chartFc'), {
  type: 'line',
  data: {
    labels: DATA.series.labels,
    datasets: [
      { label: 'Modelled (History)', data: DATA.series.hist_fc, borderColor: '#0284c7', backgroundColor: '#0284c7', borderWidth: 2.4, pointRadius: 2.5, tension: 0.2 },
      { label: 'Predicted (7-Day)', data: [...DATA.series.pred_fc], borderColor: '#0284c7', backgroundColor: '#0284c7', borderDash: [6, 4], borderWidth: 2.4, pointRadius: 3.5, tension: 0.2 },
      { label: 'Shop Test', data: DATA.series.shop_fc, borderColor: '#1e3a8a', backgroundColor: '#1e3a8a', showLine: false, pointRadius: 6, pointBorderColor: '#fff', pointBorderWidth: 1.5 },
      { label: 'Test Strip', data: DATA.series.strip_fc, borderColor: '#ea580c', backgroundColor: '#fff', showLine: false, pointStyle: 'triangle', pointRadius: 6, pointBorderWidth: 2 }
    ]
  },
  options: {
    ...commonOpts,
    plugins: { ...commonOpts.plugins, targetBandPlugin: { bandMin: t.fc[0], bandMax: t.fc[1], todayIndex: DATA.today_index } },
    scales: { ...commonOpts.scales, y: { beginAtZero: true, title: { display: true, text: 'ppm' } } }
  }
});

// 2. pH Chart
const phChart = new Chart(document.getElementById('chartPh'), {
  type: 'line',
  data: {
    labels: DATA.series.labels,
    datasets: [
      { label: 'Modelled (History)', data: DATA.series.hist_ph, borderColor: '#7c3aed', backgroundColor: '#7c3aed', borderWidth: 2.4, pointRadius: 2.5, tension: 0.2 },
      { label: 'Predicted (7-Day)', data: [...DATA.series.pred_ph], borderColor: '#7c3aed', backgroundColor: '#7c3aed', borderDash: [6, 4], borderWidth: 2.4, pointRadius: 3.5, tension: 0.2 },
      { label: 'Shop Test', data: DATA.series.shop_ph, borderColor: '#4c1d95', backgroundColor: '#4c1d95', showLine: false, pointRadius: 6, pointBorderColor: '#fff', pointBorderWidth: 1.5 },
      { label: 'Test Strip', data: DATA.series.strip_ph, borderColor: '#ea580c', backgroundColor: '#fff', showLine: false, pointStyle: 'triangle', pointRadius: 6, pointBorderWidth: 2 }
    ]
  },
  options: {
    ...commonOpts,
    plugins: { ...commonOpts.plugins, targetBandPlugin: { bandMin: t.ph[0], bandMax: t.ph[1], todayIndex: DATA.today_index } },
    scales: { ...commonOpts.scales, y: { suggestedMin: 6.9, suggestedMax: 7.9, title: { display: true, text: 'pH' } } }
  }
});

// 3. Water Temp Chart
const tempChart = new Chart(document.getElementById('chartTemp'), {
  type: 'line',
  data: {
    labels: DATA.series.labels,
    datasets: [
      { label: 'Modelled Bulk (History)', data: DATA.series.hist_temp, borderColor: '#dc2626', backgroundColor: '#dc2626', borderWidth: 2.4, pointRadius: 2.5, tension: 0.2 },
      { label: 'Predicted Bulk (7-Day)', data: [...DATA.series.pred_temp], borderColor: '#dc2626', backgroundColor: '#dc2626', borderDash: [6, 4], borderWidth: 2.4, pointRadius: 3.5, tension: 0.2 },
      { label: 'Est. Bulk Reading', data: DATA.series.bulk_temp, borderColor: '#0d9488', backgroundColor: '#0d9488', showLine: false, pointRadius: 6, pointBorderColor: '#fff', pointBorderWidth: 1.5 },
      { label: 'Raw Surface (100mm)', data: DATA.series.raw_surface_temp, borderColor: '#f59e0b', backgroundColor: '#fff', showLine: false, pointStyle: 'rectRot', pointRadius: 6, pointBorderWidth: 2 },
      { label: 'Shop Temp', data: DATA.series.shop_temp, borderColor: '#991b1b', backgroundColor: '#991b1b', showLine: false, pointRadius: 5.5 }
    ]
  },
  options: {
    ...commonOpts,
    plugins: { ...commonOpts.plugins, targetBandPlugin: { bandMin: t.water_temp[0], bandMax: t.water_temp[1], idealLine: 30.0, todayIndex: DATA.today_index } },
    scales: { ...commonOpts.scales, y: { suggestedMin: 18, suggestedMax: 35, title: { display: true, text: '°C' } } }
  }
});

// 4. Weather & Evaporation Chart
const wxChart = new Chart(document.getElementById('chartWx'), {
  type: 'line',
  data: {
    labels: DATA.series.labels,
    datasets: [
      { label: 'Max UV Index', data: DATA.series.uv_max, borderColor: '#f97316', backgroundColor: '#f97316', yAxisID: 'y', borderWidth: 2.2, pointRadius: 3.5, tension: 0.2 },
      { label: 'Max Air Temp (°C)', data: DATA.series.temp_max, borderColor: '#e11d48', backgroundColor: '#e11d48', borderDash: [4, 3], yAxisID: 'y1', borderWidth: 2.0, pointRadius: 3, tension: 0.2 },
      { label: 'Evaporation (L/day)', data: [...DATA.series.evap_litres], type: 'bar', backgroundColor: 'rgba(56, 189, 248, 0.35)', borderColor: '#0284c7', borderWidth: 1, yAxisID: 'y2' }
    ]
  },
  options: {
    ...commonOpts,
    plugins: { ...commonOpts.plugins, targetBandPlugin: { todayIndex: DATA.today_index } },
    scales: {
      x: { grid: { display: false } },
      y: { position: 'left', beginAtZero: true, suggestedMax: 16, title: { display: true, text: 'UV Index' } },
      y1: { position: 'right', suggestedMin: 15, suggestedMax: 42, grid: { drawOnChartArea: false }, title: { display: true, text: '°C' } },
      y2: { display: false, beginAtZero: true, suggestedMax: 250 }
    }
  }
});

// Render Alerts & Recommendations
const sevMap = { critical: 'badge-crit', warning: 'badge-warn', info: 'badge-info' };
document.getElementById('alertCount').textContent = `${DATA.alerts.length} active`;
document.getElementById('alertsList').innerHTML = DATA.alerts.length
  ? DATA.alerts.map(a => `
      <div class="list-item">
        <span class="badge ${sevMap[a.severity] || 'badge-info'}">${a.severity.toUpperCase()}</span>
        <div>${a.message}</div>
      </div>`).join('')
  : '<div class="item-sub">All parameters projected within target range.</div>';

const prioMap = { high: 'badge-crit', medium: 'badge-warn', low: 'badge-info' };
document.getElementById('recCount').textContent = `${DATA.recommendations.length} actions`;
document.getElementById('recsList').innerHTML = DATA.recommendations.map(r => `
  <div class="list-item">
    <span class="badge ${prioMap[r.priority] || 'badge-info'}">${r.priority.toUpperCase()}</span>
    <div>
      <div><strong>${r.action}</strong></div>
      <div class="item-sub">${r.rationale}</div>
    </div>
  </div>`).join('');

// Render 7-Day Forecast Table
function renderTable(rows) {
  document.getElementById('tableSub').textContent = `Surface area ${DATA.pool.surface_area_m2} m² • Target ${t.water_temp[0]}–${t.water_temp[1]} °C`;
  document.getElementById('forecastTbody').innerHTML = rows.map(d => `
    <tr>
      <td><strong>${d.date}</strong></td>
      <td>${d.weather.uv_index_max.toFixed(1)}</td>
      <td>${d.weather.temp_min_c.toFixed(0)}° / ${d.weather.temp_max_c.toFixed(0)}°C</td>
      <td><strong>${d.state.water_temp_c.toFixed(1)} °C</strong></td>
      <td>${d.breakdown.evaporation_litres.toFixed(1)} L</td>
      <td><strong>${d.state.free_chlorine_ppm.toFixed(2)}</strong></td>
      <td>${d.state.ph.toFixed(2)}</td>
      <td>${Math.round(d.state.salt_ppm).toLocaleString()}</td>
      <td title="${(d.cover_advice_reason || '').replace(/"/g, '&quot;')}"><span class="badge advice-${d.cover_advice}">${d.cover_advice.replace(/_/g, ' ')}</span></td>
      <td style="font-size:0.75rem;color:#64748b;">${d.out_of_range_flags.length ? d.out_of_range_flags.join(', ') : 'OK'}</td>
    </tr>`).join('');
}
renderTable(DATA.forecast);

// Interactive What-If Simulator (mirrors chemistry.py physics in-browser)
const simSwc = document.getElementById('simSwc');
const simPump = document.getElementById('simPump');
const simCover = document.getElementById('simCover');
const simCoverNight = document.getElementById('simCoverNight');

function syncControlsToDefaults() {
  simSwc.value = DATA.operations.swc_output_pct;
  simPump.value = DATA.operations.pump_hours;
  simCover.value = Math.round(DATA.operations.cover_on * 100);
  const nightDef = (DATA.operations.cover_on_night === null || DATA.operations.cover_on_night === undefined)
    ? DATA.operations.cover_on : DATA.operations.cover_on_night;
  simCoverNight.value = Math.round(nightDef * 100);
  updateControlLabels();
}
function updateControlLabels() {
  document.getElementById('lblSwc').textContent = `${simSwc.value}%`;
  document.getElementById('lblPump').textContent = `${Number(simPump.value).toFixed(1)} hr/day`;
  document.getElementById('lblCover').textContent = `${simCover.value}%`;
  document.getElementById('lblCoverNight').textContent = `${simCoverNight.value}%`;
}

function runWhatIf() {
  updateControlLabels();
  const swcPct = Number(simSwc.value);
  const pumpHrs = Number(simPump.value);
  const dayCov = Number(simCover.value) / 100.0;
  const nightCov = Number(simCoverNight.value) / 100.0;

  renderAssumptionsPills({
    ...DATA.operations,
    swc_output_pct: swcPct,
    pump_hours: pumpHrs,
    cover_on: dayCov,
    cover_on_night: nightCov
  });

  const p = DATA.model_params;
  const cal = DATA.calibration;
  const san = DATA.sanitiser;
  const volL = DATA.pool.volume_litres;
  const isSla = DATA.pool.cover_type === 'energyguard_sla';
  const evapRed = isSla ? p.energyguard_sla_evap_reduction : p.cover_evap_reduction;
  const uvRed = isSla ? p.energyguard_sla_uv_reduction : p.cover_uv_reduction;

  let fc = st.free_chlorine_ppm;
  let ph = st.ph;
  let ta = st.total_alkalinity_ppm;
  let cya = st.cya_ppm;
  let salt = st.salt_ppm;
  let phos = st.phosphates_ppm;
  let wt = st.water_temp_c;

  const newPredFc = [...DATA.series.pred_fc];
  const newPredPh = [...DATA.series.pred_ph];
  const newPredTemp = [...DATA.series.pred_temp];
  const newEvap = [...DATA.series.evap_litres];
  const simRows = [];

  DATA.forecast.forEach((entry, i) => {
    const w = entry.weather;
    const idx = DATA.today_index + 1 + i;

    // Temp (daytime SLA solar gain uses dayCov; overnight heat loss uses nightCov)
    const uvNorm = Math.min(1.0, Math.max(0.0, w.uv_index_max / 12.0));
    const solarGain = (0.35 + (p.energyguard_sla_max_solar_gain_c - 0.35) * uvNorm) * dayCov * cal.thermal_gain_multiplier;
    const nightGrad = Math.max(0.0, wt - w.temp_min_c);
    const nightLoss = p.overnight_heat_loss_coeff * (nightGrad + 2.0) * (1.0 - p.energyguard_sla_overnight_loss_reduction * nightCov);
    const meanAir = 0.5 * (w.temp_max_c + w.temp_min_c);
    wt = Math.min(38.0, Math.max(8.0, wt + 0.12 * (meanAir - wt) + solarGain - nightLoss));

    // Evap (65% daytime / 35% overnight split)
    const evapOpen = Math.max(0.5, p.base_evap_mm_per_day_at_25c + p.evap_temp_slope_mm_per_c * (w.temp_max_c - 25.0));
    const effEvapCov = 0.65 * dayCov + 0.35 * nightCov;
    const evapMm = evapOpen * (1.0 - evapRed * effEvapCov);
    const evapL = evapMm * DATA.pool.surface_area_m2;

    // Dilution
    const depthMm = 1400.0;
    const rainDil = w.rainfall_mm > 0 ? w.rainfall_mm / (depthMm + w.rainfall_mm) : 0.0;
    const ret = 1.0 - Math.min(0.25, rainDil + p.daily_splash_dilution_fraction);
    salt *= ret; cya *= ret; ta *= ret; phos *= ret;

    // SWC generation
    let salFactor = 1.0;
    if (salt < san.min_salt || salt > san.max_salt) salFactor = 0.0;
    else if (salt < san.rec_salt) salFactor = san.low_salt_frac + ((salt - san.min_salt) / (san.rec_salt - san.min_salt)) * (1.0 - san.low_salt_frac);
    const cl2G = san.rated_g_per_hr * salFactor * (swcPct / 100.0) * pumpHrs;
    const fcGen = cl2G / (volL / 1000.0);

    // UV (daytime only -> dayCov) & thermal/organic demand
    const cyaShield = 1.0 / (1.0 + p.cya_shield_factor * Math.max(0.0, cya));
    const kUv = p.base_uv_decay_per_uv_index * w.uv_index_max * cyaShield * (1.0 - uvRed * dayCov) * cal.uv_decay_multiplier;
    const tempFactor = Math.pow(p.thermal_q10, (wt - 20.0) / 10.0);
    const demand = (p.base_organic_demand_ppm_per_day * tempFactor + p.phosphate_demand_ppm_per_ppm * Math.max(0.0, phos - t.phosphates[1])) * cal.thermal_demand_multiplier;
    const fcStart = fc * ret;
    const netSrc = fcGen - demand;
    fc = kUv > 1e-6 ? Math.max(0.0, fcStart * Math.exp(-kUv) + (netSrc / kUv) * (1.0 - Math.exp(-kUv))) : Math.max(0.0, fcStart + netSrc);

    // pH (CO2 outgassing averaged across day & night cover)
    const taBuf = 100.0 / Math.max(40.0, ta);
    const phSwc = (cl2G / 100.0) * p.ph_rise_per_100g_cl2 * taBuf * cal.ph_drift_multiplier;
    const co2Drive = Math.max(0.25, (8.2 - ph) / 0.8) * (ta / 100.0);
    const avgCov = 0.5 * (dayCov + nightCov);
    const phCo2 = p.base_co2_ph_rise_per_day * co2Drive * (1.0 - p.cover_outgassing_reduction * avgCov) * cal.ph_drift_multiplier;
    ph = Math.min(9.0, Math.max(6.0, ph + phSwc + phCo2));

    newPredFc[idx] = Number(fc.toFixed(2));
    newPredPh[idx] = Number(ph.toFixed(2));
    newPredTemp[idx] = Number(wt.toFixed(1));
    newEvap[idx] = Number(evapL.toFixed(1));

    const flags = [];
    if (fc < t.fc[0]) flags.push('FC_LOW'); else if (fc > t.fc[1]) flags.push('FC_HIGH');
    if (ph < t.ph[0]) flags.push('PH_LOW'); else if (ph > t.ph[1]) flags.push('PH_HIGH');

    let advice = 'ON';
    if (wt > t.vent_temp) advice = (w.uv_index_max >= 7.0 || evapOpen * DATA.pool.surface_area_m2 >= 120) ? 'ON_DAY_OFF_NIGHT' : 'OFF';
    else if (wt >= t.water_temp[1] && (w.temp_max_c >= 30 || w.uv_index_max >= 10)) advice = 'ON_DAY_OFF_NIGHT';

    simRows.push({
      ...entry,
      state: { ...entry.state, free_chlorine_ppm: Number(fc.toFixed(2)), ph: Number(ph.toFixed(2)), water_temp_c: Number(wt.toFixed(1)), salt_ppm: Math.round(salt) },
      breakdown: { ...entry.breakdown, evaporation_litres: Number(evapL.toFixed(1)) },
      cover_advice: advice,
      out_of_range_flags: flags
    });
  });

  fcChart.data.datasets[1].data = newPredFc;
  phChart.data.datasets[1].data = newPredPh;
  tempChart.data.datasets[1].data = newPredTemp;
  wxChart.data.datasets[2].data = newEvap;
  fcChart.update('none');
  phChart.update('none');
  tempChart.update('none');
  wxChart.update('none');
  renderTable(simRows);
}

syncControlsToDefaults();
[simSwc, simPump, simCover, simCoverNight].forEach(el => el.addEventListener('input', runWhatIf));
document.getElementById('presetDayOnNightOffBtn').addEventListener('click', () => {
  simCover.value = 100;
  simCoverNight.value = 0;
  runWhatIf();
});
document.getElementById('resetSimBtn').addEventListener('click', () => {
  syncControlsToDefaults();
  renderAssumptionsPills(DATA.operations);
  fcChart.data.datasets[1].data = [...DATA.series.pred_fc];
  phChart.data.datasets[1].data = [...DATA.series.pred_ph];
  tempChart.data.datasets[1].data = [...DATA.series.pred_temp];
  wxChart.data.datasets[2].data = [...DATA.series.evap_litres];
  fcChart.update('none'); phChart.update('none'); tempChart.update('none'); wxChart.update('none');
  renderTable(DATA.forecast);
});

// ==================== TAB SWITCHING & HISTORY DASHBOARD ====================
let historyRendered = false;
function activateTab(tabName) {
  document.querySelectorAll('.tab-btn').forEach(b => b.classList.toggle('active', b.dataset.tab === tabName));
  document.getElementById('tabForecast').classList.toggle('active', tabName === 'forecast');
  document.getElementById('tabHistory').classList.toggle('active', tabName === 'history');
  document.getElementById('tabLog').classList.toggle('active', tabName === 'log');
  if (tabName === 'history') {
    if (!historyRendered) {
      renderHistoryDashboard();
      historyRendered = true;
    }
    if (window.location.hash !== '#history') history.replaceState(null, '', '#history');
  } else if (tabName === 'log') {
    if (window.location.hash !== '#log') history.replaceState(null, '', '#log');
  } else {
    if (window.location.hash === '#history' || window.location.hash === '#log') history.replaceState(null, '', '#forecast');
  }
}
document.querySelectorAll('.tab-btn').forEach(b => b.addEventListener('click', () => activateTab(b.dataset.tab)));

function renderHistoryDashboard() {
  const H = DATA.history;
  const shop = H.shop_tests || [];
  const strips = H.strip_tests || [];
  const temps = H.temp_readings || [];
  const doses = H.dose_events || [];
  const totals = H.chemical_totals || [];

  // 1. Historical KPI Summary Strip
  const latestShop = shop.length ? shop[shop.length - 1].date : 'None';
  const latestStrip = strips.length ? strips[strips.length - 1].date : 'None';
  const avgBulk = temps.length
    ? (temps.reduce((a, b) => a + b.estimated_bulk_temp_c, 0) / temps.length).toFixed(1) + ' °C'
    : 'n/a';
  const histKpis = [
    { label: 'Shop Tests', val: String(shop.length), sub: `Latest: ${latestShop}`, badge: ['SHOP', 'type-shop'] },
    { label: 'Test Strips', val: String(strips.length), sub: `Latest: ${latestStrip}`, badge: ['STRIP', 'type-strip'] },
    { label: 'Chemical Doses', val: String(doses.length), sub: `${totals.length} product(s)`, badge: ['DOSE', 'type-dose'] },
    { label: 'Temp Readings', val: String(temps.length), sub: `Avg Bulk: ${avgBulk}`, badge: ['TEMP', 'type-temp'] },
    { label: 'Thermal Demand', val: `${Number(DATA.calibration.thermal_demand_multiplier).toFixed(2)}×`, sub: `UV ${Number(DATA.calibration.uv_decay_multiplier).toFixed(2)}× • Gain ${Number(DATA.calibration.thermal_gain_multiplier).toFixed(2)}×`, badge: ['CAL', 'type-cal'] }
  ];
  document.getElementById('histKpiGrid').innerHTML = histKpis.map(k => `
    <div class="kpi">
      <div class="kpi-label">${k.label}</div>
      <div class="kpi-val">${k.val}</div>
      <div class="kpi-target"><span>${k.sub}</span><span class="badge ${k.badge[1]}">${k.badge[0]}</span></div>
    </div>`).join('');

  // Helper: collect sorted unique ISO dates from arrays
  const uniqDates = (...arrs) => Array.from(new Set(arrs.flat().map(x => x.date))).sort();

  // 2. Chart 1: All-Time FC & pH Readings
  const chemDates = uniqDates(shop, strips);
  const byDate = (arr, field) => {
    const m = {};
    arr.forEach(x => { if (x[field] !== null && x[field] !== undefined) m[x.date] = x[field]; });
    return chemDates.map(d => (d in m ? m[d] : null));
  };
  new Chart(document.getElementById('chartHistChem'), {
    type: 'line',
    data: {
      labels: chemDates,
      datasets: [
        { label: 'Shop FC (ppm)', data: byDate(shop, 'free_chlorine_ppm'), borderColor: '#0284c7', backgroundColor: '#0284c7', yAxisID: 'y', pointRadius: 6, spanGaps: true, borderWidth: 2 },
        { label: 'Strip FC (ppm)', data: byDate(strips, 'free_chlorine_ppm'), borderColor: '#f97316', backgroundColor: '#fff', yAxisID: 'y', pointStyle: 'triangle', pointRadius: 6.5, pointBorderWidth: 2, spanGaps: true, borderDash: [4, 3] },
        { label: 'Shop pH', data: byDate(shop, 'ph'), borderColor: '#7c3aed', backgroundColor: '#7c3aed', yAxisID: 'y1', pointRadius: 5.5, spanGaps: true, borderWidth: 2 },
        { label: 'Strip pH', data: byDate(strips, 'ph'), borderColor: '#a855f7', backgroundColor: '#fff', yAxisID: 'y1', pointStyle: 'triangle', pointRadius: 6, pointBorderWidth: 2, spanGaps: true, borderDash: [4, 3] }
      ]
    },
    options: {
      ...commonOpts,
      scales: {
        x: { grid: { display: false } },
        y: { position: 'left', beginAtZero: true, suggestedMax: 5, title: { display: true, text: 'FC (ppm)' } },
        y1: { position: 'right', suggestedMin: 6.8, suggestedMax: 8.0, grid: { drawOnChartArea: false }, title: { display: true, text: 'pH' } }
      }
    }
  });

  // 3. Chart 2: Chemical Dosage Over Time (Stacked Bar)
  const doseDates = uniqDates(doses);
  const chemKeys = Array.from(new Set(doses.map(d => d.chemical)));
  const palette = ['#0284c7', '#16a34a', '#d97706', '#7c3aed', '#dc2626', '#0d9488', '#db2777'];
  const doseDatasets = chemKeys.map((key, idx) => {
    const sample = doses.find(d => d.chemical === key);
    const shortLbl = `${key.replace(/_/g, ' ')} (${sample ? sample.unit : ''})`;
    const sumMap = {};
    doses.filter(d => d.chemical === key).forEach(d => {
      let amt = Number(d.amount);
      if ((d.unit || '').toLowerCase() === 'kg' || (d.unit || '').toLowerCase() === 'l') amt *= 1000;
      sumMap[d.date] = (sumMap[d.date] || 0) + amt;
    });
    return {
      label: shortLbl,
      data: doseDates.map(dt => sumMap[dt] || 0),
      backgroundColor: palette[idx % palette.length],
      borderRadius: 4
    };
  });
  new Chart(document.getElementById('chartHistDoses'), {
    type: 'bar',
    data: { labels: doseDates.length ? doseDates : ['No doses logged'], datasets: doseDatasets.length ? doseDatasets : [{ label: 'None', data: [0], backgroundColor: '#cbd5e1' }] },
    options: {
      ...commonOpts,
      scales: {
        x: { stacked: true, grid: { display: false } },
        y: { stacked: true, beginAtZero: true, title: { display: true, text: 'Amount (mL or g)' } }
      }
    }
  });

  // 4. Chart 3: Water Temperature History (Bulk vs Raw 100mm Surface)
  const tempDates = uniqDates(shop.filter(s => s.water_temp_c !== null), temps);
  const mapLast = (arr, field) => {
    const m = {};
    arr.forEach(x => { if (x[field] !== null && x[field] !== undefined) m[x.date] = x[field]; });
    return tempDates.map(d => (d in m ? m[d] : null));
  };
  new Chart(document.getElementById('chartHistTemp'), {
    type: 'line',
    data: {
      labels: tempDates,
      datasets: [
        { label: 'Est. Bulk Temp (°C)', data: mapLast(temps, 'estimated_bulk_temp_c'), borderColor: '#0d9488', backgroundColor: '#0d9488', borderWidth: 2.4, pointRadius: 6, spanGaps: true },
        { label: 'Raw Surface 100mm (°C)', data: mapLast(temps, 'raw_surface_reading_c'), borderColor: '#f59e0b', backgroundColor: '#fff', borderDash: [4, 3], pointStyle: 'rectRot', pointRadius: 6, pointBorderWidth: 2, spanGaps: true },
        { label: 'Shop Temp (°C)', data: mapLast(shop, 'water_temp_c'), borderColor: '#991b1b', backgroundColor: '#991b1b', showLine: false, pointRadius: 6 }
      ]
    },
    options: {
      ...commonOpts,
      plugins: { ...commonOpts.plugins, targetBandPlugin: { bandMin: t.water_temp[0], bandMax: t.water_temp[1], idealLine: 30.0 } },
      scales: { x: { grid: { display: false } }, y: { suggestedMin: 18, suggestedMax: 36, title: { display: true, text: '°C' } } }
    }
  });

  // 5. Chart 4: Balance & Minerals History (Salt, CH, TA, CYA)
  const balDates = uniqDates(shop, strips);
  new Chart(document.getElementById('chartHistBalance'), {
    type: 'line',
    data: {
      labels: balDates,
      datasets: [
        { label: 'Salt (ppm)', data: byDate(shop, 'salt_ppm'), borderColor: '#0284c7', backgroundColor: '#0284c7', yAxisID: 'y1', pointRadius: 6, spanGaps: true },
        { label: 'Calcium Hardness (ppm)', data: byDate(shop, 'calcium_hardness_ppm'), borderColor: '#16a34a', backgroundColor: '#16a34a', yAxisID: 'y', pointRadius: 5.5, spanGaps: true },
        { label: 'Total Alkalinity (ppm)', data: balDates.map(d => { const sh = shop.find(x => x.date === d); const stp = strips.find(x => x.date === d && x.total_alkalinity_ppm != null); return sh ? sh.total_alkalinity_ppm : (stp ? stp.total_alkalinity_ppm : null); }), borderColor: '#7c3aed', backgroundColor: '#7c3aed', yAxisID: 'y', pointRadius: 5, spanGaps: true },
        { label: 'CYA Stabiliser (ppm)', data: byDate(shop, 'cya_ppm'), borderColor: '#d97706', backgroundColor: '#d97706', yAxisID: 'y', pointRadius: 5, spanGaps: true }
      ]
    },
    options: {
      ...commonOpts,
      scales: {
        x: { grid: { display: false } },
        y: { position: 'left', beginAtZero: true, suggestedMax: 300, title: { display: true, text: 'CH / TA / CYA (ppm)' } },
        y1: { position: 'right', suggestedMin: 2000, suggestedMax: 4500, grid: { drawOnChartArea: false }, title: { display: true, text: 'Salt (ppm)' } }
      }
    }
  });

  // 6. Cumulative Chemical Totals
  document.getElementById('chemTotalsCount').textContent = `${doses.length} total additions`;
  document.getElementById('chemTotalsList').innerHTML = totals.length
    ? totals.map(c => `
        <div class="list-item">
          <span class="badge type-dose">${c.count}×</span>
          <div>
            <div><strong>${c.label}</strong> — ${Number(c.total_amount).toLocaleString()} ${c.unit}</div>
            <div class="item-sub">Key: ${c.chemical}</div>
          </div>
        </div>`).join('')
    : '<div class="item-sub">No chemical doses logged yet.</div>';

  // 7. Calibration Multipliers & Recent Notes
  const cal = DATA.calibration;
  document.getElementById('calLastLbl').textContent = cal.last_calibrated ? `Last calibrated: ${cal.last_calibrated}` : 'Baseline';
  const calNotes = (cal.notes || []).slice(-6).reverse();
  document.getElementById('calMultipliersList').innerHTML = `
    <div class="list-item">
      <span class="badge type-cal">MULT</span>
      <div>
        <div><strong>UV Decay:</strong> ${Number(cal.uv_decay_multiplier).toFixed(3)}× &nbsp;|&nbsp; <strong>Thermal Demand:</strong> ${Number(cal.thermal_demand_multiplier).toFixed(3)}× &nbsp;|&nbsp; <strong>pH Drift:</strong> ${Number(cal.ph_drift_multiplier).toFixed(3)}× &nbsp;|&nbsp; <strong>SLA Heat Gain:</strong> ${Number(cal.thermal_gain_multiplier).toFixed(3)}×</div>
        <div class="item-sub">Automatically nudged from shop tests, weekly strips, and thermometer logs.</div>
      </div>
    </div>` + calNotes.map(n => `<div class="list-item"><span class="badge badge-info">LOG</span><div class="item-sub" style="margin:0;color:var(--text);">${n}</div></div>`).join('');

  // 8. Unified Chronological Event Log (Newest First)
  const unified = [];
  shop.forEach(s => unified.push({
    date: s.date, kind: 'shop', badge: 'SHOP TEST', cls: 'type-shop',
    summary: `FC ${s.free_chlorine_ppm} | pH ${s.ph} | TA ${s.total_alkalinity_ppm} | Salt ${Math.round(s.salt_ppm)}`,
    details: `CYA ${s.cya_ppm} | CH ${s.calcium_hardness_ppm ?? '-'} | Phos ${s.phosphates_ppm ?? '-'} | Temp ${s.water_temp_c ?? '-'}°C`,
    notes: `${s.source}${s.notes ? ' — ' + s.notes : ''}`
  }));
  strips.forEach(s => unified.push({
    date: s.date, kind: 'strip', badge: 'TEST STRIP', cls: 'type-strip',
    summary: `FC ${s.free_chlorine_ppm ?? '-'} | pH ${s.ph ?? '-'} | TA ${s.total_alkalinity_ppm ?? '-'}`,
    details: `CYA ${s.cya_ppm ?? '-'} | TH ${s.total_hardness_ppm ?? '-'}${s.water_temp_c != null ? ' | Temp ' + s.water_temp_c + '°C' : ''}`,
    notes: s.notes || ''
  }));
  doses.forEach(d => unified.push({
    date: d.date, kind: 'dose', badge: 'DOSE', cls: 'type-dose',
    summary: `${Number(d.amount).toLocaleString()} ${d.unit} ${d.label}`,
    details: d.chemical,
    notes: d.notes || ''
  }));
  temps.forEach(tm => unified.push({
    date: tm.date, kind: 'temp', badge: 'TEMP', cls: 'type-temp',
    summary: `Bulk ${tm.estimated_bulk_temp_c.toFixed(1)} °C (raw ${tm.raw_surface_reading_c.toFixed(1)} °C)`,
    details: `Offset -${tm.stratification_offset_applied_c.toFixed(1)} °C | Pump ${tm.pump_running ? 'ON' : 'OFF'} | Cover ${Math.round(tm.cover_on * 100)}%`,
    notes: tm.notes || ''
  }));
  unified.sort((a, b) => b.date.localeCompare(a.date));

  function renderLogTable(filter) {
    const rows = filter === 'all' ? unified : unified.filter(r => r.kind === filter);
    document.getElementById('logCountLbl').textContent = `${rows.length} entries`;
    document.getElementById('historyLogTbody').innerHTML = rows.length
      ? rows.map(r => `
          <tr>
            <td><strong>${r.date}</strong></td>
            <td><span class="badge ${r.cls}">${r.badge}</span></td>
            <td><strong>${r.summary}</strong></td>
            <td style="color:#475569;">${r.details}</td>
            <td style="white-space:normal;max-width:320px;color:#64748b;">${r.notes}</td>
          </tr>`).join('')
      : '<tr><td colspan="5" style="color:#64748b;">No entries for this filter yet.</td></tr>';
  }
  renderLogTable('all');
  document.querySelectorAll('#logFilterBar .filter-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('#logFilterBar .filter-btn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      renderLogTable(btn.dataset.filter);
    });
  });
}

// ==================== LOG & UPDATE MODEL CONTROLLER ====================
(function initLogController() {
  const PAT_KEY = 'pool_chemist_gh_pat';
  const REPO_KEY = 'pool_chemist_gh_repo';
  const WORKFLOW_FILE = 'pool_sync.yml';

  // Populate current Perth AWST date & time
  function getAwstParts() {
    const now = new Date();
    const dateFmt = new Intl.DateTimeFormat('en-CA', { timeZone: 'Australia/Perth', year: 'numeric', month: '2-digit', day: '2-digit' });
    const timeFmt = new Intl.DateTimeFormat('en-GB', { timeZone: 'Australia/Perth', hour: '2-digit', minute: '2-digit', hour12: false });
    const dateStr = dateFmt.format(now);
    const timeStr = timeFmt.format(now);
    const hour = parseInt(timeStr.split(':')[0], 10);
    const tod = hour < 12 ? 'morning' : (hour < 17 ? 'afternoon' : 'evening');
    return { dateStr, timeStr, tod };
  }

  const awst = getAwstParts();
  const logDateEl = document.getElementById('logDate');
  const logTimeEl = document.getElementById('logTime');
  const logNotesEl = document.getElementById('logNotes');
  logDateEl.value = awst.dateStr;
  logTimeEl.value = awst.timeStr;
  document.getElementById('logAwstNow').textContent = `Auto-filled: ${awst.dateStr} ${awst.timeStr} AWST`;
  document.getElementById('inpTempTod').value = awst.tod;

  // Pre-fill Ops card with current saved model operations
  document.getElementById('inpSwc').value = Math.round(DATA.operations.swc_output_pct);
  document.getElementById('inpPump').value = Number(DATA.operations.pump_hours);
  document.getElementById('inpCover').value = Math.round(DATA.operations.cover_on * 100);
  const nightDefOps = (DATA.operations.cover_on_night === null || DATA.operations.cover_on_night === undefined)
    ? DATA.operations.cover_on : DATA.operations.cover_on_night;
  document.getElementById('inpCoverNight').value = Math.round(nightDefOps * 100);
  document.getElementById('inpAcidDoser').value = Math.round(DATA.operations.auto_acid_doser_ml || 0);

  // Sync unit when chemical changes
  const inpChem = document.getElementById('inpChem');
  const inpDoseUnit = document.getElementById('inpDoseUnit');
  const lblDoseUnit = document.getElementById('lblDoseUnit');
  inpChem.addEventListener('change', () => {
    const opt = inpChem.options[inpChem.selectedIndex];
    const u = opt.dataset.unit || 'g';
    inpDoseUnit.value = u;
    lblDoseUnit.textContent = u;
    refreshPreview();
  });
  inpDoseUnit.addEventListener('change', () => {
    lblDoseUnit.textContent = inpDoseUnit.value;
    refreshPreview();
  });

  // Card enable/disable styling + auto-check when editing fields inside a card
  const cardMap = [
    { chk: 'chkOps', card: 'cardOps' },
    { chk: 'chkDose', card: 'cardDose' },
    { chk: 'chkTemp', card: 'cardTemp' },
    { chk: 'chkStrip', card: 'cardStrip' },
    { chk: 'chkSwim', card: 'cardSwim' }
  ];
  cardMap.forEach(({ chk, card }) => {
    const chkEl = document.getElementById(chk);
    const cardEl = document.getElementById(card);
    const syncCls = () => {
      cardEl.classList.toggle('enabled', chkEl.checked);
      refreshPreview();
    };
    chkEl.addEventListener('change', syncCls);
    cardEl.querySelectorAll('input:not([type="checkbox"]), select').forEach(el => {
      el.addEventListener('input', () => {
        if (!chkEl.checked) { chkEl.checked = true; }
        syncCls();
      });
      el.addEventListener('change', () => {
        if (!chkEl.checked) { chkEl.checked = true; }
        syncCls();
      });
    });
  });

  // Quick-pill buttons
  document.querySelectorAll('.q-pill[data-set]').forEach(btn => {
    btn.addEventListener('click', () => {
      const [id, val] = btn.dataset.set.split(':');
      const target = document.getElementById(id);
      if (target) {
        target.value = val;
        target.dispatchEvent(new Event('input', { bubbles: true }));
      }
    });
  });

  // Ops Day/Night cover preset pills
  function setOpsCoverPreset(dayVal, nightVal) {
    document.getElementById('inpCover').value = dayVal;
    document.getElementById('inpCoverNight').value = nightVal;
    const chkOps = document.getElementById('chkOps');
    if (!chkOps.checked) {
      chkOps.checked = true;
      document.getElementById('cardOps').classList.add('enabled');
    }
    refreshPreview();
  }
  document.getElementById('opsPresetDayOnNightOff').addEventListener('click', () => setOpsCoverPreset(100, 0));
  document.getElementById('opsPresetBothOn').addEventListener('click', () => setOpsCoverPreset(100, 100));
  document.getElementById('opsPresetBothOff').addEventListener('click', () => setOpsCoverPreset(0, 0));

  // Swim start/end time pickers -> auto-compute duration (hr) & live FC impact hint
  const inpSwimStart = document.getElementById('inpSwimStart');
  const inpSwimEnd = document.getElementById('inpSwimEnd');
  const inpSwimHrs = document.getElementById('inpSwimHrs');
  const inpSwimBathers = document.getElementById('inpSwimBathers');
  const swimImpactHint = document.getElementById('swimImpactHint');

  function syncSwimDurationFromWindow() {
    const s = inpSwimStart.value;
    const e = inpSwimEnd.value;
    if (s && e) {
      const [sh, sm] = s.split(':').map(Number);
      const [eh, em] = e.split(':').map(Number);
      const diffMins = (eh * 60 + em) - (sh * 60 + sm);
      if (diffMins > 0) {
        inpSwimHrs.value = Number((diffMins / 60).toFixed(2));
      }
    }
    updateSwimHint();
  }

  function updateSwimHint() {
    const b = Math.max(0, Number(inpSwimBathers.value || 0));
    const h = Math.max(0, Number(inpSwimHrs.value || 0));
    const bh = b * h;
    const fcEst = (bh * 0.25).toFixed(2);
    const winStr = (inpSwimStart.value && inpSwimEnd.value) ? ` • ${inpSwimStart.value}–${inpSwimEnd.value}` : '';
    swimImpactHint.textContent = `${b} swimmer${b === 1 ? '' : 's'} × ${h} hr = ${bh.toFixed(1)} bather-hrs (~-${fcEst} ppm FC${winStr})`;
  }

  inpSwimStart.addEventListener('change', () => { syncSwimDurationFromWindow(); refreshPreview(); });
  inpSwimEnd.addEventListener('change', () => { syncSwimDurationFromWindow(); refreshPreview(); });
  inpSwimHrs.addEventListener('input', updateSwimHint);
  inpSwimBathers.addEventListener('input', updateSwimHint);
  document.querySelectorAll('.q-pill[data-swim-win]').forEach(btn => {
    btn.addEventListener('click', () => {
      const [st, en] = btn.dataset.swimWin.split(',');
      inpSwimStart.value = st;
      inpSwimEnd.value = en;
      syncSwimDurationFromWindow();
      const chkSwim = document.getElementById('chkSwim');
      if (!chkSwim.checked) {
        chkSwim.checked = true;
        document.getElementById('cardSwim').classList.add('enabled');
      }
      refreshPreview();
    });
  });
  updateSwimHint();

  [logDateEl, logTimeEl, logNotesEl].forEach(el => el.addEventListener('input', refreshPreview));

  function buildEventPayload() {
    const dateVal = logDateEl.value || getAwstParts().dateStr;
    const timeVal = logTimeEl.value || getAwstParts().timeStr;
    const userNotes = logNotesEl.value.trim();
    const baseNote = userNotes
      ? `${userNotes} (Dashboard ${timeVal} AWST)`
      : `Logged via Dashboard at ${timeVal} AWST`;
    const events = [];

    if (document.getElementById('chkOps').checked) {
      const swc = Number(document.getElementById('inpSwc').value);
      const pump = Number(document.getElementById('inpPump').value);
      const coverPct = Number(document.getElementById('inpCover').value);
      const coverNightPct = Number(document.getElementById('inpCoverNight').value);
      const acid = Number(document.getElementById('inpAcidDoser').value || 0);
      events.push({
        type: 'ops_update',
        date: dateVal,
        swc_output_pct: Math.min(100, Math.max(0, swc)),
        pump_hours: Math.min(24, Math.max(0, pump)),
        cover_on: Number((Math.min(100, Math.max(0, coverPct)) / 100).toFixed(2)),
        cover_on_night: Number((Math.min(100, Math.max(0, coverNightPct)) / 100).toFixed(2)),
        auto_acid_doser_ml_per_day: Math.max(0, acid),
        notes: baseNote
      });
    }

    if (document.getElementById('chkDose').checked) {
      const amt = Number(document.getElementById('inpDoseAmt').value);
      if (amt > 0) {
        events.push({
          type: 'dose',
          date: dateVal,
          chemical: inpChem.value,
          amount: amt,
          unit: inpDoseUnit.value,
          notes: baseNote
        });
      }
    }

    if (document.getElementById('chkTemp').checked) {
      const tc = Number(document.getElementById('inpTempC').value);
      if (tc >= 5 && tc <= 45) {
        const covPct = Number(document.getElementById('inpCover').value);
        events.push({
          type: 'temp',
          date: dateVal,
          reading_c: tc,
          pump_running: document.getElementById('inpTempPump').value === 'true',
          cover_on: Number((Math.min(100, Math.max(0, covPct)) / 100).toFixed(2)),
          time_of_day: document.getElementById('inpTempTod').value,
          notes: baseNote
        });
      }
    }

    if (document.getElementById('chkStrip').checked) {
      const fcRaw = document.getElementById('inpStripFc').value;
      const phRaw = document.getElementById('inpStripPh').value;
      const taRaw = document.getElementById('inpStripTa').value;
      const cyaRaw = document.getElementById('inpStripCya').value;
      const stripEv = { type: 'strip', date: dateVal, notes: baseNote };
      if (fcRaw !== '') stripEv.free_chlorine = Number(fcRaw);
      if (phRaw !== '') stripEv.ph = Number(phRaw);
      if (taRaw !== '') stripEv.total_alkalinity = Number(taRaw);
      if (cyaRaw !== '') stripEv.cya = Number(cyaRaw);
      if (Object.keys(stripEv).length > 3) events.push(stripEv);
    }

    if (document.getElementById('chkSwim').checked) {
      const st = inpSwimStart.value;
      const en = inpSwimEnd.value;
      const win = (st && en) ? `${st}-${en}` : '';
      const bathers = Number(inpSwimBathers.value || 0);
      const hrs = Number(inpSwimHrs.value || 0);
      const swimEv = {
        type: 'swim',
        date: dateVal,
        bathers: Math.max(0, bathers),
        duration_hours: Math.max(0, hrs),
        notes: baseNote
      };
      if (win) swimEv.cover_off_windows = [win];
      if (bathers > 0 || win) events.push(swimEv);
    }

    return events;
  }

  function refreshPreview() {
    const events = buildEventPayload();
    document.getElementById('jsonPreviewBox').textContent = JSON.stringify(events, null, 2);
    document.getElementById('selectedCountLbl').textContent = events.length
      ? `${events.length} event${events.length > 1 ? 's' : ''} ready to submit`
      : 'Select one or more sections above';
  }
  refreshPreview();

  // GitHub PAT connection management (localStorage only)
  const ghBadge = document.getElementById('ghStatusBadge');
  const ghSetupPanel = document.getElementById('ghSetupPanel');
  const ghTokenInput = document.getElementById('ghTokenInput');
  const ghRepoInput = document.getElementById('ghRepoInput');
  const ghConnectMsg = document.getElementById('ghConnectMsg');
  const submitStatusBox = document.getElementById('submitStatusBox');

  function setStatusBox(el, cls, html) {
    el.className = `status-box show ${cls}`;
    el.innerHTML = html;
  }

  function refreshGhBadge() {
    const pat = localStorage.getItem(PAT_KEY);
    const repo = localStorage.getItem(REPO_KEY) || 'patjhayes/pool_chemist';
    ghRepoInput.value = repo;
    if (pat) {
      ghBadge.textContent = `CONNECTED (${repo})`;
      ghBadge.className = 'badge flag-ok';
      ghTokenInput.value = pat;
    } else {
      ghBadge.textContent = 'NOT CONNECTED';
      ghBadge.className = 'badge flag-warn';
      ghTokenInput.value = '';
    }
  }
  refreshGhBadge();

  document.getElementById('toggleGhSetupBtn').addEventListener('click', () => {
    ghSetupPanel.style.display = ghSetupPanel.style.display === 'none' ? 'block' : 'none';
  });

  document.getElementById('saveGhTokenBtn').addEventListener('click', async () => {
    const pat = ghTokenInput.value.trim();
    const repo = ghRepoInput.value.trim() || 'patjhayes/pool_chemist';
    if (!pat) {
      setStatusBox(ghConnectMsg, 'status-err', 'Please paste a GitHub Personal Access Token first.');
      return;
    }
    setStatusBox(ghConnectMsg, 'status-info', 'Testing GitHub Actions connection...');
    try {
      const resp = await fetch(`https://api.github.com/repos/${repo}/actions/workflows/${WORKFLOW_FILE}`, {
        headers: { Authorization: `Bearer ${pat}`, Accept: 'application/vnd.github+json' }
      });
      if (!resp.ok) {
        throw new Error(`HTTP ${resp.status} — ensure token has Actions: Read & Write on ${repo}`);
      }
      localStorage.setItem(PAT_KEY, pat);
      localStorage.setItem(REPO_KEY, repo);
      refreshGhBadge();
      setStatusBox(ghConnectMsg, 'status-ok', `Connected! Ready to trigger <code>${WORKFLOW_FILE}</code> on <strong>${repo}</strong>.`);
    } catch (err) {
      setStatusBox(ghConnectMsg, 'status-err', `Connection failed: ${err.message}`);
    }
  });

  document.getElementById('clearGhTokenBtn').addEventListener('click', () => {
    localStorage.removeItem(PAT_KEY);
    refreshGhBadge();
    setStatusBox(ghConnectMsg, 'status-info', 'Token cleared from this browser.');
  });

  // Copy & Download JSON (works even without GitHub token)
  document.getElementById('copyJsonBtn').addEventListener('click', async () => {
    const events = buildEventPayload();
    if (!events.length) {
      setStatusBox(submitStatusBox, 'status-err', 'Select at least one section (Ops, Dose, Temp, Strip, or Swim) first.');
      return;
    }
    const payload = events.length === 1 ? JSON.stringify(events[0], null, 2) : JSON.stringify(events, null, 2);
    await navigator.clipboard.writeText(payload);
    setStatusBox(submitStatusBox, 'status-ok', 'Copied JSON to clipboard! You can also paste it into a Google Doc in <code>Pool/inbox/</code>.');
  });

  document.getElementById('downloadJsonBtn').addEventListener('click', () => {
    const events = buildEventPayload();
    if (!events.length) {
      setStatusBox(submitStatusBox, 'status-err', 'Select at least one section first.');
      return;
    }
    const payload = events.length === 1 ? JSON.stringify(events[0], null, 2) : JSON.stringify(events, null, 2);
    const blob = new Blob([payload], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `pool_log_${(logDateEl.value || 'entry').replace(/-/g, '')}.json`;
    a.click();
    URL.revokeObjectURL(url);
    setStatusBox(submitStatusBox, 'status-ok', `Downloaded <code>${a.download}</code> — drop into Drive <code>Pool/inbox/</code> if not using live GitHub sync.`);
  });

  // Direct Submit -> GitHub Actions workflow_dispatch + live polling
  const submitBtn = document.getElementById('submitModelBtn');
  submitBtn.addEventListener('click', async () => {
    const events = buildEventPayload();
    if (!events.length) {
      setStatusBox(submitStatusBox, 'status-err', 'Please check and fill at least one section (e.g. Ops or Chemical Dosage) before submitting.');
      return;
    }
    const pat = localStorage.getItem(PAT_KEY);
    const repo = localStorage.getItem(REPO_KEY) || 'patjhayes/pool_chemist';
    if (!pat) {
      ghSetupPanel.style.display = 'block';
      setStatusBox(submitStatusBox, 'status-err', 'Connect your fine-grained GitHub token above first (one-time setup per browser), or use Copy/Download JSON.');
      return;
    }

    submitBtn.disabled = true;
    const dispatchedAt = Date.now();
    setStatusBox(submitStatusBox, 'status-info', `Submitting ${events.length} event(s) to GitHub Actions (<code>${repo}</code>)...`);

    try {
      const dispatchResp = await fetch(`https://api.github.com/repos/${repo}/actions/workflows/${WORKFLOW_FILE}/dispatches`, {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${pat}`,
          Accept: 'application/vnd.github+json',
          'Content-Type': 'application/json'
        },
        body: JSON.stringify({
          ref: 'main',
          inputs: {
            dry_run: 'false',
            event_json: JSON.stringify(events)
          }
        })
      });
      if (!dispatchResp.ok) {
        const errTxt = await dispatchResp.text();
        throw new Error(`Dispatch failed (HTTP ${dispatchResp.status}): ${errTxt}`);
      }

      setStatusBox(submitStatusBox, 'status-info', 'Workflow triggered! Waiting for GitHub Actions to run the model & redeploy Pages (~45–60 s)...');

      // Poll workflow run status for up to 2.5 minutes (resilient to brief mobile network drops)
      let runUrl = `https://github.com/${repo}/actions`;
      for (let attempt = 0; attempt < 30; attempt++) {
        await new Promise(r => setTimeout(r, 5000));
        let runsData;
        try {
          const runsResp = await fetch(`https://api.github.com/repos/${repo}/actions/workflows/${WORKFLOW_FILE}/runs?event=workflow_dispatch&per_page=5`, {
            headers: { Authorization: `Bearer ${pat}`, Accept: 'application/vnd.github+json' }
          });
          if (!runsResp.ok) continue;
          runsData = await runsResp.json();
        } catch (_pollErr) {
          continue;
        }
        const match = (runsData.workflow_runs || []).find(r => new Date(r.created_at).getTime() >= dispatchedAt - 15000);
        if (!match) continue;
        runUrl = match.html_url;
        if (match.status === 'completed') {
          if (match.conclusion === 'success') {
            setStatusBox(
              submitStatusBox,
              'status-ok',
              `<strong>Model updated &amp; Pages deployed!</strong> (<a href="${runUrl}" target="_blank" rel="noopener">View run</a>) ` +
              `<button type="button" class="btn-primary" style="margin-left:8px;padding:5px 12px;font-size:0.8rem;" onclick="window.location.href=window.location.pathname+'?t='+Date.now()">Reload Updated Dashboard</button>`
            );
          } else {
            setStatusBox(submitStatusBox, 'status-err', `Workflow finished with status <strong>${match.conclusion}</strong>. <a href="${runUrl}" target="_blank" rel="noopener">Inspect run logs</a>.`);
          }
          submitBtn.disabled = false;
          return;
        }
        setStatusBox(
          submitStatusBox,
          'status-info',
          `Model run <strong>${match.status.replace('_', ' ')}</strong>... (<a href="${runUrl}" target="_blank" rel="noopener">Watch live on GitHub</a>)`
        );
      }
      setStatusBox(submitStatusBox, 'status-info', `Still running — <a href="${runUrl}" target="_blank" rel="noopener">check GitHub Actions</a> and refresh in a moment.`);
    } catch (err) {
      setStatusBox(submitStatusBox, 'status-err', `Error: ${err.message}`);
    } finally {
      submitBtn.disabled = false;
    }
  });
})();

if (window.location.hash === '#history') {
  activateTab('history');
} else if (window.location.hash === '#log') {
  activateTab('log');
}
</script>
</body>
</html>
"""


def generate_dashboard_html(
    store: PoolStore,
    forecast: ForecastOutput,
    config: AppConfig,
    output_path: Path,
) -> Path:
    """Generate a self-contained interactive HTML dashboard at output_path."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = _build_dashboard_payload(store, forecast, config)
    json_str = json.dumps(payload, separators=(",", ":"))
    html = DASHBOARD_HTML_TEMPLATE.replace("__POOL_DASHBOARD_JSON__", json_str)
    output_path.write_text(html, encoding="utf-8")
    return output_path
