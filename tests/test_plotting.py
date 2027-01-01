"""Unit tests for headless matplotlib timeseries chart generation."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

from pool_chemist.calibration import ingest_dose_event, ingest_strip_test
from pool_chemist.chemistry import default_operations_from_config, simulate_range
from pool_chemist.models import (
    DailyForecastEntry,
    DoseEvent,
    ForecastOutput,
    OperationalDay,
    StripTestRecord,
)
from pool_chemist.plotting import generate_chemistry_chart
from pool_chemist.recommender import build_alerts_and_recommendations, evaluate_state_flags
from pool_chemist.storage import load_config, load_store
from pool_chemist.weather import get_weather_series

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.yaml"
STATE_PATH = ROOT / "data" / "pool_state.json"
SAMPLE_WEATHER = ROOT / "data" / "sample_weather.csv"


def _make_forecast(store, config, ops: OperationalDay, start_date: date) -> ForecastOutput:
    weather_days, source = get_weather_series(
        config.pool.location,
        start_date=start_date,
        num_days=7,
        weather_file=SAMPLE_WEATHER,
        allow_network=False,
    )
    sim = simulate_range(store.current_state, weather_days, ops, config, store.calibration, store.dose_events)
    entries = [
        DailyForecastEntry(
            day_offset=i,
            date=w.date,
            weather=w,
            operations=ops,
            breakdown=br,
            state=st,
            out_of_range_flags=evaluate_state_flags(st, config),
        )
        for i, (w, (st, br)) in enumerate(zip(weather_days, sim), start=1)
    ]
    alerts, recs = build_alerts_and_recommendations(
        store.current_state, entries, ops, config, store.next_shop_test_due
    )
    return ForecastOutput(
        generated_at=datetime.now(timezone.utc),
        pool_name=config.pool.name,
        volume_litres=config.pool.volume_litres,
        surface=config.pool.surface,
        sanitiser_summary="Madimack InverCHLOR 200 (20 g/hr @ 3000 ppm)",
        weather_source=source,
        next_shop_test_due=store.next_shop_test_due,
        calibration=store.calibration,
        operational_assumptions=ops,
        current_estimated_state=store.current_state,
        forecast_days=7,
        forecast=entries,
        alerts=alerts,
        recommendations=recs,
    )


def test_generate_chart_baseline_only_no_strips(tmp_path: Path):
    """Confirm chemistry_trends.png renders cleanly with only the 2026-12-23 baseline."""
    cfg = load_config(CONFIG_PATH)
    store = load_store(STATE_PATH)
    ops = default_operations_from_config(cfg)
    forecast = _make_forecast(store, cfg, ops, start_date=date(2026, 12, 24))

    out_png = tmp_path / "chemistry_trends.png"
    result_path = generate_chemistry_chart(store, forecast, cfg, out_png)

    assert result_path == out_png
    assert out_png.exists()
    data = out_png.read_bytes()
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    assert len(data) > 20_000


def test_generate_chart_with_history_strips_doses_and_cover(tmp_path: Path):
    """Confirm chart renders cleanly with multi-day history, strips, doses, and cover shading."""
    cfg = load_config(CONFIG_PATH)
    store = load_store(STATE_PATH)

    # Log a chlorine boost, an acid dose, and a weekly strip
    store = ingest_dose_event(
        store,
        DoseEvent(date=date(2026, 12, 23), chemical="liquid_chlorine_12_5pct", amount=450, unit="mL"),
        cfg,
        weather_file=SAMPLE_WEATHER,
        allow_network=False,
    )
    store, _ = ingest_strip_test(
        store,
        StripTestRecord(date=date(2026, 12, 27), free_chlorine_ppm=2.7, ph=7.45),
        cfg,
        weather_file=SAMPLE_WEATHER,
        allow_network=False,
    )
    store = ingest_dose_event(
        store,
        DoseEvent(date=date(2026, 12, 27), chemical="hydrochloric_acid_32pct", amount=300, unit="mL"),
        cfg,
        weather_file=SAMPLE_WEATHER,
        allow_network=False,
    )

    ops = OperationalDay(pump_hours=6.0, swc_output_pct=45.0, cover_on=0.8)
    forecast = _make_forecast(store, cfg, ops, start_date=date(2026, 12, 28))

    out_png = tmp_path / "chemistry_trends_rich.png"
    generate_chemistry_chart(store, forecast, cfg, out_png)

    assert out_png.exists()
    data = out_png.read_bytes()
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    assert len(data) > 25_000


def test_generate_dashboard_html(tmp_path: Path):
    """Confirm self-contained interactive dashboard.html renders cleanly with embedded data."""
    from pool_chemist.dashboard import generate_dashboard_html

    cfg = load_config(CONFIG_PATH)
    store = load_store(STATE_PATH)
    ops = default_operations_from_config(cfg)
    forecast = _make_forecast(store, cfg, ops, start_date=date(2026, 12, 24))

    out_html = tmp_path / "dashboard.html"
    generate_dashboard_html(store, forecast, cfg, out_html)

    assert out_html.exists()
    html = out_html.read_text(encoding="utf-8")
    assert "<!DOCTYPE html>" in html
    assert "__POOL_DASHBOARD_JSON__" not in html
    assert "Interactive What-If Simulator" in html
    assert "Historical Tests &amp; Dosing" in html or "Historical Tests & Dosing" in html
    assert "Booragoon 20kL Fibreglass Pool" in html
    assert "chartFc" in html and "chartTemp" in html
    assert "chartHistChem" in html and "chartHistDoses" in html
    assert "chartHistTemp" in html and "chartHistBalance" in html
    assert "historyLogTbody" in html
    assert '"chemical_totals"' in html
    assert "Log &amp; Update Model" in html
    assert "tabLog" in html and "submitModelBtn" in html
    assert "simCoverNight" in html and "inpCoverNight" in html
    assert "pool_sync.yml" in html
    assert "simInterlock" not in html
    assert "Cover Interlock" not in html


def test_historical_series_respects_dated_ops_history():
    """Confirm a later 100% SWC boost does not retroactively inflate earlier historical days."""
    from pool_chemist.models import OpsHistoryEntry
    from pool_chemist.plotting import _build_historical_series

    cfg = load_config(CONFIG_PATH)
    store = load_store(STATE_PATH)
    store.ops_history = [
        OpsHistoryEntry(
            date=date(2026, 12, 23),
            operations=OperationalDay(pump_hours=6.0, swc_output_pct=35.0, cover_on=1.0),
        ),
        OpsHistoryEntry(
            date=date(2026, 12, 28),
            operations=OperationalDay(pump_hours=6.0, swc_output_pct=100.0, cover_on=1.0),
        ),
    ]
    ops_now = OperationalDay(pump_hours=6.0, swc_output_pct=100.0, cover_on=1.0)
    store.current_operations = ops_now
    forecast = _make_forecast(store, cfg, ops_now, start_date=date(2026, 12, 29))

    dates, fcs, _, _, _, _ = _build_historical_series(store, forecast, cfg)
    fc_by_date = dict(zip(dates, fcs))
    if date(2026, 12, 27) in fc_by_date:
        # With 35% SWC on Dec 23-27, Dec 27 FC must stay low (not inflated by Dec 28's 100% boost)
        assert fc_by_date[date(2026, 12, 27)] < 3.0


