"""Headless matplotlib timeseries charting for pool chemistry history and 7-day forecast."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import List, Optional, Tuple
from zoneinfo import ZoneInfo

import matplotlib

matplotlib.use("Agg")  # Non-interactive backend for unattended background runs

import matplotlib.dates as mdates
import matplotlib.patches as mpatches
import matplotlib.pyplot as plt

from .chemistry import default_operations_from_config, step_day
from .models import AppConfig, DoseEvent, ForecastOutput, OperationalDay, PoolStore, WaterState, WeatherDay
from .weather import seasonal_fallback_day

AWST = ZoneInfo("Australia/Perth")

CHLORINE_DOSE_KEYS = {"liquid_chlorine_12_5pct", "cal_hypo_65pct", "cal_hypo_70pct"}
PH_DOSE_KEYS = {"hydrochloric_acid_32pct", "sodium_bicarbonate", "soda_ash"}


def _ops_for_date(store: PoolStore, target_date: date, config: AppConfig) -> OperationalDay:
    """Return the OperationalDay that was active on target_date using store.ops_history."""
    if store.ops_history:
        ordered = sorted(store.ops_history, key=lambda e: e.date)
        active = None
        for entry in ordered:
            if entry.date <= target_date:
                active = entry.operations
            else:
                break
        if active is not None:
            return active
        return ordered[0].operations
    return store.current_operations or default_operations_from_config(config)


def _build_historical_series(
    store: PoolStore,
    forecast: ForecastOutput,
    config: AppConfig,
    max_history_days: int = 30,
) -> Tuple[List[date], List[float], List[float], List[float], List[WeatherDay], List[float]]:
    """Reconstruct up to 30 days of historical modelled FC, pH, water temp, weather, and cover_on."""
    today = forecast.current_estimated_state.as_of
    window_start = today - timedelta(days=max_history_days)

    sorted_shops = sorted(store.shop_tests, key=lambda s: s.date)
    anchor_shop = None
    for s in sorted_shops:
        if window_start <= s.date <= today:
            anchor_shop = s
            break
    if anchor_shop is None and sorted_shops:
        earlier = [s for s in sorted_shops if s.date <= today]
        anchor_shop = earlier[-1] if earlier else None

    if anchor_shop is None or anchor_shop.date >= today:
        st = forecast.current_estimated_state
        w_today = seasonal_fallback_day(today)
        return (
            [today],
            [st.free_chlorine_ppm],
            [st.ph],
            [st.water_temp_c],
            [w_today],
            [forecast.operational_assumptions.cover_on],
        )

    # Index historical events by date for accurate day-by-day replay
    doses_by_date: dict[date, List[DoseEvent]] = {}
    for d in store.dose_events:
        doses_by_date.setdefault(d.date, []).append(d)
    shops_by_date = {s.date: s for s in sorted_shops}
    strips_by_date = {s.date: s for s in sorted(store.strip_tests, key=lambda x: x.date)}
    temps_by_date = {t.date: t for t in sorted(store.temp_readings, key=lambda x: x.date)}

    anchor_temp = (
        temps_by_date[anchor_shop.date].estimated_bulk_temp_c
        if anchor_shop.date in temps_by_date
        else (anchor_shop.water_temp_c or store.current_state.water_temp_c)
    )
    curr = WaterState(
        as_of=anchor_shop.date,
        free_chlorine_ppm=anchor_shop.free_chlorine_ppm,
        total_chlorine_ppm=anchor_shop.total_chlorine_ppm or anchor_shop.free_chlorine_ppm,
        combined_chlorine_ppm=anchor_shop.combined_chlorine_ppm or 0.0,
        ph=anchor_shop.ph,
        total_alkalinity_ppm=anchor_shop.total_alkalinity_ppm,
        cya_ppm=anchor_shop.cya_ppm,
        salt_ppm=anchor_shop.salt_ppm,
        total_hardness_ppm=anchor_shop.total_hardness_ppm or store.current_state.total_hardness_ppm,
        calcium_hardness_ppm=anchor_shop.calcium_hardness_ppm or store.current_state.calcium_hardness_ppm,
        magnesium_hardness_ppm=anchor_shop.magnesium_hardness_ppm or store.current_state.magnesium_hardness_ppm,
        phosphates_ppm=(
            anchor_shop.phosphates_ppm
            if anchor_shop.phosphates_ppm is not None
            else store.current_state.phosphates_ppm
        ),
        water_temp_c=anchor_temp,
    )

    total_days = (today - anchor_shop.date).days
    hist_weather = [
        seasonal_fallback_day(anchor_shop.date + timedelta(days=i)) for i in range(1, total_days + 1)
    ]

    anchor_ops = _ops_for_date(store, anchor_shop.date, config)
    dates = [anchor_shop.date]
    fcs = [curr.free_chlorine_ppm]
    phs = [curr.ph]
    temps = [curr.water_temp_c]
    weathers = [seasonal_fallback_day(anchor_shop.date)]
    covers = [anchor_ops.cover_on]

    blend_w = config.calibration.strip_state_blend
    for wday in hist_weather:
        day_ops = _ops_for_date(store, wday.date, config)
        day_doses = doses_by_date.get(wday.date, [])
        curr, _ = step_day(curr, wday, day_ops, config, store.calibration, day_doses)

        # Apply intermediate historical observations so modelled curve tracks reality
        if wday.date in temps_by_date:
            tr = temps_by_date[wday.date]
            tw = 0.65 if tr.pump_running else blend_w
            curr = curr.model_copy(
                update={"water_temp_c": round((1.0 - tw) * curr.water_temp_c + tw * tr.estimated_bulk_temp_c, 1)}
            )
        if wday.date in strips_by_date:
            sr = strips_by_date[wday.date]
            upd = {}
            if sr.free_chlorine_ppm is not None:
                upd["free_chlorine_ppm"] = round(
                    (1.0 - blend_w) * curr.free_chlorine_ppm + blend_w * sr.free_chlorine_ppm, 2
                )
            if sr.ph is not None:
                upd["ph"] = round((1.0 - blend_w) * curr.ph + blend_w * sr.ph, 2)
            if upd:
                curr = curr.model_copy(update=upd)
        if wday.date in shops_by_date and wday.date > anchor_shop.date:
            sh = shops_by_date[wday.date]
            curr = curr.model_copy(
                update={
                    "free_chlorine_ppm": sh.free_chlorine_ppm,
                    "ph": sh.ph,
                    "total_alkalinity_ppm": sh.total_alkalinity_ppm,
                    "cya_ppm": sh.cya_ppm,
                    "salt_ppm": sh.salt_ppm,
                    "water_temp_c": sh.water_temp_c if sh.water_temp_c is not None else curr.water_temp_c,
                }
            )

        dates.append(wday.date)
        fcs.append(curr.free_chlorine_ppm)
        phs.append(curr.ph)
        temps.append(curr.water_temp_c)
        weathers.append(wday)
        covers.append(day_ops.cover_on)

    # Align final historical point with current_estimated_state
    fcs[-1] = forecast.current_estimated_state.free_chlorine_ppm
    phs[-1] = forecast.current_estimated_state.ph
    temps[-1] = forecast.current_estimated_state.water_temp_c
    ops = _ops_for_date(store, today, config)

    trimmed = [
        (d, fc, ph, wt, w, cov)
        for d, fc, ph, wt, w, cov in zip(dates, fcs, phs, temps, weathers, covers)
        if d >= window_start
    ]
    if not trimmed:
        st = forecast.current_estimated_state
        return (
            [today],
            [st.free_chlorine_ppm],
            [st.ph],
            [st.water_temp_c],
            [seasonal_fallback_day(today)],
            [ops.cover_on],
        )

    return (
        [x[0] for x in trimmed],
        [x[1] for x in trimmed],
        [x[2] for x in trimmed],
        [x[3] for x in trimmed],
        [x[4] for x in trimmed],
        [x[5] for x in trimmed],
    )


def _format_dose_label(dose: DoseEvent) -> str:
    short_names = {
        "liquid_chlorine_12_5pct": "Liq Cl",
        "cal_hypo_70pct": "Gran Cl",
        "cal_hypo_65pct": "CalHypo",
        "hydrochloric_acid_32pct": "Acid",
        "sodium_bicarbonate": "Buffer",
        "soda_ash": "SodaAsh",
    }
    name = short_names.get(dose.chemical, dose.chemical)
    amt = int(dose.amount) if float(dose.amount).is_integer() else dose.amount
    return f"{name} {amt}{dose.unit}"


def generate_chemistry_chart(
    store: PoolStore,
    forecast: ForecastOutput,
    config: AppConfig,
    output_path: Path,
    dpi: int = 175,
) -> Path:
    """Generate a 4-panel high-DPI timeseries PNG chart and return its Path."""
    output_path.parent.mkdir(parents=True, exist_ok=True)

    today = forecast.current_estimated_state.as_of
    hist_dates, hist_fc, hist_ph, hist_temp, hist_weather, hist_cover = _build_historical_series(
        store, forecast, config, max_history_days=30
    )

    # Forecast series anchored at `today` so dashed lines connect smoothly to solid history
    fc_dates = [today] + [entry.date for entry in forecast.forecast]
    fc_pred = [forecast.current_estimated_state.free_chlorine_ppm] + [
        entry.state.free_chlorine_ppm for entry in forecast.forecast
    ]
    ph_pred = [forecast.current_estimated_state.ph] + [
        entry.state.ph for entry in forecast.forecast
    ]
    temp_pred = [forecast.current_estimated_state.water_temp_c] + [
        entry.state.water_temp_c for entry in forecast.forecast
    ]

    # Combined weather & cover timeline
    weather_by_date = {w.date: (w, cov) for w, cov in zip(hist_weather, hist_cover)}
    for entry in forecast.forecast:
        weather_by_date[entry.date] = (entry.weather, entry.operations.cover_on)
    all_dates = sorted(weather_by_date.keys())
    all_uv = [weather_by_date[d][0].uv_index_max for d in all_dates]
    all_tmax = [weather_by_date[d][0].temp_max_c for d in all_dates]
    all_cover = [weather_by_date[d][1] for d in all_dates]

    x_min = all_dates[0]
    x_max = all_dates[-1]

    shop_in_window = [s for s in store.shop_tests if x_min <= s.date <= x_max]
    strips_in_window = [s for s in store.strip_tests if x_min <= s.date <= x_max]
    temps_in_window = [t for t in store.temp_readings if x_min <= t.date <= x_max]
    cl_doses = [d for d in store.dose_events if x_min <= d.date <= x_max and d.chemical in CHLORINE_DOSE_KEYS]
    ph_doses = [d for d in store.dose_events if x_min <= d.date <= x_max and d.chemical in PH_DOSE_KEYS]

    ts_ref = forecast.last_synced_at or forecast.generated_at
    ts_awst = ts_ref.astimezone(AWST) if ts_ref.tzinfo else datetime.now(AWST)
    subtitle = (
        f"{config.pool.name} ({int(config.pool.volume_litres):,} L {config.pool.surface} • "
        f"{forecast.sanitiser_summary})  |  Updated: {ts_awst.strftime('%Y-%m-%d %H:%M AWST')}"
    )

    ops = forecast.operational_assumptions
    cover_label_name = "EnergyGuard SLA" if config.pool.cover_type == "energyguard_sla" else (
        "Solar Cover" if config.pool.cover_type == "standard_solar" else "Cover"
    )
    day_c = ops.cover_on
    night_c = ops.effective_cover_on_night
    if abs(day_c - night_c) > 0.01:
        cover_status = f"Day {day_c:.0%} / Night {night_c:.0%} ({cover_label_name})"
    elif day_c >= 0.99:
        cover_status = f"ON (100% • {cover_label_name})"
    elif day_c <= 0.01:
        cover_status = "OFF (0%)"
    else:
        cover_status = f"PARTIAL ({day_c:.0%} • {cover_label_name})"
    acid_str = f" | Auto Acid: {ops.auto_acid_doser_ml:.0f} mL/day" if ops.auto_acid_doser_ml > 0 else ""
    assumptions_banner = (
        f"Model Assumptions:  Cover: {cover_status}  |  "
        f"Chlorinator: {ops.swc_output_pct:.0f}%  |  "
        f"Pump Runtime: {ops.pump_hours:.1f} hr/day"
        f"{acid_str}"
    )

    plt.rcParams.update(
        {
            "font.family": "sans-serif",
            "font.size": 9.3,
            "axes.edgecolor": "#CCCCCC",
            "axes.linewidth": 0.8,
        }
    )
    fig, (ax_fc, ax_ph, ax_wt, ax_wx) = plt.subplots(
        4,
        1,
        figsize=(10.5, 11.8),
        sharex=True,
        gridspec_kw={"height_ratios": [1.1, 1.1, 1.1, 0.95], "hspace": 0.17},
    )
    fig.patch.set_facecolor("#FFFFFF")

    fig.suptitle(
        "Pool Chemistry & Thermal Trends — 7-Day Forecast",
        fontsize=14,
        fontweight="bold",
        color="#1A2B3C",
        y=0.980,
    )
    fig.text(0.5, 0.955, subtitle, ha="center", va="center", fontsize=8.8, color="#556677")
    fig.text(
        0.5,
        0.928,
        assumptions_banner,
        ha="center",
        va="center",
        fontsize=9.0,
        fontweight="bold",
        color="#1A365D",
        bbox=dict(boxstyle="round,pad=0.35", facecolor="#EBF4FF", edgecolor="#90CDF4", linewidth=0.9),
    )

    def _style_axis(ax, title: str, ylabel: str) -> None:
        ax.set_facecolor("#FAFBFC")
        ax.grid(True, linestyle="--", linewidth=0.5, color="#D8E0E8", alpha=0.85)
        ax.set_ylabel(ylabel, fontweight="bold", color="#2C3E50")
        ax.set_title(title, loc="left", fontsize=10.3, fontweight="bold", color="#1A2B3C", pad=5)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)

    # ------------------------------------------------------------------
    # Panel 1: Free Chlorine (ppm)
    # ------------------------------------------------------------------
    _style_axis(ax_fc, "1. Free Chlorine (FC)", "FC (ppm)")
    fc_lo, fc_hi = config.targets.free_chlorine_ppm
    ax_fc.axhspan(fc_lo, fc_hi, color="#2ECC71", alpha=0.14, label=f"Target ({fc_lo:.1f}–{fc_hi:.1f} ppm)")

    if len(hist_dates) > 1:
        ax_fc.plot(hist_dates, hist_fc, color="#0077B6", linewidth=2.2, label="Modelled (History)")
    ax_fc.plot(
        fc_dates,
        fc_pred,
        color="#0077B6",
        linewidth=2.2,
        linestyle="--",
        marker="o",
        markersize=3.5,
        label="Predicted (7-Day)",
    )

    if shop_in_window:
        ax_fc.scatter(
            [s.date for s in shop_in_window],
            [s.free_chlorine_ppm for s in shop_in_window],
            color="#023E8A",
            edgecolors="#FFFFFF",
            linewidths=1.0,
            s=65,
            zorder=5,
            label="Pool Assist Shop Test",
        )
    strip_fc = [s for s in strips_in_window if s.free_chlorine_ppm is not None]
    if strip_fc:
        ax_fc.scatter(
            [s.date for s in strip_fc],
            [s.free_chlorine_ppm for s in strip_fc],
            facecolors="none",
            edgecolors="#E76F51",
            linewidths=1.6,
            marker="^",
            s=65,
            zorder=5,
            label="Weekly Test Strip",
        )

    fc_ymax = max(5.5, max(hist_fc + fc_pred) * 1.18)
    ax_fc.set_ylim(0.0, fc_ymax)

    for dose in cl_doses:
        ax_fc.axvline(dose.date, color="#0096C7", linestyle=":", linewidth=1.1, alpha=0.75)
        ax_fc.annotate(
            _format_dose_label(dose),
            xy=(dose.date, fc_ymax * 0.94),
            xytext=(3, 0),
            textcoords="offset points",
            fontsize=7.5,
            color="#005F73",
            rotation=90,
            va="top",
            ha="left",
            bbox=dict(boxstyle="round,pad=0.15", fc="#E0F7FA", ec="none", alpha=0.85),
        )

    ax_fc.legend(loc="upper right", fontsize=8, frameon=True, facecolor="#FFFFFF", framealpha=0.9, ncol=2)

    # ------------------------------------------------------------------
    # Panel 2: pH
    # ------------------------------------------------------------------
    _style_axis(ax_ph, "2. pH Level", "pH")
    ph_lo, ph_hi = config.targets.ph
    ax_ph.axhspan(ph_lo, ph_hi, color="#2ECC71", alpha=0.14, label=f"Target ({ph_lo:.1f}–{ph_hi:.1f})")

    if len(hist_dates) > 1:
        ax_ph.plot(hist_dates, hist_ph, color="#7B2CBF", linewidth=2.2, label="Modelled (History)")
    ax_ph.plot(
        fc_dates,
        ph_pred,
        color="#7B2CBF",
        linewidth=2.2,
        linestyle="--",
        marker="o",
        markersize=3.5,
        label="Predicted (7-Day)",
    )

    if shop_in_window:
        ax_ph.scatter(
            [s.date for s in shop_in_window],
            [s.ph for s in shop_in_window],
            color="#3C096C",
            edgecolors="#FFFFFF",
            linewidths=1.0,
            s=65,
            zorder=5,
            label="Pool Assist Shop Test",
        )
    strip_ph = [s for s in strips_in_window if s.ph is not None]
    if strip_ph:
        ax_ph.scatter(
            [s.date for s in strip_ph],
            [s.ph for s in strip_ph],
            facecolors="none",
            edgecolors="#E76F51",
            linewidths=1.6,
            marker="^",
            s=65,
            zorder=5,
            label="Weekly Test Strip",
        )

    ph_vals = hist_ph + ph_pred + [s.ph for s in shop_in_window] + [s.ph for s in strip_ph if s.ph is not None]
    ph_ymin = min(6.9, min(ph_vals) - 0.15)
    ph_ymax = max(7.9, max(ph_vals) + 0.15)
    ax_ph.set_ylim(ph_ymin, ph_ymax)

    for dose in ph_doses:
        ax_ph.axvline(dose.date, color="#9D4EDD", linestyle=":", linewidth=1.1, alpha=0.75)
        ax_ph.annotate(
            _format_dose_label(dose),
            xy=(dose.date, ph_ymax - 0.04),
            xytext=(3, 0),
            textcoords="offset points",
            fontsize=7.5,
            color="#5A189A",
            rotation=90,
            va="top",
            ha="left",
            bbox=dict(boxstyle="round,pad=0.15", fc="#F3E8FF", ec="none", alpha=0.85),
        )

    ax_ph.legend(loc="upper right", fontsize=8, frameon=True, facecolor="#FFFFFF", framealpha=0.9, ncol=2)

    # ------------------------------------------------------------------
    # Panel 3: Water Temperature (°C) with 30 °C target line & actuals
    # ------------------------------------------------------------------
    _style_axis(ax_wt, "3. Water Temperature & Thermal Calibration", "Water Temp (°C)")
    wt_lo, wt_hi = config.targets.water_temp_c
    wt_mid = 0.5 * (wt_lo + wt_hi)
    ax_wt.axhspan(wt_lo, wt_hi, color="#2ECC71", alpha=0.14, label=f"Target ({wt_lo:.0f}–{wt_hi:.0f} °C)")
    ax_wt.axhline(wt_mid, color="#1B8A5A", linestyle=":", linewidth=1.3, label=f"{wt_mid:.0f} °C Ideal")

    if len(hist_dates) > 1:
        ax_wt.plot(hist_dates, hist_temp, color="#E63946", linewidth=2.2, label="Modelled Bulk (History)")
    ax_wt.plot(
        fc_dates,
        temp_pred,
        color="#E63946",
        linewidth=2.2,
        linestyle="--",
        marker="o",
        markersize=3.5,
        label="Predicted Bulk (7-Day)",
    )

    shop_temps = [s for s in shop_in_window if s.water_temp_c is not None]
    if shop_temps:
        ax_wt.scatter(
            [s.date for s in shop_temps],
            [s.water_temp_c for s in shop_temps],
            color="#9B2226",
            edgecolors="#FFFFFF",
            linewidths=1.0,
            s=65,
            zorder=5,
            label="Shop Temp",
        )

    if temps_in_window:
        ax_wt.scatter(
            [t.date for t in temps_in_window],
            [t.estimated_bulk_temp_c for t in temps_in_window],
            color="#2A9D8F",
            edgecolors="#FFFFFF",
            linewidths=1.0,
            s=68,
            zorder=6,
            label="Est. Bulk Temp",
        )
        stratified = [t for t in temps_in_window if t.stratification_offset_applied_c > 0]
        if stratified:
            ax_wt.scatter(
                [t.date for t in stratified],
                [t.raw_surface_reading_c for t in stratified],
                facecolors="none",
                edgecolors="#F4A261",
                linewidths=1.5,
                marker="D",
                s=52,
                zorder=5,
                label="Raw Surface (100mm)",
            )

    wt_vals = (
        hist_temp
        + temp_pred
        + [s.water_temp_c for s in shop_temps if s.water_temp_c is not None]
        + [t.estimated_bulk_temp_c for t in temps_in_window]
        + [t.raw_surface_reading_c for t in temps_in_window]
        + [wt_lo, wt_hi]
    )
    ax_wt.set_ylim(min(17.0, min(wt_vals) - 1.5), max(33.5, max(wt_vals) + 1.8))
    ax_wt.legend(loc="lower right", fontsize=7.8, frameon=True, facecolor="#FFFFFF", framealpha=0.9, ncol=3)

    # ------------------------------------------------------------------
    # Panel 4: Weather Drivers (Max UV Index + Max Temp) & Pool Cover Shading
    # ------------------------------------------------------------------
    _style_axis(ax_wx, "4. Booragoon Weather Drivers & Pool Cover", "Max UV Index")
    ax_temp = ax_wx.twinx()
    ax_temp.spines["top"].set_visible(False)
    ax_temp.set_ylabel("Max Temp (°C)", fontweight="bold", color="#D62828")

    has_cover_days = any(c > 0.0 for c in all_cover)
    for d, cov in zip(all_dates, all_cover):
        if cov > 0.0:
            left = d - timedelta(hours=12)
            right = d + timedelta(hours=12)
            ax_wx.axvspan(left, right, color="#4895EF", alpha=min(0.28, 0.10 + 0.18 * cov), zorder=1)

    line_uv = ax_wx.plot(
        all_dates,
        all_uv,
        color="#F77F00",
        linewidth=2.0,
        marker="s",
        markersize=4,
        label="Max UV Index",
        zorder=4,
    )
    line_temp = ax_temp.plot(
        all_dates,
        all_tmax,
        color="#D62828",
        linewidth=2.0,
        linestyle="-.",
        marker="o",
        markersize=3.8,
        label="Max Ambient Temp (°C)",
        zorder=4,
    )

    ax_wx.set_ylim(0, max(16.8, max(all_uv) + 2.5))
    ax_temp.set_ylim(min(15.0, min(all_tmax) - 3.0), max(42.0, max(all_tmax) + 3.5))

    handles = line_uv + line_temp
    if has_cover_days:
        handles.append(mpatches.Patch(color="#4895EF", alpha=0.25, label="Pool Cover On"))
    ax_wx.legend(
        handles=handles,
        loc="lower right",
        fontsize=8,
        frameon=True,
        facecolor="#FFFFFF",
        framealpha=0.9,
        ncol=3 if has_cover_days else 2,
    )

    # ------------------------------------------------------------------
    # Shared "Today" Vertical Reference Line & Clean Date Formatting
    # ------------------------------------------------------------------
    for idx, ax in enumerate((ax_fc, ax_ph, ax_wt, ax_wx)):
        ax.axvline(today, color="#495057", linestyle=":", linewidth=1.4, zorder=3)
        if idx == 0:
            ax.annotate(
                "Today",
                xy=(today, fc_ymax * 0.96),
                xytext=(4, 0),
                textcoords="offset points",
                fontsize=8.2,
                fontweight="bold",
                color="#495057",
                va="top",
            )

    ax_wx.xaxis.set_major_formatter(mdates.DateFormatter("%d %b"))
    total_span = (x_max - x_min).days
    interval = 1 if total_span <= 10 else (2 if total_span <= 20 else 4)
    ax_wx.xaxis.set_major_locator(mdates.DayLocator(interval=interval))
    plt.setp(ax_wx.get_xticklabels(), rotation=25, ha="right", fontsize=8.8)

    ax_wx.set_xlim(x_min - timedelta(hours=10), x_max + timedelta(hours=10))

    fig.subplots_adjust(left=0.08, right=0.92, top=0.892, bottom=0.062)
    fig.savefig(output_path, dpi=dpi)
    plt.close(fig)
    return output_path
