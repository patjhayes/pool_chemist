"""Pydantic data models for pool_chemist configuration, state, logs, and forecast output."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Dict, List, Literal, Optional, Tuple, Union

from pydantic import BaseModel, Field, field_validator


# ---------------------------------------------------------------------------
# Configuration Models
# ---------------------------------------------------------------------------

class LocationConfig(BaseModel):
    suburb: str = "Booragoon, WA"
    postcode: str = "6154"
    latitude: float = -32.036
    longitude: float = 115.833
    timezone: str = "Australia/Perth"
    bom_product_id: str = "IDW12300"
    bom_location_aac: str = "WA_PT053"  # Perth (nearest BOM metro town forecast to Booragoon)
    bom_metro_aac: str = "WA_ME001"     # Perth Metropolitan Area (includes official UV alert)


class ShadeConfig(BaseModel):
    western_shade_start_hour_awst: float = 15.5
    western_shade_full_hour_awst: float = 16.5
    full_shade_uv_reduction: float = 0.80


class PoolConfig(BaseModel):
    name: str = "Booragoon 20kL Fibreglass Pool"
    volume_litres: float = 20000.0
    length_m: float = 7.56
    width_m: float = 3.52
    avg_depth_metres: float = 1.40
    surface: str = "fibreglass"
    cover_type: Literal["energyguard_sla", "standard_solar", "none"] = "energyguard_sla"
    shade: ShadeConfig = Field(default_factory=ShadeConfig)
    location: LocationConfig = Field(default_factory=LocationConfig)

    @property
    def surface_area_m2(self) -> float:
        return round(self.length_m * self.width_m, 2)


class SanitiserConfig(BaseModel):
    brand: str = "Madimack"
    model_family: str = "InverCHLOR"
    inverchlor_model: int = 200
    rated_g_per_hr: Optional[float] = None
    model_ratings_g_per_hr: Dict[int, float] = Field(
        default_factory=lambda: {
            10: 10.0,
            20: 20.0,
            30: 30.0,
            40: 40.0,
            100: 10.0,
            200: 20.0,
            300: 30.0,
            400: 40.0,
        }
    )
    mineral_blend: bool = False
    recommended_salt_ppm: float = 3000.0
    mineral_recommended_salt_ppm: float = 4200.0
    min_operating_salt_ppm: float = 1200.0
    max_operating_salt_ppm: float = 6000.0
    low_salt_output_fraction: float = 0.45
    auto_acid_doser_ml_per_day: float = 0.0

    @property
    def effective_rated_g_per_hr(self) -> float:
        if self.rated_g_per_hr is not None:
            return float(self.rated_g_per_hr)
        if self.inverchlor_model not in self.model_ratings_g_per_hr:
            raise ValueError(
                f"Unsupported inverchlor_model={self.inverchlor_model}. "
                f"Choose from {sorted(self.model_ratings_g_per_hr)} or set rated_g_per_hr."
            )
        return float(self.model_ratings_g_per_hr[self.inverchlor_model])

    @property
    def target_salt_ppm(self) -> float:
        return (
            self.mineral_recommended_salt_ppm
            if self.mineral_blend
            else self.recommended_salt_ppm
        )


class OperationsDefaults(BaseModel):
    pump_hours: float = 6.0
    swc_output_pct: float = 50.0
    cover_on: Union[bool, float] = 1.0
    cover_on_night: Optional[Union[bool, float]] = None


class TargetRanges(BaseModel):
    free_chlorine_ppm: Tuple[float, float] = (2.0, 4.0)
    total_chlorine_ppm: Tuple[float, float] = (2.0, 4.0)
    combined_chlorine_ppm: Tuple[float, float] = (0.0, 0.2)
    ph: Tuple[float, float] = (7.2, 7.6)
    total_alkalinity_ppm: Tuple[float, float] = (80.0, 120.0)
    cya_ppm: Tuple[float, float] = (30.0, 50.0)
    salt_ppm: Tuple[float, float] = (2700.0, 3500.0)
    salt_operating_ppm: Tuple[float, float] = (1200.0, 6000.0)
    total_hardness_ppm: Tuple[float, float] = (100.0, 200.0)
    calcium_hardness_ppm: Tuple[float, float] = (200.0, 275.0)
    phosphates_ppm: Tuple[float, float] = (0.0, 0.2)
    water_temp_c: Tuple[float, float] = (29.0, 31.0)
    water_temp_vent_overnight_c: float = 32.0


class ThermometerConfig(BaseModel):
    depth_mm: float = 100.0
    stratification_bias_c: float = 2.5
    time_of_day_factors: Dict[str, float] = Field(
        default_factory=lambda: {"morning": 0.4, "afternoon": 1.0, "evening": 0.0}
    )


class ModelParameters(BaseModel):
    base_uv_decay_per_uv_index: float = 0.34
    cya_shield_factor: float = 0.145
    cover_uv_reduction: float = 0.85
    energyguard_sla_uv_reduction: float = 0.90
    base_organic_demand_ppm_per_day: float = 0.45
    thermal_q10: float = 2.0
    phosphate_demand_ppm_per_ppm: float = 0.85
    bather_fc_demand_ppm_per_bather_hour: float = 0.25
    ph_rise_per_100g_cl2: float = 0.065
    base_co2_ph_rise_per_day: float = 0.045
    cover_outgassing_reduction: float = 0.35
    base_evap_mm_per_day_at_25c: float = 4.5
    evap_temp_slope_mm_per_c: float = 0.28
    cover_evap_reduction: float = 0.85
    energyguard_sla_evap_reduction: float = 0.98
    daily_splash_dilution_fraction: float = 0.0005
    water_temp_alpha: float = 0.18
    cover_temp_bonus_c: float = 1.5
    energyguard_sla_max_solar_gain_c: float = 2.35
    energyguard_sla_overnight_loss_reduction: float = 0.70
    overnight_heat_loss_coeff: float = 0.16


class ChemicalSpec(BaseModel):
    label: str
    unit: str
    fc_ppm_per_100ml_per_10kl: float = 0.0
    fc_ppm_per_100g_per_10kl: float = 0.0
    ph_delta_per_100ml_per_10kl: float = 0.0
    ph_delta_per_100g_per_10kl: float = 0.0
    ta_ppm_per_100ml_per_10kl: float = 0.0
    ta_ppm_per_100g_per_10kl: float = 0.0
    cya_ppm_per_100g_per_10kl: float = 0.0
    calcium_hardness_ppm_per_100g_per_10kl: float = 0.0
    salt_ppm_per_100ml_per_10kl: float = 0.0
    salt_ppm_per_100g_per_10kl: float = 0.0
    phosphates_ppm_per_100ml_per_10kl: float = 0.0


class CalibrationConfig(BaseModel):
    strip_learning_rate: float = 0.15
    shop_learning_rate: float = 0.35
    strip_state_blend: float = 0.35
    multiplier_bounds: Tuple[float, float] = (0.4, 2.5)


class GoogleDriveFoldersConfig(BaseModel):
    inbox_id: str = "1zS7nuRP3gnWhtVLaT-Qihznuf9-QZI1d"
    processed_id: str = "1SIpS3NJG4CE6e2P53CV61pWrdfkRaBc7"
    output_id: str = "19yPCQ_IQMoF1ieRN4TkC4yZzTFYD66n3"


class GoogleDriveConfig(BaseModel):
    auth_mode: Literal["oauth", "service_account"] = "oauth"
    client_secrets_path: str = "secrets/client_secret.json"
    token_path: str = "secrets/token.json"
    credentials_path: str = "secrets/service_account.json"
    folders: GoogleDriveFoldersConfig = Field(default_factory=GoogleDriveFoldersConfig)


class AppConfig(BaseModel):
    pool: PoolConfig = Field(default_factory=PoolConfig)
    sanitiser: SanitiserConfig = Field(default_factory=SanitiserConfig)
    operations_defaults: OperationsDefaults = Field(default_factory=OperationsDefaults)
    targets: TargetRanges = Field(default_factory=TargetRanges)
    thermometer: ThermometerConfig = Field(default_factory=ThermometerConfig)
    model_parameters: ModelParameters = Field(default_factory=ModelParameters)
    chemicals: Dict[str, ChemicalSpec] = Field(default_factory=dict)
    calibration: CalibrationConfig = Field(default_factory=CalibrationConfig)
    google_drive: GoogleDriveConfig = Field(default_factory=GoogleDriveConfig)


# ---------------------------------------------------------------------------
# Runtime State & Inputs
# ---------------------------------------------------------------------------

class WaterState(BaseModel):
    as_of: date
    free_chlorine_ppm: float
    total_chlorine_ppm: float
    combined_chlorine_ppm: float = 0.0
    ph: float
    total_alkalinity_ppm: float
    cya_ppm: float
    salt_ppm: float
    total_hardness_ppm: float
    calcium_hardness_ppm: float
    magnesium_hardness_ppm: float
    phosphates_ppm: float
    water_temp_c: float = 21.0


class WeatherDay(BaseModel):
    date: date
    uv_index_max: float = Field(ge=0.0)
    temp_max_c: float
    temp_min_c: float
    rainfall_mm: float = Field(default=0.0, ge=0.0)
    source: str = "open-meteo"

    @property
    def temp_mean_c(self) -> float:
        return 0.5 * (self.temp_max_c + self.temp_min_c)


class OperationalDay(BaseModel):
    pump_hours: float = Field(ge=0.0, le=24.0)
    swc_output_pct: float = Field(ge=0.0, le=100.0)
    cover_on: float = Field(default=0.0, ge=0.0, le=1.0)
    cover_on_night: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    auto_acid_doser_ml: float = Field(default=0.0, ge=0.0)
    cover_off_windows: List[str] = Field(default_factory=list)
    bather_hours: float = Field(default=0.0, ge=0.0)

    @field_validator("cover_on", mode="before")
    @classmethod
    def _coerce_cover_on(cls, v: Union[bool, int, float]) -> float:
        if isinstance(v, bool):
            return 1.0 if v else 0.0
        return float(v)

    @field_validator("cover_on_night", mode="before")
    @classmethod
    def _coerce_cover_on_night(cls, v: Optional[Union[bool, int, float]]) -> Optional[float]:
        if v is None:
            return None
        if isinstance(v, bool):
            return 1.0 if v else 0.0
        return float(v)

    @property
    def effective_cover_on_night(self) -> float:
        return self.cover_on if self.cover_on_night is None else self.cover_on_night


class CalibrationState(BaseModel):
    uv_decay_multiplier: float = 1.0
    ph_drift_multiplier: float = 1.0
    thermal_demand_multiplier: float = 1.0
    thermal_gain_multiplier: float = 1.0
    last_calibrated: Optional[date] = None
    notes: List[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Logged Events
# ---------------------------------------------------------------------------

class ShopTestRecord(BaseModel):
    date: date
    source: str = "Pool Assist"
    free_chlorine_ppm: float
    total_chlorine_ppm: Optional[float] = None
    combined_chlorine_ppm: Optional[float] = None
    ph: float
    total_alkalinity_ppm: float
    cya_ppm: float
    salt_ppm: float
    total_hardness_ppm: Optional[float] = None
    calcium_hardness_ppm: Optional[float] = None
    magnesium_hardness_ppm: Optional[float] = None
    phosphates_ppm: Optional[float] = None
    water_temp_c: Optional[float] = None
    notes: Optional[str] = None


class StripTestRecord(BaseModel):
    date: date
    free_chlorine_ppm: Optional[float] = None
    ph: Optional[float] = None
    total_alkalinity_ppm: Optional[float] = None
    cya_ppm: Optional[float] = None
    salt_ppm: Optional[float] = None
    total_hardness_ppm: Optional[float] = None
    water_temp_c: Optional[float] = None
    pump_running: Optional[bool] = None
    notes: Optional[str] = None


class TempReadingRecord(BaseModel):
    date: date
    raw_surface_reading_c: float
    estimated_bulk_temp_c: float
    stratification_offset_applied_c: float = 0.0
    pump_running: bool = False
    cover_on: float = 0.0
    time_of_day: Optional[Literal["morning", "afternoon", "evening"]] = None
    notes: Optional[str] = None


class DoseEvent(BaseModel):
    date: date
    chemical: str
    amount: float
    unit: str
    notes: Optional[str] = None


class OpsHistoryEntry(BaseModel):
    date: date
    operations: OperationalDay
    notes: Optional[str] = None


class PoolStore(BaseModel):
    schema_version: str = "1.0"
    current_state: WaterState
    current_operations: Optional[OperationalDay] = None
    ops_history: List[OpsHistoryEntry] = Field(default_factory=list)
    calibration: CalibrationState = Field(default_factory=CalibrationState)
    next_shop_test_due: Optional[date] = None
    shop_tests: List[ShopTestRecord] = Field(default_factory=list)
    strip_tests: List[StripTestRecord] = Field(default_factory=list)
    temp_readings: List[TempReadingRecord] = Field(default_factory=list)
    dose_events: List[DoseEvent] = Field(default_factory=list)
    last_updated: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


# ---------------------------------------------------------------------------
# Forecast & Agent-Readable Output Models
# ---------------------------------------------------------------------------

class IngestedFileSummary(BaseModel):
    file_id: str
    filename: str
    file_type: Literal[
        "pdf_shop_test",
        "json_strip",
        "json_dose",
        "json_ops_update",
        "json_temp",
        "json_swim",
        "google_doc",
        "unsupported",
        "error",
    ]
    status: Literal["ingested", "would_ingest", "skipped", "error"]
    details: Optional[str] = None
    error: Optional[str] = None


class DailyChemistryBreakdown(BaseModel):
    salinity_output_factor: float
    effective_swc_g_per_hr: float
    chlorine_generated_g: float
    fc_generated_ppm: float
    fc_uv_loss_ppm: float
    fc_demand_loss_ppm: float
    ph_swc_delta: float
    ph_co2_delta: float
    ph_acid_delta: float
    evaporation_mm: float
    evaporation_litres: float
    dilution_fraction: float


class DailyForecastEntry(BaseModel):
    day_offset: int
    date: date
    weather: WeatherDay
    operations: OperationalDay
    breakdown: DailyChemistryBreakdown
    state: WaterState
    cover_advice: Literal["ON", "ON_DAY_OFF_NIGHT", "OFF"] = "ON"
    cover_advice_reason: Optional[str] = None
    out_of_range_flags: List[str] = Field(default_factory=list)


class ParameterAlert(BaseModel):
    severity: Literal["critical", "warning", "info"]
    parameter: str
    status: Literal["low", "high", "due"]
    current_value: Optional[float] = None
    projected_value: Optional[float] = None
    target_min: Optional[float] = None
    target_max: Optional[float] = None
    first_breach_day: Optional[int] = None
    first_breach_date: Optional[date] = None
    message: str


class Recommendation(BaseModel):
    priority: Literal["high", "medium", "low"]
    category: Literal["dosing", "sanitiser", "pump_cover", "testing"]
    action: str
    rationale: str


class ForecastOutput(BaseModel):
    generated_at: datetime
    last_synced_at: Optional[datetime] = None
    chart_filename: str = "chemistry_trends.png"
    dashboard_filename: str = "dashboard.html"
    ingested_files: List[IngestedFileSummary] = Field(default_factory=list)
    pool_name: str
    volume_litres: float
    surface: str
    sanitiser_summary: str
    weather_source: str
    next_shop_test_due: Optional[date]
    calibration: CalibrationState
    operational_assumptions: OperationalDay
    current_estimated_state: WaterState
    forecast_days: int
    forecast: List[DailyForecastEntry]
    alerts: List[ParameterAlert]
    recommendations: List[Recommendation]
