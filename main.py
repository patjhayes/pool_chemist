#!/usr/bin/env python3
"""CLI entrypoint for pool_chemist — predictive pool chemistry model for Booragoon, WA."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional

import click

from pool_chemist.calibration import (
    ingest_dose_event,
    ingest_shop_test,
    ingest_strip_test,
    ingest_temp_reading,
)
from pool_chemist.chemistry import default_operations_from_config, simulate_range
from pool_chemist.drive_sync import (
    finish_oauth_authorization,
    resolve_oauth_paths,
    run_local_server_oauth,
    run_sync,
    start_oauth_authorization,
)
from pool_chemist.models import (
    DailyForecastEntry,
    DoseEvent,
    ForecastOutput,
    OperationalDay,
    ShopTestRecord,
    StripTestRecord,
)
from pool_chemist.dashboard import generate_dashboard_html
from pool_chemist.plotting import generate_chemistry_chart
from pool_chemist.recommender import (
    build_alerts_and_recommendations,
    compute_daily_cover_advice,
    evaluate_state_flags,
)
from pool_chemist.storage import load_config, load_store, save_forecast, save_store
from pool_chemist.weather import get_weather_series

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG = BASE_DIR / "config.yaml"
DEFAULT_STATE = BASE_DIR / "data" / "pool_state.json"
DEFAULT_OUTPUT = BASE_DIR / "output" / "latest_forecast.json"


def _parse_date(val: Optional[str], fallback: Optional[date] = None) -> date:
    if val is None:
        return fallback if fallback is not None else date.today()
    return date.fromisoformat(val)


def _parse_cover_on(val: Optional[str], default_val: float) -> float:
    if val is None:
        return default_val
    low = val.strip().lower()
    if low in ("true", "yes", "on", "1"):
        return 1.0
    if low in ("false", "no", "off", "0"):
        return 0.0
    f = float(low)
    if not (0.0 <= f <= 1.0):
        raise click.BadParameter("cover-on must be a boolean or float between 0.0 and 1.0")
    return f


def _run_forecast_and_save(
    config_path: Path,
    state_path: Path,
    output_path: Path,
    days: int = 7,
    start_date: Optional[date] = None,
    pump_hours: Optional[float] = None,
    swc_output: Optional[float] = None,
    cover_on: Optional[str] = None,
    cover_night: Optional[str] = None,
    acid_doser_ml: Optional[float] = None,
    weather_file: Optional[Path] = None,
    offline: bool = False,
) -> ForecastOutput:
    config = load_config(config_path)
    store = load_store(state_path)

    base_ops = store.current_operations or default_operations_from_config(config)
    day_cov = _parse_cover_on(cover_on, base_ops.cover_on)
    night_cov = (
        _parse_cover_on(cover_night, base_ops.effective_cover_on_night)
        if cover_night is not None
        else (day_cov if cover_on is not None and base_ops.cover_on_night is None else base_ops.cover_on_night)
    )
    ops = OperationalDay(
        pump_hours=pump_hours if pump_hours is not None else base_ops.pump_hours,
        swc_output_pct=swc_output if swc_output is not None else base_ops.swc_output_pct,
        cover_on=day_cov,
        cover_on_night=night_cov,
        auto_acid_doser_ml=(
            acid_doser_ml if acid_doser_ml is not None else base_ops.auto_acid_doser_ml
        ),
    )

    # Forecast starts the day after current_state.as_of unless start_date is given
    curr_state = store.current_state
    fc_start = start_date if start_date is not None else (curr_state.as_of + timedelta(days=1))

    # If fc_start is more than 1 day ahead of curr_state.as_of, simulate the gap first
    if fc_start > curr_state.as_of + timedelta(days=1):
        gap_days = (fc_start - curr_state.as_of).days - 1
        gap_weather, _ = get_weather_series(
            config.pool.location,
            start_date=curr_state.as_of + timedelta(days=1),
            num_days=gap_days,
            weather_file=weather_file,
            allow_network=not offline,
        )
        gap_sim = simulate_range(curr_state, gap_weather, ops, config, store.calibration, store.dose_events)
        if gap_sim:
            curr_state = gap_sim[-1][0]

    weather_days, weather_source = get_weather_series(
        config.pool.location,
        start_date=fc_start,
        num_days=days,
        weather_file=weather_file,
        allow_network=not offline,
    )

    sim_results = simulate_range(
        curr_state, weather_days, ops, config, store.calibration, store.dose_events
    )

    forecast_entries: List[DailyForecastEntry] = []
    for idx, (wday, (st, breakdown)) in enumerate(zip(weather_days, sim_results), start=1):
        advice, advice_reason = compute_daily_cover_advice(st, wday, breakdown, config)
        forecast_entries.append(
            DailyForecastEntry(
                day_offset=idx,
                date=wday.date,
                weather=wday,
                operations=ops,
                breakdown=breakdown,
                state=st,
                cover_advice=advice,
                cover_advice_reason=advice_reason,
                out_of_range_flags=evaluate_state_flags(st, config),
            )
        )

    alerts, recs = build_alerts_and_recommendations(
        current=curr_state,
        forecast=forecast_entries,
        ops=ops,
        config=config,
        next_shop_test_due=store.next_shop_test_due,
    )

    san = config.sanitiser
    sanitiser_summary = (
        f"{san.brand} {san.model_family} {san.inverchlor_model} "
        f"({san.effective_rated_g_per_hr:.0f} g/hr @ {san.recommended_salt_ppm:.0f} ppm)"
    )

    output = ForecastOutput(
        generated_at=datetime.now(timezone.utc),
        pool_name=config.pool.name,
        volume_litres=config.pool.volume_litres,
        surface=config.pool.surface,
        sanitiser_summary=sanitiser_summary,
        weather_source=weather_source,
        next_shop_test_due=store.next_shop_test_due,
        calibration=store.calibration,
        operational_assumptions=ops,
        current_estimated_state=curr_state,
        forecast_days=days,
        forecast=forecast_entries,
        alerts=alerts,
        recommendations=recs,
    )
    save_forecast(output, output_path)
    chart_path = output_path.parent / output.chart_filename
    generate_chemistry_chart(store, output, config, chart_path)
    dashboard_path = output_path.parent / output.dashboard_filename
    generate_dashboard_html(store, output, config, dashboard_path)
    return output


def _print_forecast_summary(output: ForecastOutput, output_path: Path) -> None:
    st = output.current_estimated_state
    click.echo(f"\n=== {output.pool_name} ({int(output.volume_litres):,} L {output.surface}) ===")
    click.echo(f"Sanitiser : {output.sanitiser_summary}")
    day_c = output.operational_assumptions.cover_on
    night_c = output.operational_assumptions.effective_cover_on_night
    cov_str = f"cover=Day {day_c:.0%}/Night {night_c:.0%}" if abs(day_c - night_c) > 0.01 else f"cover={day_c:.0%}"
    click.echo(
        f"Operations: pump={output.operational_assumptions.pump_hours:.1f}h, "
        f"SWC={output.operational_assumptions.swc_output_pct:.0f}%, "
        f"{cov_str}, "
        f"acid_doser={output.operational_assumptions.auto_acid_doser_ml:.0f}mL/d"
    )
    click.echo(f"Weather   : {output.weather_source}")
    click.echo(f"Next Shop : {output.next_shop_test_due or 'not set'}")
    click.echo(
        f"\nCurrent State ({st.as_of}): "
        f"FC={st.free_chlorine_ppm:.2f} ppm | pH={st.ph:.2f} | TA={st.total_alkalinity_ppm:.1f} | "
        f"CYA={st.cya_ppm:.0f} | Salt={st.salt_ppm:.0f} | CH={st.calcium_hardness_ppm:.0f} | "
        f"Phos={st.phosphates_ppm:.3f} | Temp={st.water_temp_c:.1f}C"
    )

    click.echo("\nForecast Trajectory:")
    click.echo("Date        | UV   | MaxC | H2OC | EvapL | FC   | pH   | Cover            | Flags")
    click.echo("-" * 98)
    for d in output.forecast:
        flags_str = ",".join(d.out_of_range_flags) if d.out_of_range_flags else "OK"
        click.echo(
            f"{d.date} | {d.weather.uv_index_max:4.1f} | {d.weather.temp_max_c:4.1f} | "
            f"{d.state.water_temp_c:4.1f} | {d.breakdown.evaporation_litres:5.1f} | "
            f"{d.state.free_chlorine_ppm:4.2f} | {d.state.ph:4.2f} | "
            f"{d.cover_advice:<16} | {flags_str}"
        )

    if output.alerts:
        click.echo("\nAlerts:")
        for a in output.alerts:
            click.echo(f"  [{a.severity.upper()}] {a.message}")

    if output.recommendations:
        click.echo("\nRecommendations:")
        for r in output.recommendations:
            click.echo(f"  [{r.priority.upper()}] {r.action}")

    click.echo(f"\nSaved agent-readable forecast -> {output_path}\n")


@click.group()
@click.option("--config", "config_path", type=click.Path(path_type=Path), default=DEFAULT_CONFIG, show_default=True)
@click.option("--state", "state_path", type=click.Path(path_type=Path), default=DEFAULT_STATE, show_default=True)
@click.option("--output", "output_path", type=click.Path(path_type=Path), default=DEFAULT_OUTPUT, show_default=True)
@click.pass_context
def cli(ctx: click.Context, config_path: Path, state_path: Path, output_path: Path) -> None:
    """pool_chemist — Predictive pool chemistry model for Booragoon, WA."""
    ctx.ensure_object(dict)
    ctx.obj["config_path"] = config_path
    ctx.obj["state_path"] = state_path
    ctx.obj["output_path"] = output_path


@cli.command()
@click.option("--days", type=int, default=7, show_default=True, help="Number of forecast days.")
@click.option("--start-date", type=str, default=None, help="Forecast start date (YYYY-MM-DD).")
@click.option("--pump-hours", type=float, default=None, help="Daily pump runtime in hours.")
@click.option("--swc-output", type=float, default=None, help="InverCHLOR output percentage (0-100).")
@click.option("--cover-on", type=str, default=None, help="Daytime cover on: true/false or daylight fraction (0.0-1.0).")
@click.option("--cover-night", type=str, default=None, help="Overnight cover on: true/false or fraction (0.0-1.0).")
@click.option("--acid-doser-ml", type=float, default=None, help="Optional auto pH acid doser mL/day.")
@click.option("--weather-file", type=click.Path(path_type=Path), default=None, help="Offline CSV/JSON weather file.")
@click.option("--offline", is_flag=True, default=False, help="Skip Open-Meteo API and use file/seasonal fallback.")
@click.pass_context
def predict(
    ctx: click.Context,
    days: int,
    start_date: Optional[str],
    pump_hours: Optional[float],
    swc_output: Optional[float],
    cover_on: Optional[str],
    cover_night: Optional[str],
    acid_doser_ml: Optional[float],
    weather_file: Optional[Path],
    offline: bool,
) -> None:
    """Run a multi-day chemistry forecast and write output/latest_forecast.json."""
    out = _run_forecast_and_save(
        config_path=ctx.obj["config_path"],
        state_path=ctx.obj["state_path"],
        output_path=ctx.obj["output_path"],
        days=days,
        start_date=_parse_date(start_date) if start_date else None,
        pump_hours=pump_hours,
        swc_output=swc_output,
        cover_on=cover_on,
        cover_night=cover_night,
        acid_doser_ml=acid_doser_ml,
        weather_file=weather_file,
        offline=offline,
    )
    _print_forecast_summary(out, ctx.obj["output_path"])


@cli.command("log-strip")
@click.option("--date", "obs_date", type=str, default=None, help="Test date (YYYY-MM-DD, default today).")
@click.option("--fc", type=float, default=None, help="Free Chlorine (ppm).")
@click.option("--ph", type=float, default=None, help="pH reading.")
@click.option("--ta", type=float, default=None, help="Total Alkalinity (ppm).")
@click.option("--cya", type=float, default=None, help="Cyanuric Acid (ppm).")
@click.option("--salt", type=float, default=None, help="Salt (ppm).")
@click.option("--temp", "water_temp_c", type=float, default=None, help="Optional water temp reading (C).")
@click.option("--pump-running/--pump-off", default=False, show_default=True, help="Pump running during temp reading.")
@click.option("--notes", type=str, default=None, help="Optional notes.")
@click.option("--weather-file", type=click.Path(path_type=Path), default=None)
@click.option("--offline", is_flag=True, default=False)
@click.pass_context
def log_strip(
    ctx: click.Context,
    obs_date: Optional[str],
    fc: Optional[float],
    ph: Optional[float],
    ta: Optional[float],
    cya: Optional[float],
    salt: Optional[float],
    water_temp_c: Optional[float],
    pump_running: bool,
    notes: Optional[str],
    weather_file: Optional[Path],
    offline: bool,
) -> None:
    """Log a weekly test strip (soft validation + coefficient nudging)."""
    config = load_config(ctx.obj["config_path"])
    store = load_store(ctx.obj["state_path"])
    rec = StripTestRecord(
        date=_parse_date(obs_date),
        free_chlorine_ppm=fc,
        ph=ph,
        total_alkalinity_ppm=ta,
        cya_ppm=cya,
        salt_ppm=salt,
        water_temp_c=water_temp_c,
        pump_running=pump_running if water_temp_c is not None else None,
        notes=notes,
    )
    store, predicted = ingest_strip_test(
        store, rec, config, weather_file=weather_file, allow_network=not offline
    )
    save_store(store, ctx.obj["state_path"])
    click.echo(
        f"Logged strip test for {rec.date}. "
        f"Predicted FC={predicted.free_chlorine_ppm:.2f}, pH={predicted.ph:.2f} -> "
        f"Blended FC={store.current_state.free_chlorine_ppm:.2f}, pH={store.current_state.ph:.2f}. "
        f"Calibration: uv_mult={store.calibration.uv_decay_multiplier:.3f}, "
        f"ph_mult={store.calibration.ph_drift_multiplier:.3f}, "
        f"thermal_gain={store.calibration.thermal_gain_multiplier:.3f}."
    )
    out = _run_forecast_and_save(
        config_path=ctx.obj["config_path"],
        state_path=ctx.obj["state_path"],
        output_path=ctx.obj["output_path"],
        weather_file=weather_file,
        offline=offline,
    )
    _print_forecast_summary(out, ctx.obj["output_path"])


@cli.command("log-temp")
@click.option("--temp", "reading_c", type=float, required=True, help="Floating thermometer reading (C).")
@click.option("--date", "obs_date", type=str, default=None, help="Reading date (YYYY-MM-DD, default today).")
@click.option("--pump-running/--pump-off", default=False, show_default=True, help="Whether pump was running (mixed bulk water).")
@click.option("--cover-on/--cover-off", default=None, help="Whether EnergyGuard SLA cover was on during reading.")
@click.option(
    "--time-of-day",
    type=click.Choice(["morning", "afternoon", "evening"], case_sensitive=False),
    default=None,
    help="Optional time of day (scales daytime stratification offset).",
)
@click.option("--notes", type=str, default=None, help="Optional notes.")
@click.option("--weather-file", type=click.Path(path_type=Path), default=None)
@click.option("--offline", is_flag=True, default=False)
@click.pass_context
def log_temp(
    ctx: click.Context,
    reading_c: float,
    obs_date: Optional[str],
    pump_running: bool,
    cover_on: Optional[bool],
    time_of_day: Optional[str],
    notes: Optional[str],
    weather_file: Optional[Path],
    offline: bool,
) -> None:
    """Log a floating thermometer reading with stratification correction and thermal calibration."""
    config = load_config(ctx.obj["config_path"])
    store = load_store(ctx.obj["state_path"])
    cover_val = (1.0 if cover_on else 0.0) if cover_on is not None else None
    store, rec, predicted = ingest_temp_reading(
        store=store,
        reading_c=reading_c,
        obs_date=_parse_date(obs_date),
        config=config,
        pump_running=pump_running,
        cover_on=cover_val,
        time_of_day=time_of_day.lower() if time_of_day else None,
        notes=notes,
        weather_file=weather_file,
        allow_network=not offline,
    )
    save_store(store, ctx.obj["state_path"])
    click.echo(
        f"Logged temperature for {rec.date}: raw surface={rec.raw_surface_reading_c:.1f}C, "
        f"stratification offset=-{rec.stratification_offset_applied_c:.1f}C -> "
        f"estimated bulk={rec.estimated_bulk_temp_c:.1f}C "
        f"(modelled {predicted.water_temp_c:.1f}C -> blended {store.current_state.water_temp_c:.1f}C, "
        f"thermal_gain_mult={store.calibration.thermal_gain_multiplier:.3f})."
    )
    out = _run_forecast_and_save(
        config_path=ctx.obj["config_path"],
        state_path=ctx.obj["state_path"],
        output_path=ctx.obj["output_path"],
        weather_file=weather_file,
        offline=offline,
    )
    _print_forecast_summary(out, ctx.obj["output_path"])


@cli.command("log-shop")
@click.option("--date", "obs_date", type=str, default=None, help="Shop test date (YYYY-MM-DD, default today).")
@click.option("--source", type=str, default="Pool Assist", show_default=True)
@click.option("--fc", type=float, required=True, help="Free Chlorine (ppm).")
@click.option("--tc", type=float, default=None, help="Total Chlorine (ppm).")
@click.option("--cc", type=float, default=None, help="Combined Chlorine (ppm).")
@click.option("--ph", type=float, required=True, help="pH.")
@click.option("--ta", type=float, required=True, help="Adjusted Total Alkalinity (ppm).")
@click.option("--cya", type=float, required=True, help="Cyanuric Acid (ppm).")
@click.option("--salt", type=float, required=True, help="Salt (ppm).")
@click.option("--th", type=float, default=None, help="Total Hardness (ppm).")
@click.option("--ch", type=float, default=None, help="Calcium Hardness (ppm).")
@click.option("--mg", type=float, default=None, help="Magnesium Hardness (ppm).")
@click.option("--phosphates", type=float, default=None, help="Phosphates (ppm).")
@click.option("--temp", type=float, default=None, help="Water Temperature (C).")
@click.option("--next-due", type=str, default=None, help="Next shop test due date (YYYY-MM-DD).")
@click.option("--notes", type=str, default=None)
@click.option("--weather-file", type=click.Path(path_type=Path), default=None)
@click.option("--offline", is_flag=True, default=False)
@click.pass_context
def log_shop(
    ctx: click.Context,
    obs_date: Optional[str],
    source: str,
    fc: float,
    tc: Optional[float],
    cc: Optional[float],
    ph: float,
    ta: float,
    cya: float,
    salt: float,
    th: Optional[float],
    ch: Optional[float],
    mg: Optional[float],
    phosphates: Optional[float],
    temp: Optional[float],
    next_due: Optional[str],
    notes: Optional[str],
    weather_file: Optional[Path],
    offline: bool,
) -> None:
    """Log a 4-weekly shop test (hard reset of state + parameter calibration)."""
    config = load_config(ctx.obj["config_path"])
    store = load_store(ctx.obj["state_path"])
    rec = ShopTestRecord(
        date=_parse_date(obs_date),
        source=source,
        free_chlorine_ppm=fc,
        total_chlorine_ppm=tc,
        combined_chlorine_ppm=cc,
        ph=ph,
        total_alkalinity_ppm=ta,
        cya_ppm=cya,
        salt_ppm=salt,
        total_hardness_ppm=th,
        calcium_hardness_ppm=ch,
        magnesium_hardness_ppm=mg,
        phosphates_ppm=phosphates,
        water_temp_c=temp,
        notes=notes,
    )
    store, predicted = ingest_shop_test(
        store,
        rec,
        config,
        next_due=_parse_date(next_due) if next_due else None,
        weather_file=weather_file,
        allow_network=not offline,
    )
    save_store(store, ctx.obj["state_path"])
    click.echo(
        f"Logged {source} shop test for {rec.date} (hard reset). "
        f"Prev prediction FC={predicted.free_chlorine_ppm:.2f}, pH={predicted.ph:.2f}. "
        f"Calibration: uv_mult={store.calibration.uv_decay_multiplier:.3f}, "
        f"ph_mult={store.calibration.ph_drift_multiplier:.3f}. "
        f"Next shop test due: {store.next_shop_test_due}."
    )
    out = _run_forecast_and_save(
        config_path=ctx.obj["config_path"],
        state_path=ctx.obj["state_path"],
        output_path=ctx.obj["output_path"],
        weather_file=weather_file,
        offline=offline,
    )
    _print_forecast_summary(out, ctx.obj["output_path"])


@cli.command("log-dose")
@click.option("--date", "dose_date", type=str, default=None, help="Dose date (YYYY-MM-DD, default today).")
@click.option("--chemical", type=str, required=True, help="Chemical key from config.yaml (e.g. liquid_chlorine_12_5pct).")
@click.option("--amount", type=float, required=True, help="Amount dosed.")
@click.option("--unit", type=str, default=None, help="Unit (mL, L, g, kg). Defaults to chemical's native unit.")
@click.option("--notes", type=str, default=None)
@click.option("--weather-file", type=click.Path(path_type=Path), default=None)
@click.option("--offline", is_flag=True, default=False)
@click.pass_context
def log_dose(
    ctx: click.Context,
    dose_date: Optional[str],
    chemical: str,
    amount: float,
    unit: Optional[str],
    notes: Optional[str],
    weather_file: Optional[Path],
    offline: bool,
) -> None:
    """Log a chemical dosing event and refresh the 7-day forecast."""
    config = load_config(ctx.obj["config_path"])
    if chemical not in config.chemicals:
        raise click.BadParameter(
            f"Unknown chemical '{chemical}'. Available: {', '.join(sorted(config.chemicals.keys()))}"
        )
    native_unit = config.chemicals[chemical].unit
    store = load_store(ctx.obj["state_path"])
    ev = DoseEvent(
        date=_parse_date(dose_date, fallback=store.current_state.as_of),
        chemical=chemical,
        amount=amount,
        unit=unit or native_unit,
        notes=notes,
    )
    store = ingest_dose_event(store, ev, config, weather_file=weather_file, allow_network=not offline)
    save_store(store, ctx.obj["state_path"])
    st = store.current_state
    click.echo(
        f"Logged dose: {ev.amount} {ev.unit} of {chemical} on {ev.date}. "
        f"Updated state -> FC={st.free_chlorine_ppm:.2f}, pH={st.ph:.2f}, "
        f"TA={st.total_alkalinity_ppm:.1f}, CH={st.calcium_hardness_ppm:.1f}, "
        f"Phos={st.phosphates_ppm:.3f}."
    )
    out = _run_forecast_and_save(
        config_path=ctx.obj["config_path"],
        state_path=ctx.obj["state_path"],
        output_path=ctx.obj["output_path"],
        weather_file=weather_file,
        offline=offline,
    )
    _print_forecast_summary(out, ctx.obj["output_path"])


@cli.command()
@click.pass_context
def status(ctx: click.Context) -> None:
    """Show current stored water state, calibration multipliers, and log counts."""
    config = load_config(ctx.obj["config_path"])
    store = load_store(ctx.obj["state_path"])
    st = store.current_state
    flags = evaluate_state_flags(st, config)
    click.echo(f"\nPool State as of {st.as_of} ({config.pool.name})")
    click.echo(f"  FC={st.free_chlorine_ppm:.2f} | TC={st.total_chlorine_ppm:.2f} | CC={st.combined_chlorine_ppm:.2f} ppm")
    click.echo(f"  pH={st.ph:.2f} | TA={st.total_alkalinity_ppm:.2f} ppm | CYA={st.cya_ppm:.1f} ppm")
    click.echo(f"  Salt={st.salt_ppm:.0f} ppm | CH={st.calcium_hardness_ppm:.1f} | Mg={st.magnesium_hardness_ppm:.1f} | TH={st.total_hardness_ppm:.1f} ppm")
    click.echo(f"  Phosphates={st.phosphates_ppm:.3f} ppm | Water Temp={st.water_temp_c:.1f} C")
    click.echo(f"  Flags: {', '.join(flags) if flags else 'ALL IN RANGE'}")
    click.echo(
        f"  Calibration: uv_mult={store.calibration.uv_decay_multiplier:.3f}, "
        f"ph_mult={store.calibration.ph_drift_multiplier:.3f}, "
        f"thermal_mult={store.calibration.thermal_demand_multiplier:.3f}"
    )
    click.echo(
        f"  Logs: {len(store.shop_tests)} shop tests, {len(store.strip_tests)} strips, "
        f"{len(store.dose_events)} doses | Next shop test due: {store.next_shop_test_due}\n"
    )


@cli.command()
@click.option("--days", type=int, default=7, show_default=True, help="Number of forecast days.")
@click.option("--dry-run", is_flag=True, default=False, help="Parse inbox and simulate without modifying Drive or local files.")
@click.option("--pull-state", is_flag=True, default=False, help="Download latest pool_state.json from Drive output/ before syncing (for CI/GitHub Actions).")
@click.option("--event-json", type=str, default=None, help="Inline JSON event object or array submitted directly (e.g. from the web dashboard).")
@click.option("--weather-file", type=click.Path(path_type=Path), default=None, help="Offline CSV/JSON weather file.")
@click.option("--offline", is_flag=True, default=False, help="Skip live weather APIs and use file/seasonal fallback.")
@click.pass_context
def sync(
    ctx: click.Context,
    days: int,
    dry_run: bool,
    pull_state: bool,
    event_json: Optional[str],
    weather_file: Optional[Path],
    offline: bool,
) -> None:
    """Sync Google Drive inbox -> ingest PDFs/JSON/Docs -> archive -> forecast -> publish to output/."""
    out = run_sync(
        config_path=ctx.obj["config_path"],
        state_path=ctx.obj["state_path"],
        output_path=ctx.obj["output_path"],
        days=days,
        dry_run=dry_run,
        pull_state=pull_state,
        weather_file=weather_file,
        offline=offline,
        event_json=event_json,
    )
    mode_label = "DRY RUN" if dry_run else "SYNC COMPLETE"
    click.echo(f"\n[{mode_label}] Synced at {out.last_synced_at.isoformat() if out.last_synced_at else 'n/a'}")
    if out.ingested_files:
        click.echo("Inbox files processed:")
        for item in out.ingested_files:
            detail = item.details or item.error or ""
            click.echo(f"  - {item.filename} [{item.status.upper()} / {item.file_type}] {detail}")
    else:
        click.echo("Inbox empty — no new files to ingest.")
    _print_forecast_summary(out, ctx.obj["output_path"])


@cli.command("auth-drive")
@click.option(
    "--code",
    type=str,
    default=None,
    help="Authorization code or full http://localhost/?code=... redirect URL from step 1.",
)
@click.option(
    "--local-server",
    is_flag=True,
    default=False,
    help="Open a local browser callback server (use on a laptop/desktop instead of headless mode).",
)
@click.pass_context
def auth_drive(ctx: click.Context, code: Optional[str], local_server: bool) -> None:
    """Authorize Google Drive OAuth 2.0 user credentials and save secrets/token.json."""
    config_path: Path = ctx.obj["config_path"]
    config = load_config(config_path)
    client_path, token_path = resolve_oauth_paths(config, config_path)

    if local_server:
        saved = run_local_server_oauth(client_path, token_path)
        click.echo(f"OAuth authorization complete! Token saved to {saved}")
        return

    if code:
        saved = finish_oauth_authorization(client_path, token_path, code)
        click.echo(f"OAuth authorization complete! Refreshable token saved to {saved}")
        click.echo("You can now run `python3 main.py sync` unattended.")
        return

    auth_url = start_oauth_authorization(client_path, token_path)
    click.echo("\n1. Open this URL in your browser and approve Google Drive access:\n")
    click.echo(auth_url)
    click.echo(
        "\n2. Your browser will redirect to http://localhost/?code=... "
        "(the page will fail to load — that is expected)."
    )
    click.echo(
        "3. Copy the full redirected URL (or just the `code` value) and run:\n"
        '   python3 main.py auth-drive --code "<PASTE_REDIRECT_URL_OR_CODE>"\n'
    )


if __name__ == "__main__":
    cli()
