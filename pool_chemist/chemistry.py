"""Daily time-step mass-balance pool chemistry engine for Madimack InverCHLOR pools."""

from __future__ import annotations

import math
from datetime import timedelta
from typing import Iterable, List, Optional, Tuple

from .models import (
    AppConfig,
    CalibrationState,
    DailyChemistryBreakdown,
    DoseEvent,
    OperationalDay,
    SanitiserConfig,
    WaterState,
    WeatherDay,
)


def salinity_output_factor(salt_ppm: float, sanitiser: SanitiserConfig) -> float:
    """Calculate Madimack InverCHLOR chlorine output scaling factor (0.0 to 1.0).

    - Below min_operating_salt_ppm (1,200 ppm): 0.0 (low-salt protection)
    - Above max_operating_salt_ppm (6,000 ppm): 0.0 (high-salt protection)
    - Between 1,200 ppm and 3,000 ppm: linear ramp from 0.45 (e.g. 9 g/hr on 20 g/hr unit) to 1.0
    - Between 3,000 ppm and 6,000 ppm: 1.0 (full rated output)
    """
    if salt_ppm < sanitiser.min_operating_salt_ppm or salt_ppm > sanitiser.max_operating_salt_ppm:
        return 0.0
    if salt_ppm >= sanitiser.recommended_salt_ppm:
        return 1.0

    span = sanitiser.recommended_salt_ppm - sanitiser.min_operating_salt_ppm
    if span <= 0:
        return 1.0
    frac = (salt_ppm - sanitiser.min_operating_salt_ppm) / span
    return sanitiser.low_salt_output_fraction + frac * (1.0 - sanitiser.low_salt_output_fraction)


def estimate_bulk_temp_c(
    reading_c: float,
    pump_running: bool,
    cover_on: float,
    config: AppConfig,
    time_of_day: Optional[str] = None,
) -> Tuple[float, float]:
    """Convert a floating thermometer reading (top ~100 mm) to estimated bulk water temperature.

    Returns (estimated_bulk_temp_c, stratification_offset_applied_c).
    - When pump_running is True: water is mixed -> offset = 0.0 C.
    - When pump_running is False and cover_on > 0 during daytime: subtract stratification_bias_c
      scaled by cover_on and time_of_day_factors (afternoon/unspecified = 1.0, morning = 0.4, evening = 0.0).
    - Otherwise (cover off or evening): offset = 0.0 C.
    """
    if pump_running or cover_on <= 0.0:
        return round(reading_c, 2), 0.0

    tod_key = (time_of_day or "afternoon").strip().lower()
    tod_factor = config.thermometer.time_of_day_factors.get(tod_key, 1.0)
    offset = config.thermometer.stratification_bias_c * min(1.0, max(0.0, cover_on)) * tod_factor
    return round(reading_c - offset, 2), round(offset, 2)


def _parse_hhmm(token: str) -> float:
    parts = token.strip().split(":")
    hour = int(parts[0])
    minute = int(parts[1]) if len(parts) > 1 else 0
    return hour + minute / 60.0


def _parse_cover_off_windows(windows: List[str]) -> List[Tuple[float, float]]:
    parsed: List[Tuple[float, float]] = []
    for raw in windows:
        if "-" not in raw:
            continue
        start_s, end_s = raw.split("-", 1)
        try:
            start_h = _parse_hhmm(start_s)
            end_h = _parse_hhmm(end_s)
            if end_h > start_h:
                parsed.append((start_h, end_h))
        except ValueError:
            continue
    return parsed


def effective_uv_exposure_factor(
    ops: OperationalDay,
    uv_reduction: float,
    config: AppConfig,
) -> float:
    """Compute UV-weighted daily exposure factor (0..1) accounting for hour-of-day solar curve,
    western wall shade (e.g. shaded by 16:30 AWST), and optional cover_off_windows.
    """
    shade = config.pool.shade
    off_windows = _parse_cover_off_windows(ops.cover_off_windows)

    # Integrate across Perth daylight (06:00 to 19:00 AWST) in 15-minute steps
    sunrise, sunset, step = 6.0, 19.0, 0.25
    span = sunset - sunrise
    num = 0.0
    den = 0.0
    h = sunrise + 0.5 * step
    while h < sunset:
        solar_w = max(0.0, math.sin(math.pi * (h - sunrise) / span)) ** 1.6

        # Western wall/tree shade attenuation
        if h <= shade.western_shade_start_hour_awst:
            shade_f = 1.0
        elif h >= shade.western_shade_full_hour_awst:
            shade_f = 1.0 - shade.full_shade_uv_reduction
        else:
            frac = (h - shade.western_shade_start_hour_awst) / max(
                0.05, shade.western_shade_full_hour_awst - shade.western_shade_start_hour_awst
            )
            shade_f = 1.0 - shade.full_shade_uv_reduction * frac

        if off_windows:
            is_uncovered = any(start_h <= h < end_h for start_h, end_h in off_windows)
            cover_f = 1.0 if is_uncovered else (1.0 - uv_reduction)
        else:
            cover_f = 1.0 - uv_reduction * ops.cover_on

        num += solar_w * shade_f * cover_f
        den += solar_w
        h += step

    return (num / den) if den > 0 else (1.0 - uv_reduction * ops.cover_on)


def _normalize_dose_to_100_units(amount: float, unit: str, expected_unit: str) -> float:
    """Convert dose amount into multiples of 100 mL or 100 g."""
    u = unit.strip().lower()
    exp = expected_unit.strip().lower()

    if exp == "ml":
        if u in ("ml", "millilitre", "millilitres"):
            base_val = amount
        elif u in ("l", "litre", "litres"):
            base_val = amount * 1000.0
        else:
            raise ValueError(f"Expected liquid unit (mL or L) for chemical, got '{unit}'")
    elif exp == "g":
        if u in ("g", "gram", "grams"):
            base_val = amount
        elif u in ("kg", "kilogram", "kilograms"):
            base_val = amount * 1000.0
        else:
            raise ValueError(f"Expected mass unit (g or kg) for chemical, got '{unit}'")
    else:
        base_val = amount

    return base_val / 100.0


def apply_dose_event(state: WaterState, dose: DoseEvent, config: AppConfig) -> WaterState:
    """Apply a manual chemical dose event to a WaterState and return updated state."""
    if dose.chemical not in config.chemicals:
        valid = ", ".join(sorted(config.chemicals.keys()))
        raise ValueError(f"Unknown chemical '{dose.chemical}'. Valid chemicals: {valid}")

    spec = config.chemicals[dose.chemical]
    units_100 = _normalize_dose_to_100_units(dose.amount, dose.unit, spec.unit)
    vol_scale = 10000.0 / config.pool.volume_litres  # 0.5 for a 20,000 L pool
    ta_buffer = 100.0 / max(40.0, state.total_alkalinity_ppm)

    fc_delta = units_100 * (spec.fc_ppm_per_100ml_per_10kl + spec.fc_ppm_per_100g_per_10kl) * vol_scale
    ph_delta = (
        units_100
        * (spec.ph_delta_per_100ml_per_10kl + spec.ph_delta_per_100g_per_10kl)
        * vol_scale
        * ta_buffer
    )
    ta_delta = units_100 * (spec.ta_ppm_per_100ml_per_10kl + spec.ta_ppm_per_100g_per_10kl) * vol_scale
    cya_delta = units_100 * spec.cya_ppm_per_100g_per_10kl * vol_scale
    ch_delta = units_100 * spec.calcium_hardness_ppm_per_100g_per_10kl * vol_scale
    salt_delta = units_100 * (spec.salt_ppm_per_100ml_per_10kl + spec.salt_ppm_per_100g_per_10kl) * vol_scale
    phos_delta = units_100 * spec.phosphates_ppm_per_100ml_per_10kl * vol_scale

    new_fc = max(0.0, state.free_chlorine_ppm + fc_delta)
    # Breakpoint chlorination effect: large shock reduces combined chlorine
    new_cc = state.combined_chlorine_ppm
    if fc_delta >= 5.0 and new_cc > 0.0:
        new_cc = max(0.0, new_cc * 0.25)

    new_ch = max(0.0, state.calcium_hardness_ppm + ch_delta)
    new_th = max(new_ch, state.total_hardness_ppm + ch_delta)

    return state.model_copy(
        update={
            "free_chlorine_ppm": round(new_fc, 3),
            "combined_chlorine_ppm": round(new_cc, 3),
            "total_chlorine_ppm": round(new_fc + new_cc, 3),
            "ph": round(min(9.0, max(6.0, state.ph + ph_delta)), 3),
            "total_alkalinity_ppm": round(max(0.0, state.total_alkalinity_ppm + ta_delta), 2),
            "cya_ppm": round(max(0.0, state.cya_ppm + cya_delta), 2),
            "calcium_hardness_ppm": round(new_ch, 2),
            "total_hardness_ppm": round(new_th, 2),
            "salt_ppm": round(max(0.0, state.salt_ppm + salt_delta), 1),
            "phosphates_ppm": round(max(0.0, state.phosphates_ppm + phos_delta), 3),
        }
    )


def step_day(
    state: WaterState,
    weather: WeatherDay,
    ops: OperationalDay,
    config: AppConfig,
    calibration: CalibrationState,
    doses: Optional[Iterable[DoseEvent]] = None,
) -> Tuple[WaterState, DailyChemistryBreakdown]:
    """Advance pool water chemistry by one daily time step."""
    params = config.model_parameters
    sanitiser = config.sanitiser
    vol_l = config.pool.volume_litres
    depth_mm = config.pool.avg_depth_metres * 1000.0

    # Apply any manual chemical doses logged for this date at start of day
    working = state.model_copy()
    if doses:
        for dose in doses:
            working = apply_dose_event(working, dose, config)

    # 1. Cover profile selection (EnergyGuard SLA vs standard solar vs none)
    cover_type = config.pool.cover_type
    if cover_type == "energyguard_sla":
        evap_reduction = params.energyguard_sla_evap_reduction
        uv_reduction = params.energyguard_sla_uv_reduction
    elif cover_type == "standard_solar":
        evap_reduction = params.cover_evap_reduction
        uv_reduction = params.cover_uv_reduction
    else:
        evap_reduction = 0.0
        uv_reduction = 0.0

    # 2. Water temperature thermal dynamics
    if cover_type == "energyguard_sla":
        # Daytime IR solar gain (+1.5 to +2.5 C/day on sunny high-UV days when covered),
        # scaled by learned calibration.thermal_gain_multiplier
        uv_norm = min(1.0, max(0.0, weather.uv_index_max / 12.0))
        sla_solar_gain_c = (
            (0.35 + (params.energyguard_sla_max_solar_gain_c - 0.35) * uv_norm)
            * ops.cover_on
            * calibration.thermal_gain_multiplier
        )
        # Overnight radiative/evaporative heat loss (cut by ~70% when EnergyGuard SLA is on)
        night_gradient = max(0.0, working.water_temp_c - weather.temp_min_c)
        uncovered_overnight_loss_c = params.overnight_heat_loss_coeff * (night_gradient + 2.0)
        net_overnight_loss_c = uncovered_overnight_loss_c * (
            1.0 - params.energyguard_sla_overnight_loss_reduction * ops.cover_on
        )
        ambient_exchange_c = 0.12 * (weather.temp_mean_c - working.water_temp_c)
        next_temp = min(
            38.0,
            max(8.0, working.water_temp_c + ambient_exchange_c + sla_solar_gain_c - net_overnight_loss_c),
        )
    else:
        target_temp = weather.temp_mean_c + params.cover_temp_bonus_c * ops.cover_on
        next_temp = working.water_temp_c + params.water_temp_alpha * (target_temp - working.water_temp_c)

    # 3. Evaporation (mm & litres using pool surface_area_m2) & rainfall dilution
    evap_uncovered = max(
        0.5,
        params.base_evap_mm_per_day_at_25c + params.evap_temp_slope_mm_per_c * (weather.temp_max_c - 25.0),
    )
    evap_mm = evap_uncovered * (1.0 - evap_reduction * ops.cover_on)
    # 1 mm of water over 1 m^2 = 1 litre
    evap_litres = evap_mm * config.pool.surface_area_m2

    # Rainfall adds pure zero-TDS water; combined with minor daily splash-out/carry-out
    rain_dilution = weather.rainfall_mm / (depth_mm + weather.rainfall_mm) if weather.rainfall_mm > 0 else 0.0
    total_dilution = min(0.25, rain_dilution + params.daily_splash_dilution_fraction)
    retention = 1.0 - total_dilution

    next_salt = working.salt_ppm * retention
    next_cya = working.cya_ppm * retention
    next_ch = working.calcium_hardness_ppm * retention
    next_mg = working.magnesium_hardness_ppm * retention
    next_th = next_ch + next_mg
    next_phos = working.phosphates_ppm * retention
    ta_after_dilution = working.total_alkalinity_ppm * retention

    # 4. Madimack InverCHLOR chlorine generation
    sal_factor = salinity_output_factor(working.salt_ppm, sanitiser)
    interlock_factor = (
        1.0 - sanitiser.cover_mode_reduction * ops.cover_on
        if ops.cover_interlock_active
        else 1.0
    )
    effective_g_per_hr = (
        sanitiser.effective_rated_g_per_hr
        * sal_factor
        * (ops.swc_output_pct / 100.0)
        * interlock_factor
    )
    cl2_generated_g = effective_g_per_hr * ops.pump_hours
    # 1 g Cl2 in 1,000 L = 1 ppm -> in 20,000 L, 20 g = 1 ppm
    fc_generated_ppm = cl2_generated_g / (vol_l / 1000.0)

    # 5. Free Chlorine decay: UV (hour-of-day weighted with western shade, CYA, cover) + thermal/organic/bather demand
    cya_shield = 1.0 / (1.0 + params.cya_shield_factor * max(0.0, working.cya_ppm))
    cover_uv_factor = effective_uv_exposure_factor(ops, uv_reduction, config)
    k_uv = (
        params.base_uv_decay_per_uv_index
        * weather.uv_index_max
        * cya_shield
        * cover_uv_factor
        * calibration.uv_decay_multiplier
    )

    temp_factor = params.thermal_q10 ** ((next_temp - 20.0) / 10.0)
    excess_phos = max(0.0, working.phosphates_ppm - config.targets.phosphates_ppm[1])
    bather_demand_ppm = ops.bather_hours * params.bather_fc_demand_ppm_per_bather_hour
    organic_demand_ppm = (
        params.base_organic_demand_ppm_per_day * temp_factor
        + params.phosphate_demand_ppm_per_ppm * excess_phos
    ) * calibration.thermal_demand_multiplier + bather_demand_ppm

    # Analytical solution to d(FC)/dt = (fc_generated - organic_demand) - k_uv * FC over dt = 1 day
    net_source = fc_generated_ppm - organic_demand_ppm
    fc_start = working.free_chlorine_ppm * retention
    if k_uv > 1e-6:
        exp_term = math.exp(-k_uv)
        fc_end = fc_start * exp_term + (net_source / k_uv) * (1.0 - exp_term)
    else:
        fc_end = fc_start + net_source

    fc_end = max(0.0, fc_end)
    # Approximate loss decomposition for transparent reporting
    total_loss = max(0.0, fc_start + fc_generated_ppm - fc_end)
    fc_demand_loss = min(total_loss, organic_demand_ppm)
    fc_uv_loss = max(0.0, total_loss - fc_demand_loss)

    # Combined chlorine gently decays under UV / normal sanitation
    cc_end = max(0.0, working.combined_chlorine_ppm * retention * (0.92 if fc_end >= 2.0 else 0.98))

    # 6. pH dynamics: SWC electrolysis + CO2 outgassing - optional auto acid doser
    ta_buffer = 100.0 / max(40.0, ta_after_dilution)
    ph_swc_delta = (
        (cl2_generated_g / 100.0)
        * params.ph_rise_per_100g_cl2
        * ta_buffer
        * calibration.ph_drift_multiplier
    )
    # CO2 outgassing scales with TA and is faster when pH is lower (more dissolved CO2)
    co2_drive = max(0.25, (8.2 - working.ph) / 0.8) * (ta_after_dilution / 100.0)
    cover_gas_factor = 1.0 - params.cover_outgassing_reduction * ops.cover_on
    ph_co2_delta = (
        params.base_co2_ph_rise_per_day
        * co2_drive
        * cover_gas_factor
        * calibration.ph_drift_multiplier
    )

    # Optional auto acid doser (hydrochloric acid 32%)
    acid_ml = ops.auto_acid_doser_ml
    ph_acid_delta = 0.0
    ta_acid_delta = 0.0
    if acid_ml > 0 and "hydrochloric_acid_32pct" in config.chemicals:
        acid_spec = config.chemicals["hydrochloric_acid_32pct"]
        units_100 = acid_ml / 100.0
        vol_scale = 10000.0 / vol_l
        ph_acid_delta = units_100 * acid_spec.ph_delta_per_100ml_per_10kl * vol_scale * ta_buffer
        ta_acid_delta = units_100 * acid_spec.ta_ppm_per_100ml_per_10kl * vol_scale

    next_ph = min(9.0, max(6.0, working.ph + ph_swc_delta + ph_co2_delta + ph_acid_delta))
    next_ta = max(0.0, ta_after_dilution + ta_acid_delta)

    next_state = WaterState(
        as_of=weather.date,
        free_chlorine_ppm=round(fc_end, 2),
        total_chlorine_ppm=round(fc_end + cc_end, 2),
        combined_chlorine_ppm=round(cc_end, 2),
        ph=round(next_ph, 2),
        total_alkalinity_ppm=round(next_ta, 2),
        cya_ppm=round(next_cya, 1),
        salt_ppm=round(next_salt, 0),
        total_hardness_ppm=round(next_th, 1),
        calcium_hardness_ppm=round(next_ch, 1),
        magnesium_hardness_ppm=round(next_mg, 1),
        phosphates_ppm=round(next_phos, 3),
        water_temp_c=round(next_temp, 1),
    )

    breakdown = DailyChemistryBreakdown(
        salinity_output_factor=round(sal_factor, 3),
        effective_swc_g_per_hr=round(effective_g_per_hr, 2),
        chlorine_generated_g=round(cl2_generated_g, 1),
        fc_generated_ppm=round(fc_generated_ppm, 2),
        fc_uv_loss_ppm=round(fc_uv_loss, 2),
        fc_demand_loss_ppm=round(fc_demand_loss, 2),
        ph_swc_delta=round(ph_swc_delta, 3),
        ph_co2_delta=round(ph_co2_delta, 3),
        ph_acid_delta=round(ph_acid_delta, 3),
        evaporation_mm=round(evap_mm, 2),
        evaporation_litres=round(evap_litres, 1),
        dilution_fraction=round(total_dilution, 5),
    )

    return next_state, breakdown


def simulate_range(
    initial_state: WaterState,
    weather_days: List[WeatherDay],
    ops: OperationalDay,
    config: AppConfig,
    calibration: CalibrationState,
    dose_events: Optional[List[DoseEvent]] = None,
) -> List[Tuple[WaterState, DailyChemistryBreakdown]]:
    """Simulate a sequence of weather days forward from initial_state."""
    dose_by_date = {}
    if dose_events:
        for ev in dose_events:
            dose_by_date.setdefault(ev.date, []).append(ev)

    results: List[Tuple[WaterState, DailyChemistryBreakdown]] = []
    curr = initial_state
    for wday in weather_days:
        day_doses = dose_by_date.get(wday.date)
        curr, breakdown = step_day(curr, wday, ops, config, calibration, doses=day_doses)
        results.append((curr, breakdown))
    return results


def default_operations_from_config(config: AppConfig) -> OperationalDay:
    """Build default OperationalDay from AppConfig."""
    return OperationalDay(
        pump_hours=config.operations_defaults.pump_hours,
        swc_output_pct=config.operations_defaults.swc_output_pct,
        cover_on=config.operations_defaults.cover_on,
        cover_interlock_active=config.operations_defaults.cover_interlock_active,
        auto_acid_doser_ml=config.sanitiser.auto_acid_doser_ml_per_day,
    )
