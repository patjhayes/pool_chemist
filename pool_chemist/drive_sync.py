"""Google Drive unattended sync engine, Pool Assist PDF parser, and Gemini JSON event ingestion."""

from __future__ import annotations

import io
import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Protocol, Tuple, Union
from zoneinfo import ZoneInfo

from dateutil import parser as dateutil_parser
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator
from pypdf import PdfReader

from .calibration import ingest_dose_event, ingest_shop_test, ingest_strip_test, ingest_temp_reading
from .chemistry import default_operations_from_config, simulate_range
from .models import (
    AppConfig,
    DailyForecastEntry,
    DoseEvent,
    ForecastOutput,
    IngestedFileSummary,
    OperationalDay,
    PoolStore,
    ShopTestRecord,
    StripTestRecord,
)
from .dashboard import generate_dashboard_html
from .plotting import generate_chemistry_chart
from .recommender import (
    build_alerts_and_recommendations,
    compute_daily_cover_advice,
    evaluate_state_flags,
)
from .storage import load_config, load_store, save_forecast, save_store
from .weather import get_weather_series

logger = logging.getLogger(__name__)

AWST = ZoneInfo("Australia/Perth")
DRIVE_SCOPES = ["https://www.googleapis.com/auth/drive"]

# Friendly chemical name aliases -> canonical keys in config.yaml
CHEMICAL_ALIASES: Dict[str, str] = {
    "liquid_chlorine": "liquid_chlorine_12_5pct",
    "liquid_chlorine_12_5": "liquid_chlorine_12_5pct",
    "liquid_cl": "liquid_chlorine_12_5pct",
    "sodium_hypochlorite": "liquid_chlorine_12_5pct",
    "chlorine": "liquid_chlorine_12_5pct",
    "cal_hypo": "cal_hypo_70pct",
    "cal_hypo_70": "cal_hypo_70pct",
    "cal_hypo_70pct": "cal_hypo_70pct",
    "cal_hypo_65": "cal_hypo_65pct",
    "cal_hypo_65pct": "cal_hypo_65pct",
    "granular_chlorine": "cal_hypo_70pct",
    "granular_chlorine_70": "cal_hypo_70pct",
    "granular_chlorine_70pct": "cal_hypo_70pct",
    "granular_chlorine_65": "cal_hypo_65pct",
    "granular_chlorine_65pct": "cal_hypo_65pct",
    "granular_pool_chlorine": "cal_hypo_70pct",
    "granular_pool_chlorine_70pct": "cal_hypo_70pct",
    "calcium_hypochlorite": "cal_hypo_70pct",
    "calcium_hypochlorite_70": "cal_hypo_70pct",
    "calcium_hypochlorite_70pct": "cal_hypo_70pct",
    "calcium_hypochlorite_65": "cal_hypo_65pct",
    "calcium_hypochlorite_65pct": "cal_hypo_65pct",
    "hcl": "hydrochloric_acid_32pct",
    "acid": "hydrochloric_acid_32pct",
    "hydrochloric_acid": "hydrochloric_acid_32pct",
    "hydrochloric_acid_32": "hydrochloric_acid_32pct",
    "pool_acid": "hydrochloric_acid_32pct",
    "muriatic_acid": "hydrochloric_acid_32pct",
    "bicarb": "sodium_bicarbonate",
    "buffer": "sodium_bicarbonate",
    "alkalinity_increaser": "sodium_bicarbonate",
    "ph_increaser": "soda_ash",
    "sodium_carbonate": "soda_ash",
    "cya": "stabiliser_cya",
    "stabiliser": "stabiliser_cya",
    "stabilizer": "stabiliser_cya",
    "cyanuric_acid": "stabiliser_cya",
    "calcium_chloride": "calcium_chloride_77pct",
    "calcium_chloride_77": "calcium_chloride_77pct",
    "calcium": "calcium_chloride_77pct",
    "hardness_increaser": "calcium_chloride_77pct",
    "salt": "pool_salt",
    "nacl": "pool_salt",
    "phosphate": "phosphate_remover",
    "lanthanum": "phosphate_remover",
}


# ---------------------------------------------------------------------------
# Forgiving Pydantic Models for Gemini JSON Event Logs
# ---------------------------------------------------------------------------

class GeminiStripEvent(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    type: Literal["strip"]
    date: date
    free_chlorine: Optional[float] = Field(
        default=None,
        validation_alias=AliasChoices("free_chlorine", "fc", "free_chlorine_ppm", "cl"),
    )
    ph: Optional[float] = Field(
        default=None,
        validation_alias=AliasChoices("ph", "pH"),
    )
    total_alkalinity: Optional[float] = Field(
        default=None,
        validation_alias=AliasChoices("total_alkalinity", "ta", "total_alkalinity_ppm", "alkalinity"),
    )
    cya: Optional[float] = Field(
        default=None,
        validation_alias=AliasChoices("cya", "cya_ppm", "cyanuric_acid", "stabiliser", "stabilizer"),
    )
    total_hardness: Optional[float] = Field(
        default=None,
        validation_alias=AliasChoices("total_hardness", "th", "total_hardness_ppm", "hardness"),
    )
    salt: Optional[float] = Field(
        default=None,
        validation_alias=AliasChoices("salt", "salt_ppm", "salinity"),
    )
    water_temp_c: Optional[float] = Field(
        default=None,
        validation_alias=AliasChoices("water_temp_c", "temp_c", "temp", "temperature", "reading_c"),
    )
    pump_running: Optional[bool] = Field(
        default=None,
        validation_alias=AliasChoices("pump_running", "pump_on"),
    )
    notes: Optional[str] = None


class GeminiTempEvent(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    type: Literal["temp"]
    date: date
    reading_c: float = Field(
        validation_alias=AliasChoices("reading_c", "temp_c", "temp", "water_temp_c", "temperature")
    )
    pump_running: bool = Field(
        default=False,
        validation_alias=AliasChoices("pump_running", "pump_on"),
    )
    cover_on: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=1.0,
        validation_alias=AliasChoices("cover_on", "cover", "cover_fraction"),
    )
    time_of_day: Optional[Literal["morning", "afternoon", "evening"]] = None
    notes: Optional[str] = None

    @field_validator("cover_on", mode="before")
    @classmethod
    def _coerce_cover(cls, v: Any) -> Optional[float]:
        if v is None:
            return None
        if isinstance(v, bool):
            return 1.0 if v else 0.0
        return float(v)

    @field_validator("time_of_day", mode="before")
    @classmethod
    def _normalize_tod(cls, v: Any) -> Optional[str]:
        if v is None:
            return None
        return str(v).strip().lower()


class GeminiDoseEvent(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    type: Literal["dose"]
    date: date
    chemical: str = Field(validation_alias=AliasChoices("chemical", "product", "name"))
    amount: float = Field(gt=0, validation_alias=AliasChoices("amount", "qty", "quantity", "dose"))
    unit: Optional[str] = Field(default=None, validation_alias=AliasChoices("unit", "units"))
    notes: Optional[str] = None


class GeminiOpsUpdateEvent(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    type: Literal["ops_update"]
    date: date
    pump_hours: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=24.0,
        validation_alias=AliasChoices("pump_hours", "pump_hrs", "runtime_hours"),
    )
    swc_output_pct: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=100.0,
        validation_alias=AliasChoices("swc_output_pct", "swc_output", "chlorinator_pct", "output_pct"),
    )
    cover_on: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=1.0,
        validation_alias=AliasChoices("cover_on", "cover", "cover_fraction", "cover_on_day"),
    )
    cover_on_night: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=1.0,
        validation_alias=AliasChoices("cover_on_night", "cover_night", "night_cover", "overnight_cover"),
    )
    auto_acid_doser_ml_per_day: Optional[float] = Field(
        default=None,
        ge=0.0,
        validation_alias=AliasChoices("auto_acid_doser_ml_per_day", "auto_acid_doser_ml", "acid_doser_ml"),
    )
    notes: Optional[str] = None

    @field_validator("cover_on", "cover_on_night", mode="before")
    @classmethod
    def _coerce_cover(cls, v: Any) -> Optional[float]:
        if v is None:
            return None
        if isinstance(v, bool):
            return 1.0 if v else 0.0
        return float(v)


class GeminiSwimEvent(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    type: Literal["swim"]
    date: date
    bathers: float = Field(default=1.0, ge=0.0, validation_alias=AliasChoices("bathers", "swimmers", "people"))
    duration_hours: float = Field(
        default=1.0, ge=0.0, validation_alias=AliasChoices("duration_hours", "hours", "duration")
    )
    bather_hours: Optional[float] = Field(default=None, ge=0.0)
    cover_off_windows: List[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("cover_off_windows", "uncovered_windows", "swim_windows"),
    )
    notes: Optional[str] = None

    @property
    def total_bather_hours(self) -> float:
        return self.bather_hours if self.bather_hours is not None else (self.bathers * self.duration_hours)


GeminiEvent = Union[GeminiStripEvent, GeminiTempEvent, GeminiDoseEvent, GeminiOpsUpdateEvent, GeminiSwimEvent]


GOOGLE_DOC_MIME = "application/vnd.google-apps.document"


def parse_gemini_event_dict(data: Dict[str, Any]) -> GeminiEvent:
    """Validate a single Gemini event dict."""
    if not isinstance(data, dict):
        raise ValueError("Gemini event JSON must be a JSON object.")
    ev_type = str(data.get("type", "")).strip().lower()
    normalized = dict(data)
    normalized["type"] = ev_type
    if ev_type == "strip":
        return GeminiStripEvent.model_validate(normalized)
    if ev_type == "temp":
        return GeminiTempEvent.model_validate(normalized)
    if ev_type == "dose":
        return GeminiDoseEvent.model_validate(normalized)
    if ev_type == "ops_update":
        return GeminiOpsUpdateEvent.model_validate(normalized)
    if ev_type == "swim":
        return GeminiSwimEvent.model_validate(normalized)
    raise ValueError(
        f"Unsupported event type '{ev_type}'. Expected one of: 'strip', 'temp', 'dose', 'ops_update', 'swim'."
    )


def parse_gemini_event_bytes(raw_bytes: bytes) -> GeminiEvent:
    """Parse and validate a Gemini JSON event payload."""
    data = json.loads(raw_bytes.decode("utf-8"))
    return parse_gemini_event_dict(data)


def _normalize_doc_text(text: str) -> str:
    """Normalize smart/curly quotes and non-breaking spaces commonly inserted by Google Docs."""
    return (
        text.replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u00a0", " ")
    )


def _scan_json_objects(text: str) -> List[Dict[str, Any]]:
    """Extract all top-level JSON objects (including objects inside JSON arrays) from free-form text."""
    decoder = json.JSONDecoder()
    found: List[Dict[str, Any]] = []
    idx = 0
    n = len(text)
    while idx < n:
        ch = text[idx]
        if ch in "{[":
            try:
                obj, end = decoder.raw_decode(text, idx)
                if isinstance(obj, dict):
                    found.append(obj)
                elif isinstance(obj, list):
                    for item in obj:
                        if isinstance(item, dict):
                            found.append(item)
                idx = end
                continue
            except json.JSONDecodeError:
                pass
        idx += 1
    return found


def extract_gemini_events_from_text(text: str) -> List[GeminiEvent]:
    """Extract and validate one or more Gemini JSON events from a Google Doc or text note.

    Handles surrounding prose, Markdown ```json fences, curly quotes, and single or multiple events.
    """
    cleaned = _normalize_doc_text(text)

    # Prefer fenced code blocks if present
    fenced_blocks = re.findall(r"```(?:json)?\s*(.*?)```", cleaned, flags=re.IGNORECASE | re.DOTALL)
    candidates: List[Dict[str, Any]] = []
    for block in fenced_blocks:
        candidates.extend(_scan_json_objects(block))

    # Fallback: scan entire document text if no valid JSON objects were inside fences
    if not candidates:
        candidates = _scan_json_objects(cleaned)

    if not candidates:
        raise ValueError("No JSON event objects found in Google Doc.")

    events: List[GeminiEvent] = []
    errors: List[str] = []
    for obj in candidates:
        if "type" not in obj:
            continue
        try:
            events.append(parse_gemini_event_dict(obj))
        except Exception as exc:
            errors.append(str(exc))

    if not events:
        detail = "; ".join(errors) if errors else "JSON objects found, but none contained a valid 'type' field."
        raise ValueError(f"No valid pool_chemist events in Google Doc: {detail}")

    return events


def resolve_chemical_key(raw_chemical: str, config: AppConfig) -> str:
    """Resolve canonical chemical key from config.yaml, accepting common aliases and punctuation."""
    key = (
        raw_chemical.strip()
        .lower()
        .replace("%", "pct")
        .replace(".", "_")
        .replace(" ", "_")
        .replace("-", "_")
    )
    key = re.sub(r"_+", "_", key).strip("_")
    if key in config.chemicals:
        return key
    if key in CHEMICAL_ALIASES and CHEMICAL_ALIASES[key] in config.chemicals:
        return CHEMICAL_ALIASES[key]
    raise ValueError(
        f"Unknown chemical '{raw_chemical}'. Valid keys: {', '.join(sorted(config.chemicals.keys()))}"
    )


# ---------------------------------------------------------------------------
# Pool Assist PDF Parser
# ---------------------------------------------------------------------------

def _parse_flexible_date(raw: str) -> date:
    """Parse ISO or Australian (DD/MM/YYYY, DD Mon YYYY) date strings."""
    cleaned = raw.strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", cleaned):
        return date.fromisoformat(cleaned)
    dt = dateutil_parser.parse(cleaned, dayfirst=True)
    return dt.date()


def _extract_metric(text: str, patterns: List[str]) -> Optional[Tuple[float, str]]:
    """Search text using regex patterns returning (value, unit_str)."""
    for pat in patterns:
        m = re.search(pat, text, flags=re.IGNORECASE | re.MULTILINE)
        if m:
            num_str = m.group("val").replace(",", "")
            unit = (m.groupdict().get("unit") or "").strip().lower()
            return float(num_str), unit
    return None


def parse_pool_assist_pdf_text(text: str) -> Tuple[ShopTestRecord, Optional[date]]:
    """Parse extracted text from a Pool Assist water analysis PDF report."""
    # 1. Test date
    test_date: Optional[date] = None
    date_patterns = [
        r"(?:Test\s*Date|Date\s*Tested|Analysis\s*Date|Sample\s*Date|Date)\s*[:\-]?\s*(?P<d>\d{4}-\d{2}-\d{2}|\d{1,2}[/\-]\d{1,2}[/\-]\d{2,4}|\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})",
    ]
    for pat in date_patterns:
        m = re.search(pat, text, flags=re.IGNORECASE)
        if m:
            test_date = _parse_flexible_date(m.group("d"))
            break
    if test_date is None:
        # Fallback: first ISO date in text
        m_iso = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", text)
        if m_iso:
            test_date = date.fromisoformat(m_iso.group(1))
        else:
            raise ValueError("Could not find test date in Pool Assist PDF.")

    # 2. Next test due date (optional)
    next_due: Optional[date] = None
    m_due = re.search(
        r"(?:Next\s*(?:Shop\s*)?Test\s*(?:Due)?|Next\s*Visit|Retest\s*Due)\s*[:\-]?\s*(?P<d>\d{4}-\d{2}-\d{2}|\d{1,2}[/\-]\d{1,2}[/\-]\d{2,4}|\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})",
        text,
        flags=re.IGNORECASE,
    )
    if m_due:
        next_due = _parse_flexible_date(m_due.group("d"))

    # 3. Water parameters
    num_pat = r"(?P<val>\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)"
    unit_pat = r"(?:\s*(?P<unit>ppm|ppb|mg/L|°C|C))?"

    tc = _extract_metric(text, [rf"Total\s+Chlorine\s*[:\-]?\s*{num_pat}{unit_pat}"])
    fc = _extract_metric(text, [rf"Free\s+Chlorine(?:\s*\(FC\))?\s*[:\-]?\s*{num_pat}{unit_pat}"])
    cc = _extract_metric(text, [rf"Combined\s+Chlorine(?:\s*\(CC\))?\s*[:\-]?\s*{num_pat}{unit_pat}"])
    salt = _extract_metric(text, [rf"(?:Salt|Salinity)\s*[:\-]?\s*{num_pat}{unit_pat}"])
    ph = _extract_metric(text, [rf"(?:^|\s)pH\s*[:\-]?\s*{num_pat}"])
    ta = _extract_metric(
        text,
        [
            rf"Adjusted\s+Total\s+Alkalinity\s*[:\-]?\s*{num_pat}{unit_pat}",
            rf"Total\s+Alkalinity\s*\(adjusted\)\s*[:\-]?\s*{num_pat}{unit_pat}",
            rf"Total\s+Alkalinity\s*[:\-]?\s*{num_pat}{unit_pat}",
        ],
    )
    cya = _extract_metric(
        text,
        [
            rf"Cyanuric\s+Acid(?:\s*\(CYA\))?\s*[:\-]?\s*{num_pat}{unit_pat}",
            rf"(?:^|\s)CYA\s*[:\-]?\s*{num_pat}{unit_pat}",
            rf"Stabiliser\s*[:\-]?\s*{num_pat}{unit_pat}",
        ],
    )
    th = _extract_metric(text, [rf"Total\s+Hardness\s*[:\-]?\s*{num_pat}{unit_pat}"])
    ch = _extract_metric(text, [rf"Calcium\s+Hardness\s*[:\-]?\s*{num_pat}{unit_pat}"])
    mg = _extract_metric(text, [rf"Magnesium\s+Hardness\s*[:\-]?\s*{num_pat}{unit_pat}"])
    phos = _extract_metric(text, [rf"Phosphates?\s*[:\-]?\s*{num_pat}{unit_pat}"])
    temp = _extract_metric(
        text,
        [
            rf"Water\s+Temp(?:erature)?\s*[:\-]?\s*{num_pat}{unit_pat}",
            rf"Temperature\s*[:\-]?\s*{num_pat}{unit_pat}",
        ],
    )

    missing = []
    if fc is None:
        missing.append("Free Chlorine")
    if ph is None:
        missing.append("pH")
    if ta is None:
        missing.append("Total Alkalinity")
    if cya is None:
        missing.append("Cyanuric Acid")
    if salt is None:
        missing.append("Salt")
    if missing:
        raise ValueError(f"Missing required fields in Pool Assist PDF: {', '.join(missing)}")

    phos_ppm: Optional[float] = None
    if phos is not None:
        phos_val, phos_unit = phos
        phos_ppm = round(phos_val / 1000.0, 4) if phos_unit == "ppb" else phos_val

    record = ShopTestRecord(
        date=test_date,
        source="Pool Assist",
        free_chlorine_ppm=fc[0],
        total_chlorine_ppm=tc[0] if tc else None,
        combined_chlorine_ppm=cc[0] if cc else None,
        ph=ph[0],
        total_alkalinity_ppm=ta[0],
        cya_ppm=cya[0],
        salt_ppm=salt[0],
        total_hardness_ppm=th[0] if th else None,
        calcium_hardness_ppm=ch[0] if ch else None,
        magnesium_hardness_ppm=mg[0] if mg else None,
        phosphates_ppm=phos_ppm,
        water_temp_c=temp[0] if temp else None,
        notes="Imported from Pool Assist PDF via Drive sync",
    )
    return record, next_due


def parse_pool_assist_pdf_bytes(pdf_bytes: bytes) -> Tuple[ShopTestRecord, Optional[date]]:
    """Extract text from PDF bytes using pypdf and parse Pool Assist water analysis."""
    reader = PdfReader(io.BytesIO(pdf_bytes))
    pages_text = [page.extract_text() or "" for page in reader.pages]
    full_text = "\n".join(pages_text).strip()
    if not full_text:
        raise ValueError("PDF contains no extractable text.")
    return parse_pool_assist_pdf_text(full_text)


# ---------------------------------------------------------------------------
# Google Drive Client Interface & Implementation
# ---------------------------------------------------------------------------

@dataclass
class DriveFile:
    id: str
    name: str
    mime_type: str
    created_time: str


class DriveClientProtocol(Protocol):
    def list_files(self, folder_id: str) -> List[DriveFile]: ...
    def download_file(self, file_id: str) -> bytes: ...
    def download_by_name(self, folder_id: str, filename: str, dest_path: Path) -> bool: ...
    def export_google_doc_text(self, file_id: str) -> str: ...
    def move_file(self, file_id: str, from_folder_id: str, to_folder_id: str) -> None: ...
    def upsert_file(
        self, folder_id: str, filename: str, local_path: Path, mime_type: str = "application/json"
    ) -> str: ...


class GoogleDriveClient:
    """Thin wrapper around Google Drive v3 API supporting OAuth 2.0 user credentials or Service Accounts."""

    def __init__(self, credentials_path: Optional[Path] = None, credentials: Any = None) -> None:
        from googleapiclient.discovery import build

        if credentials is not None:
            creds = credentials
        elif credentials_path is not None:
            if not credentials_path.exists():
                raise FileNotFoundError(
                    f"Google Drive service account key not found at '{credentials_path}'. "
                    "Set GOOGLE_APPLICATION_CREDENTIALS or update google_drive.credentials_path in config.yaml."
                )
            from google.oauth2 import service_account

            creds = service_account.Credentials.from_service_account_file(
                str(credentials_path), scopes=DRIVE_SCOPES
            )
        else:
            raise ValueError("Provide either credentials or credentials_path.")

        self._service = build("drive", "v3", credentials=creds, cache_discovery=False)

    @classmethod
    def from_config(cls, config: AppConfig, config_path: Path) -> "GoogleDriveClient":
        """Build GoogleDriveClient using OAuth 2.0 user credentials (default) or Service Account."""
        if config.google_drive.auth_mode == "service_account":
            return cls(credentials_path=resolve_credentials_path(config, config_path))
        _, token_path = resolve_oauth_paths(config, config_path)
        creds = load_oauth_credentials(token_path)
        return cls(credentials=creds)

    def list_files(self, folder_id: str) -> List[DriveFile]:
        """List non-trashed files inside folder_id sorted oldest first by createdTime."""
        query = f"'{folder_id}' in parents and trashed = false"
        files: List[DriveFile] = []
        page_token: Optional[str] = None
        while True:
            resp = (
                self._service.files()
                .list(
                    q=query,
                    orderBy="createdTime asc",
                    fields="nextPageToken, files(id, name, mimeType, createdTime)",
                    pageSize=100,
                    pageToken=page_token,
                )
                .execute()
            )
            for item in resp.get("files", []):
                files.append(
                    DriveFile(
                        id=item["id"],
                        name=item["name"],
                        mime_type=item.get("mimeType", ""),
                        created_time=item.get("createdTime", ""),
                    )
                )
            page_token = resp.get("nextPageToken")
            if not page_token:
                break
        return files

    def download_file(self, file_id: str) -> bytes:
        from googleapiclient.http import MediaIoBaseDownload

        request = self._service.files().get_media(fileId=file_id)
        buf = io.BytesIO()
        downloader = MediaIoBaseDownload(buf, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()
        return buf.getvalue()

    def download_by_name(self, folder_id: str, filename: str, dest_path: Path) -> bool:
        """Download a file by exact name from folder_id into dest_path. Returns True if found."""
        escaped = filename.replace("'", "\\'")
        query = f"name = '{escaped}' and '{folder_id}' in parents and trashed = false"
        resp = self._service.files().list(q=query, fields="files(id, name)", pageSize=5).execute()
        matches = resp.get("files", [])
        if not matches:
            return False
        raw = self.download_file(matches[0]["id"])
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(raw)
        return True

    def export_google_doc_text(self, file_id: str) -> str:
        """Export a native Google Doc as UTF-8 plain text."""
        from googleapiclient.http import MediaIoBaseDownload

        request = self._service.files().export_media(fileId=file_id, mimeType="text/plain")
        buf = io.BytesIO()
        downloader = MediaIoBaseDownload(buf, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()
        return buf.getvalue().decode("utf-8", errors="replace")

    def move_file(self, file_id: str, from_folder_id: str, to_folder_id: str) -> None:
        self._service.files().update(
            fileId=file_id,
            addParents=to_folder_id,
            removeParents=from_folder_id,
            fields="id, parents",
        ).execute()

    def upsert_file(
        self, folder_id: str, filename: str, local_path: Path, mime_type: str = "application/json"
    ) -> str:
        """Create or update filename in place inside folder_id (no duplicate copies)."""
        from googleapiclient.http import MediaFileUpload

        escaped = filename.replace("'", "\\'")
        query = f"name = '{escaped}' and '{folder_id}' in parents and trashed = false"
        resp = (
            self._service.files()
            .list(q=query, fields="files(id, name)", pageSize=5)
            .execute()
        )
        existing = resp.get("files", [])
        media = MediaFileUpload(str(local_path), mimetype=mime_type, resumable=False)

        if existing:
            file_id = existing[0]["id"]
            updated = (
                self._service.files()
                .update(fileId=file_id, media_body=media, fields="id")
                .execute()
            )
            return updated["id"]

        created = (
            self._service.files()
            .create(
                body={"name": filename, "parents": [folder_id]},
                media_body=media,
                fields="id",
            )
            .execute()
        )
        return created["id"]


def _resolve_relative_path(raw_str: str, config_path: Path) -> Path:
    raw = Path(raw_str).expanduser()
    if raw.is_absolute():
        return raw
    return (config_path.resolve().parent / raw).resolve()


def resolve_credentials_path(config: AppConfig, config_path: Path) -> Path:
    """Resolve Service Account key path (GOOGLE_APPLICATION_CREDENTIALS env var overrides config)."""
    env_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if env_path:
        return Path(env_path).expanduser()
    return _resolve_relative_path(config.google_drive.credentials_path, config_path)


def resolve_oauth_paths(config: AppConfig, config_path: Path) -> Tuple[Path, Path]:
    """Resolve OAuth 2.0 (client_secrets_path, token_path) with optional env overrides."""
    env_client = os.environ.get("POOL_CHEMIST_OAUTH_CLIENT_SECRETS")
    env_token = os.environ.get("POOL_CHEMIST_OAUTH_TOKEN")
    client_path = (
        Path(env_client).expanduser()
        if env_client
        else _resolve_relative_path(config.google_drive.client_secrets_path, config_path)
    )
    token_path = (
        Path(env_token).expanduser()
        if env_token
        else _resolve_relative_path(config.google_drive.token_path, config_path)
    )
    return client_path, token_path


def _write_secret_file(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def load_oauth_credentials(token_path: Path) -> Any:
    """Load OAuth 2.0 user credentials from token_path, refreshing automatically if expired."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    if not token_path.exists():
        raise FileNotFoundError(
            f"OAuth token not found at '{token_path}'. "
            "Run `python3 main.py auth-drive` once to authorize Google Drive access."
        )

    creds = Credentials.from_authorized_user_file(str(token_path), DRIVE_SCOPES)
    if creds.valid:
        return creds

    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        _write_secret_file(token_path, creds.to_json())
        return creds

    raise RuntimeError(
        f"OAuth token at '{token_path}' is invalid or missing a refresh token. "
        "Re-run `python3 main.py auth-drive` to re-authorize."
    )


def _extract_oauth_code(code_or_url: str) -> str:
    """Extract OAuth authorization code from either a raw code or a localhost redirect URL."""
    from urllib.parse import parse_qs, urlparse

    raw = code_or_url.strip()
    if raw.startswith("http://") or raw.startswith("https://"):
        parsed = urlparse(raw)
        qs = parse_qs(parsed.query)
        if "code" in qs and qs["code"]:
            return qs["code"][0]
        raise ValueError("Redirect URL does not contain a 'code' query parameter.")
    if not raw:
        raise ValueError("Authorization code cannot be empty.")
    return raw


def start_oauth_authorization(client_secrets_path: Path, token_path: Path) -> str:
    """Generate a Google OAuth 2.0 consent URL for headless/remote authorization."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    if not client_secrets_path.exists():
        raise FileNotFoundError(
            f"OAuth client secrets JSON not found at '{client_secrets_path}'. "
            "Download a Desktop App OAuth 2.0 Client ID JSON from Google Cloud Console."
        )

    flow = InstalledAppFlow.from_client_secrets_file(
        str(client_secrets_path), DRIVE_SCOPES, redirect_uri="http://localhost"
    )
    auth_url, state = flow.authorization_url(
        access_type="offline",
        prompt="consent",
        include_granted_scopes="true",
    )
    pending_path = token_path.parent / ".oauth_pending.json"
    _write_secret_file(
        pending_path,
        json.dumps({"state": state, "code_verifier": getattr(flow, "code_verifier", None)}),
    )
    return auth_url


def finish_oauth_authorization(
    client_secrets_path: Path, token_path: Path, code_or_url: str
) -> Path:
    """Exchange the authorization code (or full redirect URL) for a persistent refresh token."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    if not client_secrets_path.exists():
        raise FileNotFoundError(f"OAuth client secrets JSON not found at '{client_secrets_path}'.")

    code = _extract_oauth_code(code_or_url)
    flow = InstalledAppFlow.from_client_secrets_file(
        str(client_secrets_path), DRIVE_SCOPES, redirect_uri="http://localhost"
    )
    pending_path = token_path.parent / ".oauth_pending.json"
    if pending_path.exists():
        pending = json.loads(pending_path.read_text(encoding="utf-8"))
        if pending.get("code_verifier"):
            flow.code_verifier = pending["code_verifier"]

    flow.fetch_token(code=code)
    _write_secret_file(token_path, flow.credentials.to_json())
    if pending_path.exists():
        pending_path.unlink(missing_ok=True)
    return token_path


def run_local_server_oauth(client_secrets_path: Path, token_path: Path, port: int = 0) -> Path:
    """Run interactive browser OAuth flow on a local workstation."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    if not client_secrets_path.exists():
        raise FileNotFoundError(f"OAuth client secrets JSON not found at '{client_secrets_path}'.")

    flow = InstalledAppFlow.from_client_secrets_file(str(client_secrets_path), DRIVE_SCOPES)
    creds = flow.run_local_server(port=port, access_type="offline", prompt="consent")
    _write_secret_file(token_path, creds.to_json())
    return token_path


# ---------------------------------------------------------------------------
# Sync Orchestration
# ---------------------------------------------------------------------------

def _apply_ops_update(store: PoolStore, ev: GeminiOpsUpdateEvent, config: AppConfig) -> OperationalDay:
    """Merge an ops_update event into store.current_operations and record dated ops_history."""
    from .models import OpsHistoryEntry

    base = store.current_operations or default_operations_from_config(config)
    updates: Dict[str, Any] = {}
    if ev.pump_hours is not None:
        updates["pump_hours"] = ev.pump_hours
    if ev.swc_output_pct is not None:
        updates["swc_output_pct"] = ev.swc_output_pct
    if ev.cover_on is not None:
        updates["cover_on"] = ev.cover_on
    if ev.cover_on_night is not None:
        updates["cover_on_night"] = ev.cover_on_night
    elif ev.cover_on is not None and base.cover_on_night is None:
        updates["cover_on_night"] = ev.cover_on
    if ev.auto_acid_doser_ml_per_day is not None:
        updates["auto_acid_doser_ml"] = ev.auto_acid_doser_ml_per_day
    updated_ops = base.model_copy(update=updates)
    store.current_operations = updated_ops

    # Upsert dated ops_history entry so historical chart replays use the ops active on each date
    existing = [e for e in store.ops_history if e.date != ev.date]
    existing.append(OpsHistoryEntry(date=ev.date, operations=updated_ops, notes=ev.notes))
    existing.sort(key=lambda e: e.date)
    store.ops_history = existing
    return updated_ops


def _apply_gemini_event(
    store: PoolStore,
    ev: GeminiEvent,
    config: AppConfig,
    weather_file: Optional[Path],
    offline: bool,
) -> Tuple[PoolStore, str, str]:
    """Apply a single validated GeminiEvent to store and return (store, file_type, details)."""
    ops = store.current_operations or default_operations_from_config(config)

    if isinstance(ev, GeminiStripEvent):
        strip_rec = StripTestRecord(
            date=ev.date,
            free_chlorine_ppm=ev.free_chlorine,
            ph=ev.ph,
            total_alkalinity_ppm=ev.total_alkalinity,
            cya_ppm=ev.cya,
            salt_ppm=ev.salt,
            total_hardness_ppm=ev.total_hardness,
            water_temp_c=ev.water_temp_c,
            pump_running=ev.pump_running,
            notes=ev.notes,
        )
        store, _ = ingest_strip_test(
            store=store,
            record=strip_rec,
            config=config,
            ops=ops,
            weather_file=weather_file,
            allow_network=not offline,
        )
        details = f"Strip {ev.date}: FC={ev.free_chlorine}, pH={ev.ph}" + (
            f", Temp={ev.water_temp_c}C" if ev.water_temp_c is not None else ""
        )
        return store, "json_strip", details

    if isinstance(ev, GeminiTempEvent):
        store, temp_rec, _ = ingest_temp_reading(
            store=store,
            reading_c=ev.reading_c,
            obs_date=ev.date,
            config=config,
            pump_running=ev.pump_running,
            cover_on=ev.cover_on,
            time_of_day=ev.time_of_day,
            notes=ev.notes,
            ops=ops,
            weather_file=weather_file,
            allow_network=not offline,
        )
        details = (
            f"Temp {ev.date}: raw={temp_rec.raw_surface_reading_c:.1f}C -> "
            f"bulk={temp_rec.estimated_bulk_temp_c:.1f}C "
            f"(offset -{temp_rec.stratification_offset_applied_c:.1f}C)"
        )
        return store, "json_temp", details

    if isinstance(ev, GeminiDoseEvent):
        chem_key = resolve_chemical_key(ev.chemical, config)
        unit = ev.unit or config.chemicals[chem_key].unit
        dose_ev = DoseEvent(
            date=ev.date,
            chemical=chem_key,
            amount=ev.amount,
            unit=unit,
            notes=ev.notes,
        )
        store = ingest_dose_event(
            store=store,
            dose=dose_ev,
            config=config,
            ops=ops,
            weather_file=weather_file,
            allow_network=not offline,
        )
        return store, "json_dose", f"Dose {ev.date}: {ev.amount} {unit} {chem_key}"

    if isinstance(ev, GeminiOpsUpdateEvent):
        new_ops = _apply_ops_update(store, ev, config)
        details = (
            f"Ops {ev.date}: pump={new_ops.pump_hours}h, "
            f"SWC={new_ops.swc_output_pct}%, cover={new_ops.cover_on:.0%}, "
            f"acid_doser={new_ops.auto_acid_doser_ml}mL/d"
        )
        return store, "json_ops_update", details

    if isinstance(ev, GeminiSwimEvent):
        bh = ev.total_bather_hours
        bather_fc_loss = bh * config.model_parameters.bather_fc_demand_ppm_per_bather_hour
        # Extra UV loss only for the specific uncovered hours (western shade & solar bell weighted)
        extra_uv_loss = 0.0
        if ev.cover_off_windows:
            from .chemistry import effective_uv_exposure_factor
            from .weather import seasonal_fallback_day

            uv_red = (
                config.model_parameters.energyguard_sla_uv_reduction
                if config.pool.cover_type == "energyguard_sla"
                else config.model_parameters.cover_uv_reduction
            )
            base_cov = effective_uv_exposure_factor(ops.model_copy(update={"cover_off_windows": []}), uv_red, config)
            swim_cov = effective_uv_exposure_factor(
                ops.model_copy(update={"cover_off_windows": ev.cover_off_windows}), uv_red, config
            )
            delta_uv_frac = max(0.0, swim_cov - base_cov)
            cya_shield = 1.0 / (1.0 + config.model_parameters.cya_shield_factor * max(0.0, store.current_state.cya_ppm))
            est_uv = seasonal_fallback_day(ev.date).uv_index_max
            extra_uv_loss = (
                store.current_state.free_chlorine_ppm
                * config.model_parameters.base_uv_decay_per_uv_index
                * est_uv
                * cya_shield
                * delta_uv_frac
                * store.calibration.uv_decay_multiplier
            )
        new_fc = max(0.0, round(store.current_state.free_chlorine_ppm - bather_fc_loss - extra_uv_loss, 2))
        store.current_state = store.current_state.model_copy(
            update={
                "free_chlorine_ppm": new_fc,
                "total_chlorine_ppm": round(new_fc + store.current_state.combined_chlorine_ppm, 2),
            }
        )
        win_str = f", cover_off={ev.cover_off_windows}" if ev.cover_off_windows else ""
        details = (
            f"Swim {ev.date}: {bh:.1f} bather-hrs (-{bather_fc_loss:.2f} ppm FC, "
            f"extra UV -{extra_uv_loss:.2f} ppm{win_str})"
        )
        return store, "json_swim", details

    raise ValueError(f"Unhandled event object: {type(ev)}")


def run_sync(
    config_path: Path,
    state_path: Path,
    output_path: Path,
    days: int = 7,
    dry_run: bool = False,
    pull_state: bool = False,
    weather_file: Optional[Path] = None,
    offline: bool = False,
    drive_client: Optional[DriveClientProtocol] = None,
    event_json: Optional[str] = None,
) -> ForecastOutput:
    """Run full Google Drive inbox -> ingest -> archive -> forecast -> publish sync cycle."""
    config = load_config(config_path)
    folders = config.google_drive.folders

    client = drive_client or GoogleDriveClient.from_config(config, config_path)

    # Optionally pull the latest pool_state.json from Drive output/ (used in stateless CI / GitHub Actions)
    if pull_state:
        if client.download_by_name(folders.output_id, state_path.name, state_path):
            logger.info("Pulled latest %s from Drive output folder.", state_path.name)

    store = load_store(state_path)

    # 1. Poll inbox oldest-first
    inbox_files = client.list_files(folders.inbox_id)
    ingested_summaries: List[IngestedFileSummary] = []

    for f in inbox_files:
        suffix = Path(f.name).suffix.lower()
        is_gdoc = f.mime_type == GOOGLE_DOC_MIME
        ops = store.current_operations or default_operations_from_config(config)

        if not is_gdoc and suffix not in (".pdf", ".json", ".txt", ".md"):
            ingested_summaries.append(
                IngestedFileSummary(
                    file_id=f.id,
                    filename=f.name,
                    file_type="unsupported",
                    status="skipped",
                    details=f"Ignored unsupported file type '{suffix or f.mime_type}'",
                )
            )
            continue

        try:
            if is_gdoc:
                doc_text = client.export_google_doc_text(f.id)
                events = extract_gemini_events_from_text(doc_text)
                detail_parts: List[str] = []
                for ev in events:
                    store, _, ev_detail = _apply_gemini_event(store, ev, config, weather_file, offline)
                    detail_parts.append(ev_detail)
                file_type = "google_doc"
                details = f"Google Doc ({len(events)} event{'s' if len(events) != 1 else ''}): " + "; ".join(
                    detail_parts
                )

            elif suffix == ".pdf":
                raw_bytes = client.download_file(f.id)
                shop_rec, next_due = parse_pool_assist_pdf_bytes(raw_bytes)
                store, _ = ingest_shop_test(
                    store=store,
                    record=shop_rec,
                    config=config,
                    next_due=next_due,
                    ops=ops,
                    weather_file=weather_file,
                    allow_network=not offline,
                )
                file_type = "pdf_shop_test"
                details = (
                    f"Shop test {shop_rec.date}: FC={shop_rec.free_chlorine_ppm}, "
                    f"pH={shop_rec.ph}, Salt={shop_rec.salt_ppm:.0f}"
                )

            elif suffix in (".txt", ".md"):
                raw_text = client.download_file(f.id).decode("utf-8", errors="replace")
                events = extract_gemini_events_from_text(raw_text)
                detail_parts = []
                for ev in events:
                    store, file_type, ev_detail = _apply_gemini_event(
                        store, ev, config, weather_file, offline
                    )
                    detail_parts.append(ev_detail)
                details = "; ".join(detail_parts)

            else:  # .json
                raw_bytes = client.download_file(f.id)
                ev = parse_gemini_event_bytes(raw_bytes)
                store, file_type, details = _apply_gemini_event(
                    store, ev, config, weather_file, offline
                )

            # Archive processed file (unless dry-run)
            if not dry_run:
                client.move_file(f.id, folders.inbox_id, folders.processed_id)

            ingested_summaries.append(
                IngestedFileSummary(
                    file_id=f.id,
                    filename=f.name,
                    file_type=file_type,
                    status="would_ingest" if dry_run else "ingested",
                    details=details,
                )
            )
            logger.info("Processed %s (%s): %s", f.name, file_type, details)

        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {exc}"
            logger.error("Failed to process Drive file '%s' (id=%s): %s", f.name, f.id, err_msg)
            ingested_summaries.append(
                IngestedFileSummary(
                    file_id=f.id,
                    filename=f.name,
                    file_type="error",
                    status="error",
                    error=err_msg,
                )
            )
            # Leave failed file in inbox_id and continue batch

    # 1b. Optional inline event_json submitted directly from the web dashboard (object or array)
    if event_json and event_json.strip():
        try:
            raw_payload = json.loads(event_json)
            items = raw_payload if isinstance(raw_payload, list) else [raw_payload]
            if not items:
                raise ValueError("event_json array is empty.")
            detail_parts: List[str] = []
            last_ftype = "json_ops_update"
            for idx, item in enumerate(items, start=1):
                if not isinstance(item, dict):
                    raise ValueError(f"Dashboard event #{idx} must be a JSON object.")
                ev = parse_gemini_event_bytes(json.dumps(item).encode("utf-8"))
                store, last_ftype, ev_detail = _apply_gemini_event(
                    store, ev, config, weather_file, offline
                )
                detail_parts.append(ev_detail)
            ingested_summaries.append(
                IngestedFileSummary(
                    file_id="dashboard_input",
                    filename="dashboard_submission.json",
                    file_type=last_ftype if len(items) == 1 else "google_doc",
                    status="would_ingest" if dry_run else "ingested",
                    details="Dashboard ("
                    + f"{len(items)} event{'s' if len(items) != 1 else ''}): "
                    + "; ".join(detail_parts),
                )
            )
            logger.info("Processed dashboard_submission.json: %s", "; ".join(detail_parts))
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {exc}"
            logger.error("Failed to process dashboard event_json: %s", err_msg)
            raise ValueError(f"Invalid dashboard event_json: {err_msg}") from exc

    # Persist updated pool_state.json
    if not dry_run:
        save_store(store, state_path)

    # 5. Run 7-day forecast with live Open-Meteo weather (and current ops)
    final_ops = store.current_operations or default_operations_from_config(config)
    curr_state = store.current_state
    now_awst = datetime.now(AWST)
    today_awst = now_awst.date()

    # If pool state is behind today (AWST), simulate forward to today first
    if today_awst > curr_state.as_of:
        gap_days = (today_awst - curr_state.as_of).days
        gap_weather, _ = get_weather_series(
            config.pool.location,
            start_date=curr_state.as_of + timedelta(days=1),
            num_days=gap_days,
            weather_file=weather_file,
            allow_network=not offline,
        )
        gap_sim = simulate_range(
            curr_state, gap_weather, final_ops, config, store.calibration, store.dose_events
        )
        if gap_sim:
            curr_state = gap_sim[-1][0]

    fc_start = curr_state.as_of + timedelta(days=1)
    weather_days, weather_source = get_weather_series(
        config.pool.location,
        start_date=fc_start,
        num_days=days,
        weather_file=weather_file,
        allow_network=not offline,
    )
    sim_results = simulate_range(
        curr_state, weather_days, final_ops, config, store.calibration, store.dose_events
    )

    forecast_entries: List[DailyForecastEntry] = []
    for idx, (wday, (st, breakdown)) in enumerate(zip(weather_days, sim_results), start=1):
        advice, advice_reason = compute_daily_cover_advice(st, wday, breakdown, config)
        forecast_entries.append(
            DailyForecastEntry(
                day_offset=idx,
                date=wday.date,
                weather=wday,
                operations=final_ops,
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
        ops=final_ops,
        config=config,
        next_shop_test_due=store.next_shop_test_due,
    )

    san = config.sanitiser
    sanitiser_summary = (
        f"{san.brand} {san.model_family} {san.inverchlor_model} "
        f"({san.effective_rated_g_per_hr:.0f} g/hr @ {san.recommended_salt_ppm:.0f} ppm)"
    )

    forecast_output = ForecastOutput(
        generated_at=now_awst,
        last_synced_at=now_awst,
        ingested_files=ingested_summaries,
        pool_name=config.pool.name,
        volume_litres=config.pool.volume_litres,
        surface=config.pool.surface,
        sanitiser_summary=sanitiser_summary,
        weather_source=weather_source,
        next_shop_test_due=store.next_shop_test_due,
        calibration=store.calibration,
        operational_assumptions=final_ops,
        current_estimated_state=curr_state,
        forecast_days=days,
        forecast=forecast_entries,
        alerts=alerts,
        recommendations=recs,
    )

    if not dry_run:
        save_forecast(forecast_output, output_path)
        chart_path = output_path.parent / forecast_output.chart_filename
        generate_chemistry_chart(store, forecast_output, config, chart_path)
        dashboard_path = output_path.parent / forecast_output.dashboard_filename
        generate_dashboard_html(store, forecast_output, config, dashboard_path)
        client.upsert_file(folders.output_id, output_path.name, output_path, mime_type="application/json")
        client.upsert_file(folders.output_id, state_path.name, state_path, mime_type="application/json")
        client.upsert_file(folders.output_id, chart_path.name, chart_path, mime_type="image/png")
        client.upsert_file(folders.output_id, dashboard_path.name, dashboard_path, mime_type="text/html")

    return forecast_output
