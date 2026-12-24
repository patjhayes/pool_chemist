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
            "cover_mode_reduction": config.sanitiser.cover_mode_reduction,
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
        "forecast": [entry.model_dump(mode="json") for entry in forecast.forecast],
        "alerts": [a.model_dump(mode="json") for a in forecast.alerts],
        "recommendations": [r.model_dump(mode="json") for r in forecast.recommendations],
    }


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

  <section class="kpi-grid" id="kpiGrid"></section>

  <section class="sim-bar">
    <div class="sim-header">
      <div class="sim-title">Interactive What-If Simulator (Live 7-Day Preview)</div>
      <button class="btn-reset" id="resetSimBtn" type="button">Reset to Model Assumptions</button>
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
        <label><span>EnergyGuard SLA Cover On</span><span id="lblCover">100%</span></label>
        <input id="simCover" type="range" min="0" max="100" step="10" />
      </div>
      <div class="toggle-row">
        <input id="simInterlock" type="checkbox" />
        <label for="simInterlock" style="margin:0;cursor:pointer;">Cover Interlock (-80% SWC)</label>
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
  const coverStr = ops.cover_on >= 0.99
    ? `ON (100% • ${DATA.pool.cover_label})`
    : (ops.cover_on <= 0.01 ? 'OFF (0%)' : `PARTIAL (${Math.round(ops.cover_on * 100)}% • ${DATA.pool.cover_label})`);
  const pills = [
    `<strong>Cover:</strong> ${coverStr}`,
    `<strong>Chlorinator:</strong> ${Math.round(ops.swc_output_pct)}%`,
    `<strong>Pump Runtime:</strong> ${Number(ops.pump_hours).toFixed(1)} hr/day`,
    `<strong>Interlock:</strong> ${ops.cover_interlock_active ? 'ON (-80%)' : 'OFF'}`,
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
const simInterlock = document.getElementById('simInterlock');

function syncControlsToDefaults() {
  simSwc.value = DATA.operations.swc_output_pct;
  simPump.value = DATA.operations.pump_hours;
  simCover.value = Math.round(DATA.operations.cover_on * 100);
  simInterlock.checked = Boolean(DATA.operations.cover_interlock_active);
  updateControlLabels();
}
function updateControlLabels() {
  document.getElementById('lblSwc').textContent = `${simSwc.value}%`;
  document.getElementById('lblPump').textContent = `${Number(simPump.value).toFixed(1)} hr/day`;
  document.getElementById('lblCover').textContent = `${simCover.value}%`;
}

function runWhatIf() {
  updateControlLabels();
  const swcPct = Number(simSwc.value);
  const pumpHrs = Number(simPump.value);
  const coverFrac = Number(simCover.value) / 100.0;
  const interlock = simInterlock.checked;

  renderAssumptionsPills({
    ...DATA.operations,
    swc_output_pct: swcPct,
    pump_hours: pumpHrs,
    cover_on: coverFrac,
    cover_interlock_active: interlock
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

    // Temp
    const uvNorm = Math.min(1.0, Math.max(0.0, w.uv_index_max / 12.0));
    const solarGain = (0.35 + (p.energyguard_sla_max_solar_gain_c - 0.35) * uvNorm) * coverFrac * cal.thermal_gain_multiplier;
    const nightGrad = Math.max(0.0, wt - w.temp_min_c);
    const nightLoss = p.overnight_heat_loss_coeff * (nightGrad + 2.0) * (1.0 - p.energyguard_sla_overnight_loss_reduction * coverFrac);
    const meanAir = 0.5 * (w.temp_max_c + w.temp_min_c);
    wt = Math.min(38.0, Math.max(8.0, wt + 0.12 * (meanAir - wt) + solarGain - nightLoss));

    // Evap
    const evapOpen = Math.max(0.5, p.base_evap_mm_per_day_at_25c + p.evap_temp_slope_mm_per_c * (w.temp_max_c - 25.0));
    const evapMm = evapOpen * (1.0 - evapRed * coverFrac);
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
    const ilFactor = interlock ? (1.0 - san.cover_mode_reduction * coverFrac) : 1.0;
    const cl2G = san.rated_g_per_hr * salFactor * (swcPct / 100.0) * ilFactor * pumpHrs;
    const fcGen = cl2G / (volL / 1000.0);

    // UV & demand
    const cyaShield = 1.0 / (1.0 + p.cya_shield_factor * Math.max(0.0, cya));
    const kUv = p.base_uv_decay_per_uv_index * w.uv_index_max * cyaShield * (1.0 - uvRed * coverFrac) * cal.uv_decay_multiplier;
    const tempFactor = Math.pow(p.thermal_q10, (wt - 20.0) / 10.0);
    const demand = (p.base_organic_demand_ppm_per_day * tempFactor + p.phosphate_demand_ppm_per_ppm * Math.max(0.0, phos - t.phosphates[1])) * cal.thermal_demand_multiplier;
    const fcStart = fc * ret;
    const netSrc = fcGen - demand;
    fc = kUv > 1e-6 ? Math.max(0.0, fcStart * Math.exp(-kUv) + (netSrc / kUv) * (1.0 - Math.exp(-kUv))) : Math.max(0.0, fcStart + netSrc);

    // pH
    const taBuf = 100.0 / Math.max(40.0, ta);
    const phSwc = (cl2G / 100.0) * p.ph_rise_per_100g_cl2 * taBuf * cal.ph_drift_multiplier;
    const co2Drive = Math.max(0.25, (8.2 - ph) / 0.8) * (ta / 100.0);
    const phCo2 = p.base_co2_ph_rise_per_day * co2Drive * (1.0 - p.cover_outgassing_reduction * coverFrac) * cal.ph_drift_multiplier;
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
[simSwc, simPump, simCover, simInterlock].forEach(el => el.addEventListener('input', runWhatIf));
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
