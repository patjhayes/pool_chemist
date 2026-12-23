"""Target-range flagging and 20,000 L fibreglass pool recommendations."""

from __future__ import annotations

from datetime import date
from typing import List, Literal, Optional, Tuple

from .chemistry import salinity_output_factor
from .models import (
    AppConfig,
    DailyChemistryBreakdown,
    DailyForecastEntry,
    OperationalDay,
    ParameterAlert,
    Recommendation,
    WaterState,
    WeatherDay,
)


def compute_daily_cover_advice(
    state: WaterState,
    weather: WeatherDay,
    breakdown: DailyChemistryBreakdown,
    config: AppConfig,
) -> Tuple[Literal["ON", "ON_DAY_OFF_NIGHT", "OFF"], str]:
    """Recommend EnergyGuard SLA cover operation ('ON', 'ON_DAY_OFF_NIGHT', or 'OFF') for a day.

    Balances target water temp (26-28 C; vent overnight if >29 C), UV chlorine decay,
    and daily evaporation loss (L/day over 26.61 m^2).
    """
    t_min, t_max = config.targets.water_temp_c
    vent_temp = config.targets.water_temp_vent_overnight_c
    params = config.model_parameters
    uncovered_evap_mm = max(
        0.5,
        params.base_evap_mm_per_day_at_25c + params.evap_temp_slope_mm_per_c * (weather.temp_max_c - 25.0),
    )
    uncovered_evap_l = round(uncovered_evap_mm * config.pool.surface_area_m2, 0)
    water_t = state.water_temp_c

    if water_t > vent_temp:
        if weather.uv_index_max >= 7.0 or uncovered_evap_l >= 120.0:
            return (
                "ON_DAY_OFF_NIGHT",
                f"Water {water_t:.1f}C exceeds {vent_temp:.0f}C — keep EnergyGuard SLA on during peak UV "
                f"({weather.uv_index_max:.1f}, saves ~{int(uncovered_evap_l)} L/day evap) and roll off overnight to cool.",
            )
        return (
            "OFF",
            f"Water {water_t:.1f}C exceeds {vent_temp:.0f}C with low UV ({weather.uv_index_max:.1f}) — "
            "leave cover off to shed excess heat.",
        )

    if water_t < t_min:
        return (
            "ON",
            f"Water {water_t:.1f}C is below {t_min:.0f}-{t_max:.0f}C target — keep EnergyGuard SLA on day & night "
            f"for IR solar gain, -70% overnight heat loss, and ~{int(uncovered_evap_l)} L/day evap savings.",
        )

    # Inside/near 26-28 C comfort band
    if water_t >= t_max and (weather.temp_max_c >= 30.0 or weather.uv_index_max >= 10.0):
        return (
            "ON_DAY_OFF_NIGHT",
            f"Water {water_t:.1f}C is at top of {t_min:.0f}-{t_max:.0f}C target — cover during high daytime UV "
            f"({weather.uv_index_max:.1f}) and vent overnight to stay below {vent_temp:.0f}C.",
        )

    if weather.uv_index_max >= 6.0 or uncovered_evap_l >= 100.0 or weather.temp_min_c < 18.0:
        return (
            "ON",
            f"Water {water_t:.1f}C in {t_min:.0f}-{t_max:.0f}C target — cover cuts UV decay ~90% and saves "
            f"~{int(uncovered_evap_l)} L/day evaporation.",
        )

    return (
        "OFF",
        f"Water {water_t:.1f}C is in target with mild UV ({weather.uv_index_max:.1f}) and low evaporation — cover optional.",
    )


def evaluate_state_flags(state: WaterState, config: AppConfig) -> List[str]:
    """Return compact out-of-range flag strings for a single WaterState."""
    t = config.targets
    flags: List[str] = []

    if state.free_chlorine_ppm < t.free_chlorine_ppm[0]:
        flags.append("FC_LOW")
    elif state.free_chlorine_ppm > t.free_chlorine_ppm[1]:
        flags.append("FC_HIGH")

    if state.combined_chlorine_ppm > t.combined_chlorine_ppm[1]:
        flags.append("CC_HIGH")

    if state.ph < t.ph[0]:
        flags.append("PH_LOW")
    elif state.ph > t.ph[1]:
        flags.append("PH_HIGH")

    if state.total_alkalinity_ppm < t.total_alkalinity_ppm[0]:
        flags.append("TA_LOW")
    elif state.total_alkalinity_ppm > t.total_alkalinity_ppm[1]:
        flags.append("TA_HIGH")

    if state.cya_ppm < t.cya_ppm[0]:
        flags.append("CYA_LOW")
    elif state.cya_ppm > t.cya_ppm[1]:
        flags.append("CYA_HIGH")

    if state.salt_ppm < t.salt_operating_ppm[0]:
        flags.append("SALT_CRITICAL_LOW")
    elif state.salt_ppm > t.salt_operating_ppm[1]:
        flags.append("SALT_CRITICAL_HIGH")
    elif state.salt_ppm < t.salt_ppm[0]:
        flags.append("SALT_LOW")
    elif state.salt_ppm > t.salt_ppm[1] and not config.sanitiser.mineral_blend:
        flags.append("SALT_SLIGHTLY_HIGH")

    if state.calcium_hardness_ppm < t.calcium_hardness_ppm[0]:
        flags.append("CH_LOW")
    elif state.calcium_hardness_ppm > t.calcium_hardness_ppm[1]:
        flags.append("CH_HIGH")

    if state.phosphates_ppm > t.phosphates_ppm[1]:
        flags.append("PHOSPHATES_HIGH")

    return flags


def _round_to_nearest(value: float, step: float) -> float:
    return round(value / step) * step


def build_alerts_and_recommendations(
    current: WaterState,
    forecast: List[DailyForecastEntry],
    ops: OperationalDay,
    config: AppConfig,
    next_shop_test_due: Optional[date] = None,
) -> tuple[List[ParameterAlert], List[Recommendation]]:
    """Analyze current state + 7-day trajectory and generate alerts & actionable recommendations."""
    t = config.targets
    vol_l = config.pool.volume_litres
    vol_10kl = vol_l / 10000.0  # 2.0 for 20,000 L pool
    alerts: List[ParameterAlert] = []
    recs: List[Recommendation] = []

    end_state = forecast[-1].state if forecast else current

    # Helper to find first breach day in forecast
    def first_breach(predicate):
        for entry in forecast:
            if predicate(entry.state):
                return entry.day_offset, entry.date, entry.state
        return None, None, None

    # ------------------------------------------------------------------
    # 1. Free Chlorine (FC)
    # ------------------------------------------------------------------
    fc_min, fc_max = t.free_chlorine_ppm
    if current.free_chlorine_ppm < fc_min:
        sev = "critical" if current.free_chlorine_ppm < 1.0 else "warning"
        alerts.append(
            ParameterAlert(
                severity=sev,
                parameter="free_chlorine_ppm",
                status="low",
                current_value=current.free_chlorine_ppm,
                projected_value=end_state.free_chlorine_ppm,
                target_min=fc_min,
                target_max=fc_max,
                first_breach_day=0,
                first_breach_date=current.as_of,
                message=(
                    f"Free Chlorine is currently {current.free_chlorine_ppm:.2f} ppm "
                    f"(target {fc_min:.1f}-{fc_max:.1f} ppm); algae risk is elevated."
                ),
            )
        )
        # Calculate immediate liquid chlorine (12.5%) dose to reach 3.0 ppm
        fc_deficit = max(0.0, 3.0 - current.free_chlorine_ppm)
        spec = config.chemicals.get("liquid_chlorine_12_5pct")
        if spec and spec.fc_ppm_per_100ml_per_10kl > 0:
            ml_needed = _round_to_nearest(
                (fc_deficit / spec.fc_ppm_per_100ml_per_10kl) * 100.0 * vol_10kl, 50.0
            )
            recs.append(
                Recommendation(
                    priority="high",
                    category="dosing",
                    action=(
                        f"Add ~{int(ml_needed)} mL of 12.5% liquid chlorine this evening to boost "
                        f"Free Chlorine from {current.free_chlorine_ppm:.2f} ppm to ~3.0 ppm."
                    ),
                    rationale=(
                        f"Sized for {int(vol_l):,} L pool; evening dosing avoids immediate UV burn-off "
                        "while restoring safe sanitisation."
                    ),
                )
            )
    else:
        b_day, b_date, b_state = first_breach(lambda s: s.free_chlorine_ppm < fc_min)
        if b_day is not None and b_state is not None:
            alerts.append(
                ParameterAlert(
                    severity="warning",
                    parameter="free_chlorine_ppm",
                    status="low",
                    current_value=current.free_chlorine_ppm,
                    projected_value=b_state.free_chlorine_ppm,
                    target_min=fc_min,
                    target_max=fc_max,
                    first_breach_day=b_day,
                    first_breach_date=b_date,
                    message=(
                        f"Free Chlorine projected to drop below {fc_min:.1f} ppm on {b_date} "
                        f"(day +{b_day}: {b_state.free_chlorine_ppm:.2f} ppm)."
                    ),
                )
            )

    b_day_hi, b_date_hi, b_state_hi = first_breach(lambda s: s.free_chlorine_ppm > fc_max)
    if b_day_hi is not None and b_state_hi is not None:
        alerts.append(
            ParameterAlert(
                severity="warning",
                parameter="free_chlorine_ppm",
                status="high",
                current_value=current.free_chlorine_ppm,
                projected_value=b_state_hi.free_chlorine_ppm,
                target_min=fc_min,
                target_max=fc_max,
                first_breach_day=b_day_hi,
                first_breach_date=b_date_hi,
                message=(
                    f"Free Chlorine projected to exceed {fc_max:.1f} ppm on {b_date_hi} "
                    f"(day +{b_day_hi}: {b_state_hi.free_chlorine_ppm:.2f} ppm)."
                ),
            )
        )

    # InverCHLOR & pump recommendation based on 7-day steady-state trajectory
    if forecast:
        avg_uv = sum(d.weather.uv_index_max for d in forecast) / len(forecast)
        if end_state.free_chlorine_ppm < fc_min:
            suggested_pct = min(100, int(_round_to_nearest(ops.swc_output_pct + 20, 5)))
            suggested_hrs = min(12.0, ops.pump_hours + (1.0 if suggested_pct >= 95 else 0.0))
            recs.append(
                Recommendation(
                    priority="high",
                    category="sanitiser",
                    action=(
                        f"Increase Madimack InverCHLOR output from {ops.swc_output_pct:.0f}% to "
                        f"~{suggested_pct}% (pump {suggested_hrs:.1f} hr/day) for the next 7 days."
                    ),
                    rationale=(
                        f"Forecast average UV index is {avg_uv:.1f} and FC is projected to finish at "
                        f"{end_state.free_chlorine_ppm:.2f} ppm under current settings."
                    ),
                )
            )
        elif end_state.free_chlorine_ppm > fc_max + 0.5:
            suggested_pct = max(20, int(_round_to_nearest(ops.swc_output_pct - 15, 5)))
            recs.append(
                Recommendation(
                    priority="medium",
                    category="sanitiser",
                    action=(
                        f"Dial back Madimack InverCHLOR output from {ops.swc_output_pct:.0f}% to "
                        f"~{suggested_pct}% (keeping pump at {ops.pump_hours:.1f} hr/day)."
                    ),
                    rationale=(
                        f"FC is projected to climb to {end_state.free_chlorine_ppm:.2f} ppm "
                        f"(above {fc_max:.1f} ppm target), which also accelerates pH rise."
                    ),
                )
            )

        if avg_uv >= 8.0 and ops.cover_on < 0.5:
            interlock_note = (
                " Note: InverCHLOR Cover Mode interlock is active (-80% output while covered), "
                "so verify FC after covering."
                if ops.cover_interlock_active
                else " If using a pool cover, consider enabling InverCHLOR Cover Mode (-80% output) "
                "or lowering SWC % so FC does not overshoot."
            )
            recs.append(
                Recommendation(
                    priority="low",
                    category="pump_cover",
                    action=(
                        f"Use the pool cover during peak UV hours (forecast avg UV {avg_uv:.1f}) "
                        "to cut UV chlorine burn-off by ~85% and reduce evaporation."
                    ),
                    rationale=f"High Booragoon summer UV drives heavy daily FC loss.{interlock_note}",
                )
            )

    # ------------------------------------------------------------------
    # 2. pH & Total Alkalinity
    # ------------------------------------------------------------------
    ph_min, ph_max = t.ph
    if current.ph < ph_min:
        alerts.append(
            ParameterAlert(
                severity="warning" if current.ph >= 7.0 else "critical",
                parameter="ph",
                status="low",
                current_value=current.ph,
                projected_value=end_state.ph,
                target_min=ph_min,
                target_max=ph_max,
                first_breach_day=0,
                first_breach_date=current.as_of,
                message=(
                    f"pH is currently {current.ph:.2f} (target {ph_min:.1f}-{ph_max:.1f}); "
                    f"projected to drift naturally to {end_state.ph:.2f} over {len(forecast)} days."
                ),
            )
        )
        if current.ph < 7.0:
            spec = config.chemicals.get("soda_ash")
            if spec and spec.ph_delta_per_100g_per_10kl > 0:
                ph_def = 7.3 - current.ph
                g_needed = _round_to_nearest((ph_def / spec.ph_delta_per_100g_per_10kl) * 100.0 * vol_10kl, 25.0)
                recs.append(
                    Recommendation(
                        priority="high",
                        category="dosing",
                        action=f"Add ~{int(g_needed)} g of Soda Ash (pH Increaser) to lift pH toward 7.3.",
                        rationale="pH below 7.0 is corrosive to pool equipment and uncomfortable for swimmers.",
                    )
                )
        else:
            recs.append(
                Recommendation(
                    priority="low",
                    category="dosing",
                    action="Hold off on adding pH increaser for now; let SWC electrolysis and CO2 outgassing lift pH naturally.",
                    rationale=(
                        f"Current pH ({current.ph:.2f}) is only slightly below {ph_min:.1f} and is "
                        f"projected to reach {end_state.ph:.2f} within {len(forecast)} days."
                    ),
                )
            )

    b_ph_hi, b_ph_date, b_ph_state = first_breach(lambda s: s.ph > ph_max)
    if b_ph_hi is not None and b_ph_state is not None:
        alerts.append(
            ParameterAlert(
                severity="warning",
                parameter="ph",
                status="high",
                current_value=current.ph,
                projected_value=end_state.ph,
                target_min=ph_min,
                target_max=ph_max,
                first_breach_day=b_ph_hi,
                first_breach_date=b_ph_date,
                message=(
                    f"pH projected to rise above {ph_max:.1f} on {b_ph_date} "
                    f"(day +{b_ph_hi}: {b_ph_state.ph:.2f}, 7-day end: {end_state.ph:.2f})."
                ),
            )
        )
        spec = config.chemicals.get("hydrochloric_acid_32pct")
        if spec and spec.ph_delta_per_100ml_per_10kl < 0:
            ph_excess = max(0.1, end_state.ph - 7.4)
            ta_factor = max(40.0, end_state.total_alkalinity_ppm) / 100.0
            ml_acid = _round_to_nearest(
                (ph_excess / abs(spec.ph_delta_per_100ml_per_10kl)) * 100.0 * vol_10kl * ta_factor, 25.0
            )
            doser_hint = ""
            if config.sanitiser.auto_acid_doser_ml_per_day > 0:
                new_daily = int(_round_to_nearest(config.sanitiser.auto_acid_doser_ml_per_day + 20, 10))
                doser_hint = f" (or raise Madimack auto pH doser to {new_daily} mL/day)"
            recs.append(
                Recommendation(
                    priority="medium",
                    category="dosing",
                    action=f"Dose ~{int(ml_acid)} mL of 32% hydrochloric acid around {b_ph_date} to bring pH back to ~7.4{doser_hint}.",
                    rationale="Saltwater chlorination steadily raises pH; keeping pH <= 7.6 preserves chlorine effectiveness and prevents scale.",
                )
            )

    # ------------------------------------------------------------------
    # 3. Salt & Madimack InverCHLOR Operating Curve
    # ------------------------------------------------------------------
    sal_factor = salinity_output_factor(end_state.salt_ppm, config.sanitiser)
    if end_state.salt_ppm < config.sanitiser.min_operating_salt_ppm:
        alerts.append(
            ParameterAlert(
                severity="critical",
                parameter="salt_ppm",
                status="low",
                current_value=current.salt_ppm,
                projected_value=end_state.salt_ppm,
                target_min=config.sanitiser.min_operating_salt_ppm,
                target_max=config.sanitiser.max_operating_salt_ppm,
                first_breach_day=0,
                first_breach_date=current.as_of,
                message=f"Salt ({end_state.salt_ppm:.0f} ppm) is below InverCHLOR minimum (1,200 ppm); chlorinator output halted.",
            )
        )
    elif end_state.salt_ppm < t.salt_ppm[0]:
        alerts.append(
            ParameterAlert(
                severity="warning",
                parameter="salt_ppm",
                status="low",
                current_value=current.salt_ppm,
                projected_value=end_state.salt_ppm,
                target_min=t.salt_ppm[0],
                target_max=t.salt_ppm[1],
                first_breach_day=0,
                first_breach_date=current.as_of,
                message=(
                    f"Salt ({end_state.salt_ppm:.0f} ppm) is below recommended "
                    f"{config.sanitiser.target_salt_ppm:.0f} ppm; InverCHLOR operating at {sal_factor*100:.0f}% rated capacity."
                ),
            )
        )
        kg_salt = _round_to_nearest((config.sanitiser.target_salt_ppm - end_state.salt_ppm) * vol_l / 1e6, 5.0)
        if kg_salt >= 5.0:
            recs.append(
                Recommendation(
                    priority="medium",
                    category="dosing",
                    action=f"Add ~{int(kg_salt)} kg of pool salt to restore salinity to ~{int(config.sanitiser.target_salt_ppm):,} ppm.",
                    rationale="Restores 100% rated Madimack InverCHLOR chlorine output.",
                )
            )
    elif end_state.salt_ppm > config.sanitiser.max_operating_salt_ppm:
        alerts.append(
            ParameterAlert(
                severity="critical",
                parameter="salt_ppm",
                status="high",
                current_value=current.salt_ppm,
                projected_value=end_state.salt_ppm,
                target_min=config.sanitiser.min_operating_salt_ppm,
                target_max=config.sanitiser.max_operating_salt_ppm,
                first_breach_day=0,
                first_breach_date=current.as_of,
                message=f"Salt ({end_state.salt_ppm:.0f} ppm) exceeds InverCHLOR maximum (6,000 ppm); partially drain and refill.",
            )
        )
    elif end_state.salt_ppm > t.salt_ppm[1] and not config.sanitiser.mineral_blend:
        alerts.append(
            ParameterAlert(
                severity="info",
                parameter="salt_ppm",
                status="high",
                current_value=current.salt_ppm,
                projected_value=end_state.salt_ppm,
                target_min=t.salt_ppm[0],
                target_max=t.salt_ppm[1],
                first_breach_day=0,
                first_breach_date=current.as_of,
                message=(
                    f"Salt ({end_state.salt_ppm:.0f} ppm) is slightly above the 3,000 ppm recommendation "
                    "but well inside the 1,200-6,000 ppm InverCHLOR operating window; no dilution needed."
                ),
            )
        )

    # ------------------------------------------------------------------
    # 4. Calcium Hardness (important for fibreglass gelcoat)
    # ------------------------------------------------------------------
    ch_min, ch_max = t.calcium_hardness_ppm
    if end_state.calcium_hardness_ppm < ch_min:
        alerts.append(
            ParameterAlert(
                severity="warning",
                parameter="calcium_hardness_ppm",
                status="low",
                current_value=current.calcium_hardness_ppm,
                projected_value=end_state.calcium_hardness_ppm,
                target_min=ch_min,
                target_max=ch_max,
                first_breach_day=0,
                first_breach_date=current.as_of,
                message=(
                    f"Calcium Hardness is {current.calcium_hardness_ppm:.0f} ppm "
                    f"(fibreglass target {ch_min:.0f}-{ch_max:.0f} ppm)."
                ),
            )
        )
        spec = config.chemicals.get("calcium_chloride_77pct")
        if spec and spec.calcium_hardness_ppm_per_100g_per_10kl > 0:
            ch_def = max(0.0, 225.0 - current.calcium_hardness_ppm)
            g_ch = _round_to_nearest(
                (ch_def / spec.calcium_hardness_ppm_per_100g_per_10kl) * 100.0 * vol_10kl, 100.0
            )
            recs.append(
                Recommendation(
                    priority="medium",
                    category="dosing",
                    action=(
                        f"Add ~{g_ch/1000.0:.2f} kg ({int(g_ch)} g) of Calcium Chloride (77% hardness increaser) "
                        f"pre-dissolved in a bucket to raise Calcium Hardness from {current.calcium_hardness_ppm:.0f} ppm to ~225 ppm."
                    ),
                    rationale="Maintaining 200-275 ppm calcium protects fibreglass gelcoat from chalking/osmotic blistering.",
                )
            )

    # ------------------------------------------------------------------
    # 5. CYA (Stabiliser)
    # ------------------------------------------------------------------
    cya_min, cya_max = t.cya_ppm
    if end_state.cya_ppm < cya_min:
        alerts.append(
            ParameterAlert(
                severity="warning",
                parameter="cya_ppm",
                status="low",
                current_value=current.cya_ppm,
                projected_value=end_state.cya_ppm,
                target_min=cya_min,
                target_max=cya_max,
                first_breach_day=0,
                first_breach_date=current.as_of,
                message=f"CYA stabiliser is {end_state.cya_ppm:.0f} ppm (target {cya_min:.0f}-{cya_max:.0f} ppm); UV chlorine loss will increase.",
            )
        )
        spec = config.chemicals.get("stabiliser_cya")
        if spec and spec.cya_ppm_per_100g_per_10kl > 0:
            cya_def = 40.0 - end_state.cya_ppm
            g_cya = _round_to_nearest((cya_def / spec.cya_ppm_per_100g_per_10kl) * 100.0 * vol_10kl, 50.0)
            recs.append(
                Recommendation(
                    priority="medium",
                    category="dosing",
                    action=f"Add ~{int(g_cya)} g of Cyanuric Acid (stabiliser) via skimmer sock to raise CYA to ~40 ppm.",
                    rationale="Optimal CYA (30-50 ppm) shields chlorine from WA summer UV without over-stabilising.",
                )
            )
    elif end_state.cya_ppm > cya_max:
        alerts.append(
            ParameterAlert(
                severity="warning",
                parameter="cya_ppm",
                status="high",
                current_value=current.cya_ppm,
                projected_value=end_state.cya_ppm,
                target_min=cya_min,
                target_max=cya_max,
                first_breach_day=0,
                first_breach_date=current.as_of,
                message=f"CYA is {end_state.cya_ppm:.0f} ppm (above {cya_max:.0f} ppm target); avoid stabilised chlorine products.",
            )
        )

    # ------------------------------------------------------------------
    # 6. Phosphates
    # ------------------------------------------------------------------
    phos_max = t.phosphates_ppm[1]
    if end_state.phosphates_ppm > phos_max:
        sev = "warning" if end_state.phosphates_ppm >= 0.5 else "info"
        alerts.append(
            ParameterAlert(
                severity=sev,
                parameter="phosphates_ppm",
                status="high",
                current_value=current.phosphates_ppm,
                projected_value=end_state.phosphates_ppm,
                target_min=0.0,
                target_max=phos_max,
                first_breach_day=0,
                first_breach_date=current.as_of,
                message=(
                    f"Phosphates are {current.phosphates_ppm:.3f} ppm "
                    f"(target <= {phos_max:.1f} ppm), slightly increasing algae nutrient load."
                ),
            )
        )
        spec = config.chemicals.get("phosphate_remover")
        if spec and spec.phosphates_ppm_per_100ml_per_10kl < 0:
            ml_phos = max(
                50.0,
                _round_to_nearest(
                    (current.phosphates_ppm / abs(spec.phosphates_ppm_per_100ml_per_10kl)) * 100.0 * vol_10kl, 25.0
                ),
            )
            recs.append(
                Recommendation(
                    priority="low" if current.phosphates_ppm < 0.5 else "medium",
                    category="dosing",
                    action=(
                        f"Optional: dose ~{int(ml_phos)} mL of lanthanum phosphate remover (and rinse/backwash filter "
                        "24-48 hr later) to bring phosphates below 0.2 ppm."
                    ),
                    rationale=(
                        f"Phosphates ({current.phosphates_ppm:.3f} ppm) are only marginally above 0.2 ppm; "
                        "maintaining FC 2-4 ppm is the primary defence against algae."
                    ),
                )
            )

    # ------------------------------------------------------------------
    # 7. Next Shop Test Reminder
    # ------------------------------------------------------------------
    if next_shop_test_due is not None:
        ref_date = forecast[-1].date if forecast else current.as_of
        days_until = (next_shop_test_due - current.as_of).days
        if days_until <= 7:
            alerts.append(
                ParameterAlert(
                    severity="info",
                    parameter="shop_test",
                    status="due",
                    first_breach_date=next_shop_test_due,
                    message=f"Next Pool Assist shop test is due on {next_shop_test_due} ({days_until} days).",
                )
            )
            recs.append(
                Recommendation(
                    priority="low",
                    category="testing",
                    action=f"Take a water sample to Pool Assist by {next_shop_test_due} and run `python main.py log-shop ...`.",
                    rationale="4-weekly photometric shop tests hard-reset all parameters and recalibrate drift factors.",
                )
            )

    # Sort recommendations by priority (high -> medium -> low)
    prio_rank = {"high": 0, "medium": 1, "low": 2}
    recs.sort(key=lambda r: prio_rank[r.priority])

    return alerts, recs
