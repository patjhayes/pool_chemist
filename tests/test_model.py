"""Unit and integration tests for pool_chemist."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from pool_chemist.calibration import ingest_dose_event, ingest_shop_test, ingest_strip_test
from pool_chemist.chemistry import apply_dose_event, salinity_output_factor, step_day
from pool_chemist.models import (
    CalibrationState,
    DoseEvent,
    OperationalDay,
    ShopTestRecord,
    StripTestRecord,
    WeatherDay,
)
from pool_chemist.storage import load_config, load_store
from pool_chemist.weather import get_weather_series

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.yaml"
STATE_PATH = ROOT / "data" / "pool_state.json"
SAMPLE_WEATHER = ROOT / "data" / "sample_weather.csv"


def test_madimack_inverchlor_salinity_curve():
    cfg = load_config(CONFIG_PATH)
    san = cfg.sanitiser

    # Default model 20 -> 20 g/hr at 3,000 ppm, 9 g/hr at 1,200 ppm
    assert san.effective_rated_g_per_hr == 20.0
    assert salinity_output_factor(3000.0, san) == pytest.approx(1.0)
    assert salinity_output_factor(3566.0, san) == pytest.approx(1.0)
    assert salinity_output_factor(6000.0, san) == pytest.approx(1.0)
    assert salinity_output_factor(1200.0, san) == pytest.approx(0.45)
    assert san.effective_rated_g_per_hr * salinity_output_factor(1200.0, san) == pytest.approx(9.0)
    # Midpoint 2,100 ppm -> halfway between 0.45 and 1.0 = 0.725 (14.5 g/hr)
    assert salinity_output_factor(2100.0, san) == pytest.approx(0.725)
    # Out of operating range -> 0.0
    assert salinity_output_factor(1100.0, san) == 0.0
    assert salinity_output_factor(6500.0, san) == 0.0


def test_cover_uv_protection_dynamics():
    cfg = load_config(CONFIG_PATH)
    store = load_store(STATE_PATH)
    state = store.current_state.model_copy(update={"free_chlorine_ppm": 3.0, "total_chlorine_ppm": 3.14})
    wday = WeatherDay(date=date(2026, 12, 24), uv_index_max=11.5, temp_max_c=32.0, temp_min_c=18.0, rainfall_mm=0.0)
    cal = CalibrationState()

    # Uncovered vs covered: cover cuts UV loss dramatically -> higher end FC
    ops_open = OperationalDay(pump_hours=8.0, swc_output_pct=50.0, cover_on=0.0)
    ops_cov = OperationalDay(pump_hours=8.0, swc_output_pct=50.0, cover_on=1.0)

    st_open, br_open = step_day(state, wday, ops_open, cfg, cal)
    st_cov, br_cov = step_day(state, wday, ops_cov, cfg, cal)

    assert br_cov.fc_uv_loss_ppm < br_open.fc_uv_loss_ppm * 0.35
    assert st_cov.free_chlorine_ppm > st_open.free_chlorine_ppm


def test_day_on_night_off_cover_physics():
    cfg = load_config(CONFIG_PATH)
    store = load_store(STATE_PATH)
    state = store.current_state.model_copy(
        update={"free_chlorine_ppm": 3.0, "total_chlorine_ppm": 3.1, "water_temp_c": 32.0}
    )
    wday = WeatherDay(date=date(2026, 12, 31), uv_index_max=12.0, temp_max_c=34.0, temp_min_c=16.0, rainfall_mm=0.0)
    cal = CalibrationState()

    ops_both_on = OperationalDay(pump_hours=6.0, swc_output_pct=50.0, cover_on=1.0, cover_on_night=1.0)
    ops_day_on_night_off = OperationalDay(pump_hours=6.0, swc_output_pct=50.0, cover_on=1.0, cover_on_night=0.0)
    ops_both_off = OperationalDay(pump_hours=6.0, swc_output_pct=50.0, cover_on=0.0, cover_on_night=0.0)

    st_on, br_on = step_day(state, wday, ops_both_on, cfg, cal)
    st_split, br_split = step_day(state, wday, ops_day_on_night_off, cfg, cal)
    st_off, br_off = step_day(state, wday, ops_both_off, cfg, cal)

    # Day ON / Night OFF cools water significantly vs Both ON
    assert st_split.water_temp_c < st_on.water_temp_c - 1.0
    # Preserves daytime UV shielding (same UV decay as Both ON, much less than Both OFF)
    assert br_split.fc_uv_loss_ppm < br_off.fc_uv_loss_ppm * 0.35
    # Evaporation sits strictly between Both ON (~2%) and Both OFF (100%)
    assert br_on.evaporation_litres < br_split.evaporation_litres < br_off.evaporation_litres


def test_auto_acid_doser_and_ph_drift():
    cfg = load_config(CONFIG_PATH)
    store = load_store(STATE_PATH)
    wday = WeatherDay(date=date(2026, 12, 24), uv_index_max=10.0, temp_max_c=30.0, temp_min_c=17.0, rainfall_mm=0.0)
    cal = CalibrationState()

    ops_no_acid = OperationalDay(pump_hours=8.0, swc_output_pct=70.0, auto_acid_doser_ml=0.0)
    ops_with_acid = OperationalDay(pump_hours=8.0, swc_output_pct=70.0, auto_acid_doser_ml=150.0)

    st_no, br_no = step_day(store.current_state, wday, ops_no_acid, cfg, cal)
    st_ac, br_ac = step_day(store.current_state, wday, ops_with_acid, cfg, cal)

    assert br_no.ph_swc_delta > 0
    assert br_no.ph_co2_delta > 0
    assert st_no.ph > store.current_state.ph
    assert br_ac.ph_acid_delta < 0
    assert st_ac.ph < st_no.ph


def test_rainfall_dilutes_conservative_species():
    cfg = load_config(CONFIG_PATH)
    store = load_store(STATE_PATH)
    ops = OperationalDay(pump_hours=6.0, swc_output_pct=50.0)
    cal = CalibrationState()

    dry = WeatherDay(date=date(2026, 12, 24), uv_index_max=10.0, temp_max_c=28.0, temp_min_c=16.0, rainfall_mm=0.0)
    storm = WeatherDay(date=date(2026, 12, 24), uv_index_max=5.0, temp_max_c=22.0, temp_min_c=15.0, rainfall_mm=50.0)

    st_dry, _ = step_day(store.current_state, dry, ops, cfg, cal)
    st_storm, _ = step_day(store.current_state, storm, ops, cfg, cal)

    assert st_storm.salt_ppm < st_dry.salt_ppm
    assert st_storm.cya_ppm < st_dry.cya_ppm
    assert st_storm.calcium_hardness_ppm < st_dry.calcium_hardness_ppm


def test_chemical_dosing_20kl_stoichiometry():
    cfg = load_config(CONFIG_PATH)
    store = load_store(STATE_PATH)
    # 400 mL of 12.5% liquid chlorine in 20,000 L -> +2.5 ppm FC
    dose = DoseEvent(date=date(2026, 12, 23), chemical="liquid_chlorine_12_5pct", amount=400.0, unit="mL")
    updated = apply_dose_event(store.current_state, dose, cfg)
    assert updated.free_chlorine_ppm == pytest.approx(store.current_state.free_chlorine_ppm + 2.5, abs=0.02)

    # 1.5 kg of 77% calcium chloride in 20,000 L -> +52.5 ppm CH
    ch_dose = DoseEvent(date=date(2026, 12, 23), chemical="calcium_chloride_77pct", amount=1.5, unit="kg")
    updated_ch = apply_dose_event(store.current_state, ch_dose, cfg)
    assert updated_ch.calcium_hardness_ppm == pytest.approx(store.current_state.calcium_hardness_ppm + 52.5, abs=0.2)


def test_strip_soft_validation_and_shop_hard_reset():
    from datetime import timedelta

    cfg = load_config(CONFIG_PATH)
    store = load_store(STATE_PATH)
    base_date = store.current_state.as_of
    strip_date = base_date + timedelta(days=3)
    shop_date = base_date + timedelta(days=7)

    # Soft validation via strip 3 days later
    strip = StripTestRecord(date=strip_date, free_chlorine_ppm=1.0, ph=7.5)
    store, predicted = ingest_strip_test(
        store, strip, cfg, weather_file=SAMPLE_WEATHER, allow_network=False
    )
    assert store.current_state.as_of == strip_date
    # Blended FC should lie strictly between predicted and strip reading (if they differ)
    if abs(predicted.free_chlorine_ppm - 1.0) > 0.05:
        lo, hi = sorted([predicted.free_chlorine_ppm, 1.0])
        assert lo <= store.current_state.free_chlorine_ppm <= hi

    # Hard reset via shop test 7 days later
    shop = ShopTestRecord(
        date=shop_date,
        source="Pool Assist",
        free_chlorine_ppm=2.8,
        total_chlorine_ppm=2.9,
        ph=7.4,
        total_alkalinity_ppm=95.0,
        cya_ppm=36.0,
        salt_ppm=3450.0,
        calcium_hardness_ppm=215.0,
        magnesium_hardness_ppm=46.0,
        phosphates_ppm=0.15,
        water_temp_c=23.5,
    )
    store, _ = ingest_shop_test(
        store, shop, cfg, weather_file=SAMPLE_WEATHER, allow_network=False
    )
    assert store.current_state.as_of == shop_date
    assert store.current_state.free_chlorine_ppm == 2.8
    assert store.current_state.salt_ppm == 3450.0
    assert store.current_state.calcium_hardness_ppm == 215.0
    assert store.next_shop_test_due == shop_date + timedelta(days=28)


def test_offline_weather_csv_and_seasonal_fallback():
    cfg = load_config(CONFIG_PATH)
    series, source = get_weather_series(
        cfg.pool.location,
        start_date=date(2026, 12, 24),
        num_days=7,
        weather_file=SAMPLE_WEATHER,
        allow_network=False,
    )
    assert len(series) == 7
    assert "sample_weather.csv" in source

    series_fb, source_fb = get_weather_series(
        cfg.pool.location,
        start_date=date(2026, 12, 24),
        num_days=7,
        weather_file=None,
        allow_network=False,
    )
    assert len(series_fb) == 7
    assert "booragoon-seasonal-fallback" in source_fb


def test_bom_xml_forecast_parser():
    from pool_chemist.weather import parse_bom_forecast_xml

    sample_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <product version="1.7">
      <forecast>
        <area aac="WA_ME001" description="Perth" type="metropolitan">
          <forecast-period index="0" start-time-local="2026-12-23T00:00:00+08:00">
            <text type="uv_alert">Sun protection 7:50am to 4:40pm, UV Index predicted to reach 14 [Extreme]</text>
          </forecast-period>
        </area>
        <area aac="WA_PT053" description="Perth" type="location">
          <forecast-period index="0" start-time-local="2026-12-23T07:00:00+08:00">
            <element type="forecast_icon_code">1</element>
            <element type="air_temperature_maximum">34</element>
            <text type="probability_of_precipitation">0%</text>
          </forecast-period>
          <forecast-period index="1" start-time-local="2026-12-24T00:00:00+08:00">
            <element type="forecast_icon_code">3</element>
            <element type="air_temperature_minimum">22</element>
            <element type="air_temperature_maximum">38</element>
            <element type="precipitation_range">2 to 6 mm</element>
            <text type="probability_of_precipitation">50%</text>
          </forecast-period>
        </area>
      </forecast>
    </product>"""

    days = parse_bom_forecast_xml(sample_xml)
    d0 = days[date(2026, 12, 23)]
    d1 = days[date(2026, 12, 24)]

    assert d0.source == "bom:IDW12300"
    assert d0.uv_index_max == pytest.approx(14.0)
    assert d0.temp_max_c == pytest.approx(34.0)
    assert d0.rainfall_mm == 0.0

    # Partly cloudy (icon 3 -> 0.85x of 14.0 = 11.9) and midpoint 4mm * 50% = 2.0mm
    assert d1.uv_index_max == pytest.approx(11.9)
    assert d1.temp_max_c == pytest.approx(38.0)
    assert d1.temp_min_c == pytest.approx(22.0)
    assert d1.rainfall_mm == pytest.approx(2.0)


def test_energyguard_sla_physics_and_evaporation_litres():
    cfg = load_config(CONFIG_PATH)
    store = load_store(STATE_PATH)

    assert cfg.pool.length_m == pytest.approx(7.56)
    assert cfg.pool.width_m == pytest.approx(3.52)
    assert cfg.pool.surface_area_m2 == pytest.approx(26.61)
    assert cfg.pool.cover_type == "energyguard_sla"

    state = store.current_state.model_copy(update={"free_chlorine_ppm": 3.0, "water_temp_c": 24.0})
    sunny = WeatherDay(
        date=date(2026, 12, 24), uv_index_max=12.0, temp_max_c=34.0, temp_min_c=18.0, rainfall_mm=0.0
    )
    cal = CalibrationState()

    st_open, br_open = step_day(state, sunny, OperationalDay(pump_hours=6.0, swc_output_pct=50.0, cover_on=0.0), cfg, cal)
    st_sla, br_sla = step_day(state, sunny, OperationalDay(pump_hours=6.0, swc_output_pct=50.0, cover_on=1.0), cfg, cal)

    # Evaporation reduced by ~98% and reported in litres using 26.61 m^2
    assert br_open.evaporation_litres == pytest.approx(br_open.evaporation_mm * 26.61, abs=0.5)
    assert br_sla.evaporation_mm == pytest.approx(br_open.evaporation_mm * 0.02, abs=0.02)
    assert br_sla.evaporation_litres < br_open.evaporation_litres * 0.03

    # UV chlorine decay reduced by ~90% -> much lower UV loss & higher FC
    assert br_sla.fc_uv_loss_ppm < br_open.fc_uv_loss_ppm * 0.25

    # Daytime IR solar gain (+1.5 to +2.5 C/day) + 70% overnight heat-loss cut -> significantly warmer water
    assert st_sla.water_temp_c - state.water_temp_c >= 1.5
    assert st_sla.water_temp_c > st_open.water_temp_c + 2.0


def test_daily_cover_advice_branches():
    from pool_chemist.recommender import compute_daily_cover_advice

    cfg = load_config(CONFIG_PATH)
    store = load_store(STATE_PATH)
    cal = CalibrationState()
    ops = OperationalDay(pump_hours=6.0, swc_output_pct=50.0, cover_on=0.0)

    assert cfg.targets.water_temp_c == (29.0, 31.0)
    assert cfg.targets.water_temp_vent_overnight_c == 32.0

    hot_sunny = WeatherDay(date=date(2026, 12, 24), uv_index_max=13.0, temp_max_c=35.0, temp_min_c=20.0, rainfall_mm=0.0)
    cool_cloudy = WeatherDay(date=date(2026, 12, 24), uv_index_max=4.0, temp_max_c=22.0, temp_min_c=14.0, rainfall_mm=0.0)

    # 1. Cool water (<29 C) -> ON
    st_cool = store.current_state.model_copy(update={"water_temp_c": 26.5})
    _, br = step_day(st_cool, hot_sunny, ops, cfg, cal)
    advice, _ = compute_daily_cover_advice(st_cool, hot_sunny, br, cfg)
    assert advice == "ON"

    # 2. Hot water (>32 C) on high-UV day -> ON_DAY_OFF_NIGHT
    st_hot = store.current_state.model_copy(update={"water_temp_c": 32.5})
    advice, _ = compute_daily_cover_advice(st_hot, hot_sunny, br, cfg)
    assert advice == "ON_DAY_OFF_NIGHT"

    # 3. Hot water (>32 C) on low-UV/cool day -> OFF
    advice, _ = compute_daily_cover_advice(st_hot, cool_cloudy, br, cfg)
    assert advice == "OFF"


def test_stratification_offset_and_thermal_calibration():
    from pool_chemist.calibration import ingest_temp_reading
    from pool_chemist.chemistry import estimate_bulk_temp_c

    cfg = load_config(CONFIG_PATH)
    assert cfg.thermometer.depth_mm == 100.0
    assert cfg.thermometer.stratification_bias_c == pytest.approx(2.5)

    # Pump OFF + cover ON during afternoon -> -2.5 C stratification offset
    bulk, offset = estimate_bulk_temp_c(31.5, pump_running=False, cover_on=1.0, config=cfg, time_of_day="afternoon")
    assert offset == pytest.approx(2.5)
    assert bulk == pytest.approx(29.0)

    # Pump RUNNING -> 0.0 C offset (bulk mixed water)
    bulk_mix, offset_mix = estimate_bulk_temp_c(29.2, pump_running=True, cover_on=1.0, config=cfg, time_of_day="afternoon")
    assert offset_mix == 0.0
    assert bulk_mix == pytest.approx(29.2)

    # Evening (not daytime) -> 0.0 C offset
    bulk_eve, offset_eve = estimate_bulk_temp_c(28.5, pump_running=False, cover_on=1.0, config=cfg, time_of_day="evening")
    assert offset_eve == 0.0
    assert bulk_eve == pytest.approx(28.5)

    # Thermal calibration ingestion: logs both raw & bulk temp and nudges thermal_gain_multiplier
    store = load_store(STATE_PATH)
    initial_temp_count = len(store.temp_readings)
    old_tg = store.calibration.thermal_gain_multiplier
    store, rec, predicted = ingest_temp_reading(
        store=store,
        reading_c=36.5,
        obs_date=date(2026, 12, 26),
        config=cfg,
        pump_running=False,
        cover_on=1.0,
        time_of_day="afternoon",
        notes="Floating thermometer check",
        weather_file=SAMPLE_WEATHER,
        allow_network=False,
    )
    assert rec.raw_surface_reading_c == pytest.approx(36.5)
    assert rec.estimated_bulk_temp_c == pytest.approx(34.0)
    assert rec.stratification_offset_applied_c == pytest.approx(2.5)
    assert len(store.temp_readings) == initial_temp_count + 1
    assert store.calibration.thermal_gain_multiplier != old_tg


def test_hourly_uv_western_shade_and_bather_demand():
    from pool_chemist.chemistry import effective_uv_exposure_factor

    cfg = load_config(CONFIG_PATH)
    uv_red = cfg.model_parameters.energyguard_sla_uv_reduction  # 0.90

    ops_full_cover = OperationalDay(pump_hours=6.0, swc_output_pct=35.0, cover_on=1.0)
    ops_4pm_swim = OperationalDay(
        pump_hours=6.0, swc_output_pct=35.0, cover_on=1.0, cover_off_windows=["16:00-17:30"]
    )
    ops_noon_swim = OperationalDay(
        pump_hours=6.0, swc_output_pct=35.0, cover_on=1.0, cover_off_windows=["11:30-13:00"]
    )

    f_cov = effective_uv_exposure_factor(ops_full_cover, uv_red, cfg)
    f_4pm = effective_uv_exposure_factor(ops_4pm_swim, uv_red, cfg)
    f_noon = effective_uv_exposure_factor(ops_noon_swim, uv_red, cfg)

    # 4:00-5:30 PM shaded swim adds barely any UV (<0.03) compared to full cover
    assert f_4pm - f_cov < 0.03
    # Same 1.5h duration at midday (11:30-13:00) adds >5x more UV than 16:00-17:30 shaded swim
    assert (f_noon - f_cov) > 5.0 * (f_4pm - f_cov)

    # Bather load (6 swimmers x 1.5 hr = 9 bather-hours) consumes significant FC
    store = load_store(STATE_PATH)
    st = store.current_state.model_copy(update={"free_chlorine_ppm": 4.0})
    wday = WeatherDay(date=date(2026, 12, 26), uv_index_max=12.0, temp_max_c=31.0, temp_min_c=19.0, rainfall_mm=0.0)
    cal = CalibrationState()

    st_no_swim, _ = step_day(st, wday, ops_4pm_swim, cfg, cal)
    st_6_swimmers, _ = step_day(
        st, wday, ops_4pm_swim.model_copy(update={"bather_hours": 9.0}), cfg, cal
    )
    assert st_no_swim.free_chlorine_ppm - st_6_swimmers.free_chlorine_ppm >= 1.5




