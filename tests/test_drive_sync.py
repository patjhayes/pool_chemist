"""Unit tests for Google Drive sync engine, Gemini JSON event ingestion, and Pool Assist PDF parser."""

from __future__ import annotations

import json
import shutil
from datetime import date
from pathlib import Path
from typing import Dict, List, Tuple
from unittest.mock import MagicMock

import pytest

from pool_chemist.drive_sync import (
    DriveFile,
    GoogleDriveClient,
    parse_gemini_event_bytes,
    parse_pool_assist_pdf_text,
    run_sync,
)
from pool_chemist.storage import load_store

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.yaml"
STATE_PATH = ROOT / "data" / "pool_state.json"
SAMPLE_WEATHER = ROOT / "data" / "sample_weather.csv"


class FakeDriveClient:
    """In-memory mock of DriveClientProtocol for testing sync end-to-end."""

    def __init__(self, folders: Dict[str, List[Tuple[DriveFile, bytes]]]) -> None:
        # folder_id -> list of (DriveFile, content_bytes)
        self.folders: Dict[str, List[Tuple[DriveFile, bytes]]] = {
            k: list(v) for k, v in folders.items()
        }
        self.moved: List[Tuple[str, str, str]] = []
        self.upsert_calls: List[Tuple[str, str, str]] = []  # (action, folder_id, filename)
        self._id_counter = 100

    def list_files(self, folder_id: str) -> List[DriveFile]:
        items = self.folders.get(folder_id, [])
        # Sort oldest-first by created_time (mirrors Drive API orderBy="createdTime asc")
        sorted_items = sorted(items, key=lambda pair: pair[0].created_time)
        return [pair[0] for pair in sorted_items]

    def download_file(self, file_id: str) -> bytes:
        for items in self.folders.values():
            for df, content in items:
                if df.id == file_id:
                    return content
        raise FileNotFoundError(file_id)

    def download_by_name(self, folder_id: str, filename: str, dest_path: Path) -> bool:
        for df, content in self.folders.get(folder_id, []):
            if df.name == filename:
                dest_path.parent.mkdir(parents=True, exist_ok=True)
                dest_path.write_bytes(content)
                return True
        return False

    def export_google_doc_text(self, file_id: str) -> str:
        return self.download_file(file_id).decode("utf-8")

    def move_file(self, file_id: str, from_folder_id: str, to_folder_id: str) -> None:
        src = self.folders.setdefault(from_folder_id, [])
        dst = self.folders.setdefault(to_folder_id, [])
        for idx, (df, content) in enumerate(src):
            if df.id == file_id:
                src.pop(idx)
                dst.append((df, content))
                self.moved.append((file_id, from_folder_id, to_folder_id))
                return
        raise FileNotFoundError(file_id)

    def upsert_file(
        self, folder_id: str, filename: str, local_path: Path, mime_type: str = "application/json"
    ) -> str:
        content = local_path.read_bytes()
        dst = self.folders.setdefault(folder_id, [])
        for idx, (df, _) in enumerate(dst):
            if df.name == filename:
                dst[idx] = (df, content)
                self.upsert_calls.append(("update", folder_id, filename))
                return df.id
        self._id_counter += 1
        new_id = f"out_{self._id_counter}"
        dst.append((DriveFile(id=new_id, name=filename, mime_type=mime_type, created_time="2026-12-24T00:00:00Z"), content))
        self.upsert_calls.append(("create", folder_id, filename))
        return new_id


def test_pool_assist_pdf_parser_2026_12_23_report():
    sample_report_text = """
    POOL ASSIST — WATER ANALYSIS REPORT
    Store: Booragoon WA 6154
    Test Date: 23/12/2026
    Next Test Due: 17/02/2027

    Parameter                      Result      Target Range
    Total Chlorine                 0.28 ppm    2 - 4
    Free Chlorine                  0.14 ppm    2 - 4
    Combined Chlorine              0.14 ppm    0 - 0.2
    Salt                           3,566 ppm   3,000
    pH                             7.1         7.2 - 7.6
    Adjusted Total Alkalinity      96.33 ppm   80 - 120
    Cyanuric Acid                  35 ppm      30 - 50
    Total Hardness                 219 ppm     100 - 200
    Calcium Hardness               172 ppm     200 - 275
    Magnesium Hardness             47 ppm
    Phosphates                     0.228 ppm   0 - 0.2
    Water Temperature              21 °C
    """
    rec, next_due = parse_pool_assist_pdf_text(sample_report_text)

    assert rec.date == date(2026, 12, 23)
    assert next_due == date(2027, 2, 17)
    assert rec.total_chlorine_ppm == pytest.approx(0.28)
    assert rec.free_chlorine_ppm == pytest.approx(0.14)
    assert rec.combined_chlorine_ppm == pytest.approx(0.14)
    assert rec.salt_ppm == pytest.approx(3566.0)
    assert rec.ph == pytest.approx(7.1)
    assert rec.total_alkalinity_ppm == pytest.approx(96.33)
    assert rec.cya_ppm == pytest.approx(35.0)
    assert rec.total_hardness_ppm == pytest.approx(219.0)
    assert rec.calcium_hardness_ppm == pytest.approx(172.0)
    assert rec.magnesium_hardness_ppm == pytest.approx(47.0)
    assert rec.phosphates_ppm == pytest.approx(0.228)
    assert rec.water_temp_c == pytest.approx(21.0)


def test_pool_assist_pdf_parser_handles_ppb_phosphates():
    text = """
    Date: 2027-01-20
    Free Chlorine: 2.5 ppm
    pH: 7.4
    Total Alkalinity: 95 ppm
    Cyanuric Acid: 38 ppm
    Salt: 3400 ppm
    Phosphates: 180 ppb
    """
    rec, _ = parse_pool_assist_pdf_text(text)
    assert rec.phosphates_ppm == pytest.approx(0.18)


def test_gemini_event_forgiving_aliases_and_extra_fields():
    strip_bytes = json.dumps({
        "type": "strip",
        "date": "2026-12-25",
        "fc": 2.6,
        "pH": 7.35,
        "ta": 95,
        "cya_ppm": 35,
        "th": 220,
        "photo_confidence": 0.92,  # extra field should be ignored
    }).encode("utf-8")
    ev = parse_gemini_event_bytes(strip_bytes)
    assert ev.type == "strip"
    assert ev.free_chlorine == pytest.approx(2.6)
    assert ev.ph == pytest.approx(7.35)
    assert ev.total_alkalinity == pytest.approx(95.0)
    assert ev.total_hardness == pytest.approx(220.0)


def test_sync_chronological_ingestion_error_isolation_and_inplace_output(tmp_path: Path):
    state_copy = tmp_path / "pool_state.json"
    output_copy = tmp_path / "latest_forecast.json"
    shutil.copy(STATE_PATH, state_copy)

    inbox_id = "1zS7nuRP3gnWhtVLaT-Qihznuf9-QZI1d"
    processed_id = "1SIpS3NJG4CE6e2P53CV61pWrdfkRaBc7"
    output_id = "19yPCQ_IQMoF1ieRN4TkC4yZzTFYD66n3"

    # Intentionally unsorted input list to verify chronological ordering by createdTime:
    # 1) 2026-12-23T08:00Z dose_20261223.json (+400 mL liquid chlorine)
    # 2) 2026-12-24T09:00Z ops_20261224.json (pump 7h, SWC 45%, cover 0.8)
    # 3) 2026-12-25T10:00Z bad_event.json (malformed -> stays in inbox)
    # 4) 2026-12-26T11:00Z strip_20261226.json (soft validation checkpoint)
    inbox_files = [
        (
            DriveFile("f_strip", "strip_20261226.json", "application/json", "2026-12-26T11:00:00Z"),
            json.dumps({
                "type": "strip",
                "date": "2026-12-26",
                "free_chlorine": 2.4,
                "ph": 7.4,
                "total_alkalinity": 95,
                "notes": "Weekly strip",
            }).encode("utf-8"),
        ),
        (
            DriveFile("f_bad", "bad_event.json", "application/json", "2026-12-25T10:00:00Z"),
            b'{"type": "unknown_type", "date": "2026-12-25"}',
        ),
        (
            DriveFile("f_dose", "dose_20261223.json", "application/json", "2026-12-23T08:00:00Z"),
            json.dumps({
                "type": "dose",
                "date": "2026-12-23",
                "chemical": "liquid_chlorine",
                "amount": 400,
                "unit": "mL",
                "notes": "Evening boost",
            }).encode("utf-8"),
        ),
        (
            DriveFile("f_ops", "ops_20261224.json", "application/json", "2026-12-24T09:00:00Z"),
            json.dumps({
                "type": "ops_update",
                "date": "2026-12-24",
                "pump_hours": 7.0,
                "swc_output_pct": 45,
                "cover_on": 0.8,
                "auto_acid_doser_ml_per_day": 20,
            }).encode("utf-8"),
        ),
    ]

    fake_drive = FakeDriveClient({inbox_id: inbox_files, processed_id: [], output_id: []})

    # First sync: creates outputs, moves 3 valid files, leaves bad_event.json in inbox
    forecast1 = run_sync(
        config_path=CONFIG_PATH,
        state_path=state_copy,
        output_path=output_copy,
        days=7,
        dry_run=False,
        weather_file=SAMPLE_WEATHER,
        offline=True,
        drive_client=fake_drive,
    )

    assert forecast1.last_synced_at is not None
    assert forecast1.last_synced_at.utcoffset().total_seconds() == 8 * 3600  # AWST (+08:00)

    # Verify chronological order in ingested_files
    filenames_order = [item.filename for item in forecast1.ingested_files]
    assert filenames_order == [
        "dose_20261223.json",
        "ops_20261224.json",
        "bad_event.json",
        "strip_20261226.json",
    ]
    statuses = {item.filename: item.status for item in forecast1.ingested_files}
    assert statuses["dose_20261223.json"] == "ingested"
    assert statuses["ops_20261224.json"] == "ingested"
    assert statuses["strip_20261226.json"] == "ingested"
    assert statuses["bad_event.json"] == "error"

    # Bad file remains in inbox; 3 valid files moved to processed
    assert [f.name for f in fake_drive.list_files(inbox_id)] == ["bad_event.json"]
    assert len(fake_drive.list_files(processed_id)) == 3

    # Verify ops_update persisted to pool_state.json and used in forecast
    initial_store = load_store(STATE_PATH)
    saved_store = load_store(state_copy)
    assert saved_store.current_operations is not None
    assert saved_store.current_operations.pump_hours == 7.0
    assert saved_store.current_operations.swc_output_pct == 45.0
    assert saved_store.current_operations.cover_on == pytest.approx(0.8)
    assert saved_store.current_operations.auto_acid_doser_ml == 20.0
    assert len(saved_store.dose_events) == len(initial_store.dose_events) + 1
    assert len(saved_store.strip_tests) == len(initial_store.strip_tests) + 1

    # Output folder has 4 files created (forecast JSON, pool state JSON, trends chart PNG, dashboard HTML)
    assert forecast1.chart_filename == "chemistry_trends.png"
    assert forecast1.dashboard_filename == "dashboard.html"
    assert sorted(f.name for f in fake_drive.list_files(output_id)) == [
        "chemistry_trends.png",
        "dashboard.html",
        "latest_forecast.json",
        "pool_state.json",
    ]
    assert fake_drive.upsert_calls == [
        ("create", output_id, "latest_forecast.json"),
        ("create", output_id, "pool_state.json"),
        ("create", output_id, "chemistry_trends.png"),
        ("create", output_id, "dashboard.html"),
    ]

    # Second sync: must UPDATE existing output files in place (no duplicates!)
    fake_drive.upsert_calls.clear()
    run_sync(
        config_path=CONFIG_PATH,
        state_path=state_copy,
        output_path=output_copy,
        days=7,
        dry_run=False,
        weather_file=SAMPLE_WEATHER,
        offline=True,
        drive_client=fake_drive,
    )
    assert fake_drive.upsert_calls == [
        ("update", output_id, "latest_forecast.json"),
        ("update", output_id, "pool_state.json"),
        ("update", output_id, "chemistry_trends.png"),
        ("update", output_id, "dashboard.html"),
    ]
    assert len(fake_drive.list_files(output_id)) == 4


def test_sync_dry_run_makes_no_drive_or_disk_mutations(tmp_path: Path):
    state_copy = tmp_path / "pool_state.json"
    output_copy = tmp_path / "latest_forecast.json"
    shutil.copy(STATE_PATH, state_copy)
    original_state_text = state_copy.read_text(encoding="utf-8")

    inbox_id = "1zS7nuRP3gnWhtVLaT-Qihznuf9-QZI1d"
    processed_id = "1SIpS3NJG4CE6e2P53CV61pWrdfkRaBc7"
    output_id = "19yPCQ_IQMoF1ieRN4TkC4yZzTFYD66n3"

    fake_drive = FakeDriveClient({
        inbox_id: [
            (
                DriveFile("f1", "dose_20261223.json", "application/json", "2026-12-23T08:00:00Z"),
                json.dumps({"type": "dose", "date": "2026-12-23", "chemical": "pool_salt", "amount": 500, "unit": "g"}).encode(),
            )
        ],
        processed_id: [],
        output_id: [],
    })

    out = run_sync(
        config_path=CONFIG_PATH,
        state_path=state_copy,
        output_path=output_copy,
        days=7,
        dry_run=True,
        weather_file=SAMPLE_WEATHER,
        offline=True,
        drive_client=fake_drive,
    )

    assert out.ingested_files[0].status == "would_ingest"
    assert len(fake_drive.moved) == 0
    assert len(fake_drive.upsert_calls) == 0
    assert not output_copy.exists()
    assert state_copy.read_text(encoding="utf-8") == original_state_text


def test_google_drive_client_upsert_calls_update_when_file_exists(tmp_path: Path):
    local_file = tmp_path / "latest_forecast.json"
    local_file.write_text('{"ok": true}', encoding="utf-8")

    client = object.__new__(GoogleDriveClient)
    mock_service = MagicMock()
    client._service = mock_service

    # Simulate existing file returned by files().list()
    mock_service.files().list().execute.return_value = {
        "files": [{"id": "existing_123", "name": "latest_forecast.json"}]
    }
    mock_service.files().update().execute.return_value = {"id": "existing_123"}

    file_id = client.upsert_file("folder_out", "latest_forecast.json", local_file)
    assert file_id == "existing_123"
    assert mock_service.files().update.called
    assert not mock_service.files().create.called


def test_oauth_extract_code_from_redirect_url_and_raw_code():
    from pool_chemist.drive_sync import _extract_oauth_code

    url = "http://localhost/?state=abc123&code=4/0ATx3LY_test_code_999&scope=https://www.googleapis.com/auth/drive"
    assert _extract_oauth_code(url) == "4/0ATx3LY_test_code_999"
    assert _extract_oauth_code("  raw_code_123  ") == "raw_code_123"

    with pytest.raises(ValueError):
        _extract_oauth_code("http://localhost/?error=access_denied")


def test_oauth_load_credentials_refreshes_and_persists_token(tmp_path: Path, monkeypatch):
    from pool_chemist import drive_sync

    token_file = tmp_path / "token.json"
    token_file.write_text('{"token": "old"}', encoding="utf-8")

    fake_creds = MagicMock()
    fake_creds.valid = False
    fake_creds.expired = True
    fake_creds.refresh_token = "refresh_xyz"
    fake_creds.to_json.return_value = '{"token": "new_refreshed", "refresh_token": "refresh_xyz"}'

    monkeypatch.setattr(
        "google.oauth2.credentials.Credentials.from_authorized_user_file",
        lambda path, scopes: fake_creds,
    )

    loaded = drive_sync.load_oauth_credentials(token_file)
    assert loaded is fake_creds
    assert fake_creds.refresh.called
    assert json.loads(token_file.read_text(encoding="utf-8"))["token"] == "new_refreshed"


def test_sync_ingests_temp_event_and_strip_temp(tmp_path: Path):
    state_copy = tmp_path / "pool_state.json"
    output_copy = tmp_path / "latest_forecast.json"
    shutil.copy(STATE_PATH, state_copy)

    inbox_id = "1zS7nuRP3gnWhtVLaT-Qihznuf9-QZI1d"
    processed_id = "1SIpS3NJG4CE6e2P53CV61pWrdfkRaBc7"
    output_id = "19yPCQ_IQMoF1ieRN4TkC4yZzTFYD66n3"

    inbox_files = [
        (
            DriveFile("f_ops", "ops_20261224.json", "application/json", "2026-12-24T07:00:00Z"),
            json.dumps({"type": "ops_update", "date": "2026-12-24", "cover_on": 1.0}).encode(),
        ),
        (
            DriveFile("f_temp", "temp_20261225.json", "application/json", "2026-12-25T06:00:00Z"),
            json.dumps({
                "type": "temp",
                "date": "2026-12-25",
                "reading_c": 30.5,
                "pump_running": False,
                "time_of_day": "afternoon",
                "notes": "Floating thermometer under SLA cover",
            }).encode(),
        ),
        (
            DriveFile("f_strip", "strip_20261226.json", "application/json", "2026-12-26T08:00:00Z"),
            json.dumps({
                "type": "strip",
                "date": "2026-12-26",
                "fc": 2.8,
                "ph": 7.4,
                "water_temp_c": 29.0,
                "pump_running": True,
            }).encode(),
        ),
    ]

    fake_drive = FakeDriveClient({inbox_id: inbox_files, processed_id: [], output_id: []})
    out = run_sync(
        config_path=CONFIG_PATH,
        state_path=state_copy,
        output_path=output_copy,
        days=7,
        dry_run=False,
        weather_file=SAMPLE_WEATHER,
        offline=True,
        drive_client=fake_drive,
    )

    types = {item.filename: item.file_type for item in out.ingested_files}
    assert types["temp_20261225.json"] == "json_temp"
    assert types["strip_20261226.json"] == "json_strip"

    initial_temps = len(load_store(STATE_PATH).temp_readings)
    saved = load_store(state_copy)
    assert len(saved.temp_readings) == initial_temps + 2
    # First newly ingested reading: pump off + cover on + afternoon -> 30.5 - 2.5 = 28.0 C
    assert saved.temp_readings[-2].raw_surface_reading_c == pytest.approx(30.5)
    assert saved.temp_readings[-2].estimated_bulk_temp_c == pytest.approx(28.0)
    # Second newly ingested reading (from strip): pump running -> 0.0 C offset -> 29.0 C
    assert saved.temp_readings[-1].raw_surface_reading_c == pytest.approx(29.0)
    assert saved.temp_readings[-1].estimated_bulk_temp_c == pytest.approx(29.0)


def test_google_doc_ingestion_with_prose_curly_quotes_and_multi_events(tmp_path: Path):
    from pool_chemist.drive_sync import GOOGLE_DOC_MIME

    state_copy = tmp_path / "pool_state.json"
    output_copy = tmp_path / "latest_forecast.json"
    shutil.copy(STATE_PATH, state_copy)
    initial_store = load_store(STATE_PATH)

    inbox_id = "1zS7nuRP3gnWhtVLaT-Qihznuf9-QZI1d"
    processed_id = "1SIpS3NJG4CE6e2P53CV61pWrdfkRaBc7"
    output_id = "19yPCQ_IQMoF1ieRN4TkC4yZzTFYD66n3"

    # Simulate a Gemini "Export to Docs" document with prose, curly quotes, and 2 events
    doc_text = (
        "Pool Chemist Log — Exported from Gemini\n\n"
        "Here are your two logged events for today:\n"
        "```json\n"
        "{\u201ctype\u201d: \u201cdose\u201d, \u201cdate\u201d: \u201c2026-12-24\u201d, "
        "\u201cchemical\u201d: \u201cliquid_chlorine_12_5\u201d, \u201camount\u201d: 450, \u201cunit\u201d: \u201cmL\u201d}\n"
        "```\n\n"
        "And your thermometer check:\n"
        "```json\n"
        '{"type": "temp", "date": "2026-12-24", "reading_c": 32.0, "pump_running": false, "cover_on": true, "time_of_day": "afternoon"}\n'
        "```\n"
    )

    fake_drive = FakeDriveClient({
        inbox_id: [
            (
                DriveFile("gdoc_1", "Pool Log 2026-12-24", GOOGLE_DOC_MIME, "2026-12-24T08:00:00Z"),
                doc_text.encode("utf-8"),
            )
        ],
        processed_id: [],
        output_id: [],
    })

    out = run_sync(
        config_path=CONFIG_PATH,
        state_path=state_copy,
        output_path=output_copy,
        days=7,
        dry_run=False,
        weather_file=SAMPLE_WEATHER,
        offline=True,
        drive_client=fake_drive,
    )

    assert len(out.ingested_files) == 1
    assert out.ingested_files[0].file_type == "google_doc"
    assert out.ingested_files[0].status == "ingested"
    assert "2 events" in (out.ingested_files[0].details or "")
    # Doc archived to processed/
    assert len(fake_drive.list_files(inbox_id)) == 0
    assert [f.name for f in fake_drive.list_files(processed_id)] == ["Pool Log 2026-12-24"]

    saved = load_store(state_copy)
    assert len(saved.dose_events) == len(initial_store.dose_events) + 1
    assert len(saved.temp_readings) == len(initial_store.temp_readings) + 1
    assert saved.temp_readings[-1].estimated_bulk_temp_c == pytest.approx(29.5)  # 32.0 - 2.5 C


def test_sync_pull_state_uses_drive_output_state(tmp_path: Path):
    from datetime import datetime
    from pool_chemist.drive_sync import AWST

    local_state = tmp_path / "pool_state.json"
    output_copy = tmp_path / "latest_forecast.json"
    shutil.copy(STATE_PATH, local_state)

    # Create a newer state in Drive output/ with a distinct salt level (3123 ppm)
    remote_store = load_store(STATE_PATH)
    remote_store.current_state = remote_store.current_state.model_copy(
        update={"as_of": datetime.now(AWST).date(), "salt_ppm": 3123.0}
    )
    remote_bytes = remote_store.model_dump_json(indent=2).encode("utf-8")

    inbox_id = "1zS7nuRP3gnWhtVLaT-Qihznuf9-QZI1d"
    processed_id = "1SIpS3NJG4CE6e2P53CV61pWrdfkRaBc7"
    output_id = "19yPCQ_IQMoF1ieRN4TkC4yZzTFYD66n3"

    fake_drive = FakeDriveClient({
        inbox_id: [],
        processed_id: [],
        output_id: [
            (DriveFile("out_state", "pool_state.json", "application/json", "2026-12-23T05:00:00Z"), remote_bytes)
        ],
    })

    out = run_sync(
        config_path=CONFIG_PATH,
        state_path=local_state,
        output_path=output_copy,
        days=7,
        dry_run=False,
        pull_state=True,
        weather_file=SAMPLE_WEATHER,
        offline=True,
        drive_client=fake_drive,
    )

    assert out.current_estimated_state.salt_ppm == pytest.approx(3123.0)


def test_sync_inline_dashboard_event_json_array(tmp_path: Path):
    """Confirm run_sync ingests inline multi-event dashboard JSON payloads (ops + dose)."""
    state_copy = tmp_path / "pool_state.json"
    output_copy = tmp_path / "latest_forecast.json"
    shutil.copy(STATE_PATH, state_copy)
    initial_store = load_store(STATE_PATH)

    inbox_id = "1zS7nuRP3gnWhtVLaT-Qihznuf9-QZI1d"
    processed_id = "1SIpS3NJG4CE6e2P53CV61pWrdfkRaBc7"
    output_id = "19yPCQ_IQMoF1ieRN4TkC4yZzTFYD66n3"
    fake_drive = FakeDriveClient({inbox_id: [], processed_id: [], output_id: []})

    payload = json.dumps([
        {
            "type": "ops_update",
            "date": "2026-12-30",
            "swc_output_pct": 65,
            "pump_hours": 7.5,
            "cover_on": 0.75,
            "notes": "Logged via Dashboard",
        },
        {
            "type": "dose",
            "date": "2026-12-30",
            "chemical": "cal_hypo_70pct",
            "amount": 100,
            "unit": "g",
            "notes": "Logged via Dashboard",
        },
    ])

    out = run_sync(
        config_path=CONFIG_PATH,
        state_path=state_copy,
        output_path=output_copy,
        days=7,
        dry_run=False,
        weather_file=SAMPLE_WEATHER,
        offline=True,
        drive_client=fake_drive,
        event_json=payload,
    )

    assert any(item.filename == "dashboard_submission.json" and item.status == "ingested" for item in out.ingested_files)
    saved = load_store(state_copy)
    assert saved.current_operations is not None
    assert saved.current_operations.swc_output_pct == 65.0
    assert saved.current_operations.pump_hours == 7.5
    assert saved.current_operations.cover_on == pytest.approx(0.75)
    assert len(saved.dose_events) == len(initial_store.dose_events) + 1
    assert saved.dose_events[-1].chemical == "cal_hypo_70pct"





