"""Calibration logic: hard-reset shop tests and soft-validation strip checkpoints."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Optional, Tuple

from .chemistry import (
    apply_dose_event,
    default_operations_from_config,
    estimate_bulk_temp_c,
    simulate_range,
)
from .models import (
    AppConfig,
    DoseEvent,
    OperationalDay,
    PoolStore,
    ShopTestRecord,
    StripTestRecord,
    TempReadingRecord,
    WaterState,
)
from .weather import get_weather_series


def _clamp(val: float, low: float, high: float) -> float:
    return max(low, min(high, val))


def _advance_to_date(
    store: PoolStore,
    target_date: date,
    config: AppConfig,
    ops: Optional[OperationalDay] = None,
    weather_file: Optional[Path] = None,
    allow_network: bool = True,
) -> WaterState:
    """Simulate store.current_state forward to target_date if target_date > as_of."""
    curr = store.current_state
    if target_date <= curr.as_of:
        return curr

    num_days = (target_date - curr.as_of).days
    start = curr.as_of + timedelta(days=1)
    weather_days, _ = get_weather_series(
        config.pool.location,
        start_date=start,
        num_days=num_days,
        weather_file=weather_file,
        allow_network=allow_network,
    )
    op = ops or store.current_operations or default_operations_from_config(config)
    sim = simulate_range(curr, weather_days, op, config, store.calibration, store.dose_events)
    return sim[-1][0] if sim else curr


def _nudge_multipliers(
    store: PoolStore,
    predicted: WaterState,
    observed_fc: Optional[float],
    observed_ph: Optional[float],
    learning_rate: float,
    config: AppConfig,
    label: str,
    obs_date: date,
    cover_on: float = 0.0,
) -> None:
    """Nudge uv_decay_multiplier, thermal_demand_multiplier, and ph_drift_multiplier from error."""
    lo, hi = config.calibration.multiplier_bounds
    notes = []

    if observed_fc is not None:
        fc_error = predicted.free_chlorine_ppm - observed_fc
        # Positive error (predicted > observed) -> actual loss is stronger -> increase multipliers
        if abs(fc_error) >= 0.15:
            scale = max(1.0, predicted.free_chlorine_ppm, observed_fc)
            rel_err = _clamp(fc_error / scale, -0.6, 1.0)
            # When pool is covered (UV suppressed ~90%), attribute most FC error to thermal/organic demand
            demand_share = 0.85 if cover_on >= 0.5 else 0.25
            uv_share = 1.0 - demand_share

            old_uv = store.calibration.uv_decay_multiplier
            new_uv = _clamp(old_uv * (1.0 + learning_rate * uv_share * rel_err), lo, hi)
            store.calibration.uv_decay_multiplier = round(new_uv, 4)

            old_td = store.calibration.thermal_demand_multiplier
            new_td = _clamp(old_td * (1.0 + learning_rate * 1.5 * demand_share * rel_err), lo, hi)
            store.calibration.thermal_demand_multiplier = round(new_td, 4)

            notes.append(
                f"{obs_date} ({label}): FC pred={predicted.free_chlorine_ppm:.2f} vs obs={observed_fc:.2f} "
                f"-> uv_mult {old_uv:.3f}->{new_uv:.3f}, demand_mult {old_td:.3f}->{new_td:.3f}"
            )

    if observed_ph is not None:
        ph_error = observed_ph - predicted.ph
        # Positive error (observed > predicted) -> actual pH drift is stronger -> increase multiplier
        if abs(ph_error) >= 0.05:
            rel_err = _clamp(ph_error / 0.4, -0.5, 0.5)
            old_ph = store.calibration.ph_drift_multiplier
            new_ph = _clamp(old_ph * (1.0 + learning_rate * rel_err), lo, hi)
            store.calibration.ph_drift_multiplier = round(new_ph, 4)
            notes.append(
                f"{obs_date} ({label}): pH pred={predicted.ph:.2f} vs obs={observed_ph:.2f} "
                f"-> ph_drift_multiplier {old_ph:.3f} -> {new_ph:.3f}"
            )

    if notes:
        store.calibration.last_calibrated = obs_date
        store.calibration.notes = (store.calibration.notes + notes)[-20:]


def ingest_shop_test(
    store: PoolStore,
    record: ShopTestRecord,
    config: AppConfig,
    next_due: Optional[date] = None,
    ops: Optional[OperationalDay] = None,
    weather_file: Optional[Path] = None,
    allow_network: bool = True,
) -> Tuple[PoolStore, WaterState]:
    """Ingest a 4-weekly shop water analysis: nudge parameters and hard-reset state."""
    eff_ops = ops or store.current_operations or default_operations_from_config(config)
    predicted = _advance_to_date(
        store, record.date, config, ops=eff_ops, weather_file=weather_file, allow_network=allow_network
    )

    if record.date > store.current_state.as_of:
        _nudge_multipliers(
            store=store,
            predicted=predicted,
            observed_fc=record.free_chlorine_ppm,
            observed_ph=record.ph,
            learning_rate=config.calibration.shop_learning_rate,
            config=config,
            label=f"shop:{record.source}",
            obs_date=record.date,
            cover_on=eff_ops.cover_on,
        )

    # Hard reset state variables from shop test
    fc = record.free_chlorine_ppm
    if record.combined_chlorine_ppm is not None:
        cc = record.combined_chlorine_ppm
        tc = record.total_chlorine_ppm if record.total_chlorine_ppm is not None else round(fc + cc, 2)
    elif record.total_chlorine_ppm is not None:
        tc = record.total_chlorine_ppm
        cc = round(max(0.0, tc - fc), 2)
    else:
        cc = predicted.combined_chlorine_ppm
        tc = round(fc + cc, 2)

    ch = record.calcium_hardness_ppm if record.calcium_hardness_ppm is not None else predicted.calcium_hardness_ppm
    mg = record.magnesium_hardness_ppm if record.magnesium_hardness_ppm is not None else predicted.magnesium_hardness_ppm
    if record.total_hardness_ppm is not None:
        th = record.total_hardness_ppm
        if record.magnesium_hardness_ppm is None and record.calcium_hardness_ppm is not None:
            mg = round(max(0.0, th - ch), 1)
    else:
        th = round(ch + mg, 1)

    new_state = WaterState(
        as_of=record.date,
        free_chlorine_ppm=round(fc, 2),
        total_chlorine_ppm=round(tc, 2),
        combined_chlorine_ppm=round(cc, 2),
        ph=round(record.ph, 2),
        total_alkalinity_ppm=round(record.total_alkalinity_ppm, 2),
        cya_ppm=round(record.cya_ppm, 1),
        salt_ppm=round(record.salt_ppm, 0),
        total_hardness_ppm=round(th, 1),
        calcium_hardness_ppm=round(ch, 1),
        magnesium_hardness_ppm=round(mg, 1),
        phosphates_ppm=round(
            record.phosphates_ppm if record.phosphates_ppm is not None else predicted.phosphates_ppm, 3
        ),
        water_temp_c=round(
            record.water_temp_c if record.water_temp_c is not None else predicted.water_temp_c, 1
        ),
    )

    store.current_state = new_state
    store.shop_tests.append(record)
    store.next_shop_test_due = next_due if next_due is not None else (record.date + timedelta(days=28))
    return store, predicted


def _nudge_thermal_gain(
    store: PoolStore,
    predicted_temp_c: float,
    estimated_bulk_c: float,
    learning_rate: float,
    config: AppConfig,
    label: str,
    obs_date: date,
) -> None:
    """Gently nudge thermal_gain_multiplier so the model learns Booragoon SLA heating speed."""
    lo, hi = config.calibration.multiplier_bounds
    temp_err = estimated_bulk_c - predicted_temp_c
    if abs(temp_err) < 0.3:
        return
    rel_err = _clamp(temp_err / 4.0, -0.4, 0.4)
    old_tg = store.calibration.thermal_gain_multiplier
    new_tg = _clamp(old_tg * (1.0 + learning_rate * rel_err), lo, hi)
    store.calibration.thermal_gain_multiplier = round(new_tg, 4)
    store.calibration.last_calibrated = obs_date
    note = (
        f"{obs_date} ({label}): Temp pred={predicted_temp_c:.1f}C vs bulk={estimated_bulk_c:.1f}C "
        f"-> thermal_gain_multiplier {old_tg:.3f} -> {new_tg:.3f}"
    )
    store.calibration.notes = (store.calibration.notes + [note])[-20:]


def ingest_temp_reading(
    store: PoolStore,
    reading_c: float,
    obs_date: date,
    config: AppConfig,
    pump_running: bool = False,
    cover_on: Optional[float] = None,
    time_of_day: Optional[str] = None,
    notes: Optional[str] = None,
    ops: Optional[OperationalDay] = None,
    weather_file: Optional[Path] = None,
    allow_network: bool = True,
) -> Tuple[PoolStore, TempReadingRecord, WaterState]:
    """Ingest a floating thermometer reading with stratification correction and thermal calibration."""
    eff_ops = ops or store.current_operations or default_operations_from_config(config)
    eff_cover = float(cover_on) if cover_on is not None else eff_ops.cover_on

    predicted = _advance_to_date(
        store, obs_date, config, ops=eff_ops, weather_file=weather_file, allow_network=allow_network
    )
    est_bulk_c, offset_c = estimate_bulk_temp_c(
        reading_c=reading_c,
        pump_running=pump_running,
        cover_on=eff_cover,
        config=config,
        time_of_day=time_of_day,
    )

    _nudge_thermal_gain(
        store=store,
        predicted_temp_c=predicted.water_temp_c,
        estimated_bulk_c=est_bulk_c,
        learning_rate=config.calibration.strip_learning_rate,
        config=config,
        label="temp",
        obs_date=obs_date,
    )

    # Soft blend estimated bulk temp into state (higher trust when pump is running / mixed)
    blend_w = 0.65 if pump_running else config.calibration.strip_state_blend
    blended_temp = round((1.0 - blend_w) * predicted.water_temp_c + blend_w * est_bulk_c, 1)

    rec = TempReadingRecord(
        date=obs_date,
        raw_surface_reading_c=round(reading_c, 2),
        estimated_bulk_temp_c=est_bulk_c,
        stratification_offset_applied_c=offset_c,
        pump_running=pump_running,
        cover_on=eff_cover,
        time_of_day=time_of_day,  # type: ignore[arg-type]
        notes=notes,
    )
    store.current_state = predicted.model_copy(
        update={"as_of": max(store.current_state.as_of, obs_date), "water_temp_c": blended_temp}
    )
    store.temp_readings.append(rec)
    return store, rec, predicted


def ingest_strip_test(
    store: PoolStore,
    record: StripTestRecord,
    config: AppConfig,
    ops: Optional[OperationalDay] = None,
    weather_file: Optional[Path] = None,
    allow_network: bool = True,
) -> Tuple[PoolStore, WaterState]:
    """Ingest a weekly test strip: soft validation nudging without hard-overwriting shop metrics."""
    eff_ops = ops or store.current_operations or default_operations_from_config(config)
    predicted = _advance_to_date(
        store, record.date, config, ops=eff_ops, weather_file=weather_file, allow_network=allow_network
    )

    _nudge_multipliers(
        store=store,
        predicted=predicted,
        observed_fc=record.free_chlorine_ppm,
        observed_ph=record.ph,
        learning_rate=config.calibration.strip_learning_rate,
        config=config,
        label="strip",
        obs_date=record.date,
        cover_on=eff_ops.cover_on,
    )

    w = config.calibration.strip_state_blend
    updates = {"as_of": max(store.current_state.as_of, record.date)}

    if record.free_chlorine_ppm is not None:
        # Adaptive trust: if strip diverges sharply (>=2.0 ppm) from model, pull state strongly toward strip
        fc_gap = abs(predicted.free_chlorine_ppm - record.free_chlorine_ppm)
        fc_w = 0.80 if fc_gap >= 2.0 else (0.55 if fc_gap >= 1.0 else w)
        blended_fc = round((1.0 - fc_w) * predicted.free_chlorine_ppm + fc_w * record.free_chlorine_ppm, 2)
        updates["free_chlorine_ppm"] = blended_fc
        updates["total_chlorine_ppm"] = round(blended_fc + predicted.combined_chlorine_ppm, 2)
    if record.ph is not None:
        updates["ph"] = round((1.0 - w) * predicted.ph + w * record.ph, 2)
    if record.total_alkalinity_ppm is not None:
        updates["total_alkalinity_ppm"] = round(
            (1.0 - 0.5 * w) * predicted.total_alkalinity_ppm + (0.5 * w) * record.total_alkalinity_ppm, 2
        )

    # Optional water temperature logged alongside weekly strip
    if record.water_temp_c is not None:
        pump_running = bool(record.pump_running) if record.pump_running is not None else False
        est_bulk_c, offset_c = estimate_bulk_temp_c(
            reading_c=record.water_temp_c,
            pump_running=pump_running,
            cover_on=eff_ops.cover_on,
            config=config,
        )
        _nudge_thermal_gain(
            store=store,
            predicted_temp_c=predicted.water_temp_c,
            estimated_bulk_c=est_bulk_c,
            learning_rate=config.calibration.strip_learning_rate,
            config=config,
            label="strip_temp",
            obs_date=record.date,
        )
        blend_w = 0.65 if pump_running else w
        updates["water_temp_c"] = round((1.0 - blend_w) * predicted.water_temp_c + blend_w * est_bulk_c, 1)
        store.temp_readings.append(
            TempReadingRecord(
                date=record.date,
                raw_surface_reading_c=round(record.water_temp_c, 2),
                estimated_bulk_temp_c=est_bulk_c,
                stratification_offset_applied_c=offset_c,
                pump_running=pump_running,
                cover_on=eff_ops.cover_on,
                notes=record.notes or "Logged alongside weekly test strip",
            )
        )

    store.current_state = predicted.model_copy(update=updates)
    store.strip_tests.append(record)
    return store, predicted


def ingest_dose_event(
    store: PoolStore,
    dose: DoseEvent,
    config: AppConfig,
    ops: Optional[OperationalDay] = None,
    weather_file: Optional[Path] = None,
    allow_network: bool = True,
) -> PoolStore:
    """Record a chemical dose event and apply it to current_state if on/after current as_of."""
    # Validate chemical early by dry-running on a copy
    _ = apply_dose_event(store.current_state, dose, config)
    store.dose_events.append(dose)

    if dose.date >= store.current_state.as_of:
        if dose.date > store.current_state.as_of:
            # _advance_to_date already applies store.dose_events matching dates up to dose.date
            store.current_state = _advance_to_date(
                store, dose.date, config, ops=ops, weather_file=weather_file, allow_network=allow_network
            )
        else:
            store.current_state = apply_dose_event(store.current_state, dose, config)
    return store
