# `pool_chemist` — Predictive Pool Chemistry Model (Booragoon, WA)

A lightweight, daily time-step mass-balance pool chemistry model tailored for a **20,000 L fibreglass saltwater pool** in **Booragoon, WA (6154)** running a **Madimack InverCHLOR** salt & mineral chlorinator, with unattended **Google Drive sync** acting as the backend for a Gemini `pool-chemist` skill.

## Features
- **Madimack InverCHLOR physics:** Supports InverCHLOR `10`, `20` (default), `30`, and `40` g/hr models, linear salinity output scaling between 1,200–3,000+ ppm (45% to 100% rated output), Pool Cover Mode interlock (-80% output), and optional automatic pH acid doser (10 mL increments).
- **Live & offline weather:** Pulls daily UV index, max/min ambient temperature, and rainfall for Booragoon (`-32.036, 115.833`, `Australia/Perth`) from the free Open-Meteo API, with clean fallback to local CSV/JSON files (`--weather-file`) or Booragoon seasonal climate averages (`--offline`).
- **Two-tier calibration:**
  - **4-weekly shop tests (`log-shop` or Pool Assist PDF in Drive `inbox/`):** Hard-resets all state variables to Pool Assist photometric readings and nudges UV decay / pH drift multipliers.
  - **Weekly test strips (`log-strip` or `strip_*.json` in Drive `inbox/`):** Soft-validation checkpoints that gently nudge drift multipliers and blend FC/pH without overwriting high-precision shop values (Salt, Hardness, Phosphates).
  - **Chemical dosing (`log-dose` or `dose_*.json`):** Applies exact 20,000 L stoichiometry for liquid chlorine, cal-hypo, 32% hydrochloric acid, sodium bicarbonate, soda ash, CYA stabiliser, calcium chloride, pool salt, and phosphate remover.
  - **Operational updates (`ops_*.json`):** Updates daily `pump_hours`, `swc_output_pct`, `cover_on`, `cover_interlock_active`, and `auto_acid_doser_ml_per_day` in `data/pool_state.json`.
- **Unattended Google Drive Sync (`python3 main.py sync`):**
  - Polls `inbox/` oldest-first, ingests Pool Assist `.pdf` reports and Gemini `.json` event logs, moves processed files to `processed/` (leaving failed files in `inbox/` with logged errors), runs a 7-day Open-Meteo forecast, and updates `latest_forecast.json` & `pool_state.json` **in place** inside `output/`.

---

## Setup

```bash
cd pool_chemist
pip install -r requirements.txt
```

Configure pool specs, InverCHLOR model size (`inverchlor_model` / `rated_g_per_hr`), cover interlock, optional pH doser, and Google Drive folder IDs in [`config.yaml`](config.yaml).

---

## Google Drive OAuth 2.0 Setup (for `sync`)

Personal Google Drive ("My Drive") gives Service Accounts zero storage quota, so `pool_chemist` defaults to **OAuth 2.0 user credentials** (`auth_mode: "oauth"`). Once authorized once, the saved `refresh_token` refreshes automatically for unattended background runs.

1. **Enable the Google Drive API & Configure OAuth Consent Screen:**
   - Open [Google Cloud Console](https://console.cloud.google.com/) → **APIs & Services → Library**, search for **Google Drive API**, and click **Enable**.
   - Go to **APIs & Services → OAuth consent screen** (or **Google Auth Platform → Audience**): choose **External**, add your own Google email under **Test users**, and save.
2. **Create an OAuth 2.0 Desktop Client ID:**
   - Go to **APIs & Services → Credentials → Create Credentials → OAuth client ID**.
   - Application type: **Desktop app** (e.g. `pool-chemist-cli`).
   - Download the JSON file and save it as `pool_chemist/secrets/client_secret.json` (excluded from Git by `.gitignore`).
3. **Authorize Once (`auth-drive`):**
   - On a headless/remote VM:
     ```bash
     python3 main.py auth-drive
     # Open the printed URL in your browser, approve access, copy the redirected
     # http://localhost/?code=... URL, then complete authorization:
     python3 main.py auth-drive --code "<PASTE_REDIRECT_URL_OR_CODE>"
     ```
   - On a local laptop/desktop with a browser:
     ```bash
     python3 main.py auth-drive --local-server
     ```
   - This saves a refreshable token to `pool_chemist/secrets/token.json` (`chmod 600`).
4. **Verify Folder IDs in `config.yaml`:**
   ```yaml
   google_drive:
     auth_mode: "oauth"
     client_secrets_path: "secrets/client_secret.json"
     token_path: "secrets/token.json"
     folders:
       inbox_id: "1zS7nuRP3gnWhtVLaT-Qihznuf9-QZI1d"
       processed_id: "1SIpS3NJG4CE6e2P53CV61pWrdfkRaBc7"
       output_id: "19yPCQ_IQMoF1ieRN4TkC4yZzTFYD66n3"
   ```
5. **Test with a Dry Run, Then Live Sync:**
   ```bash
   python3 main.py sync --dry-run
   python3 main.py sync
   ```

---

## Gemini Event JSON Formats (for Drive `inbox/`)

Drop any of these JSON files into `inbox/` from your Gemini `pool-chemist` skill (extra fields and common aliases like `fc`/`free_chlorine` or `ta`/`total_alkalinity` are accepted):

**Test strip (`strip_YYYYMMDD.json`):**
```json
{
  "type": "strip",
  "date": "2026-12-26",
  "free_chlorine": 2.4,
  "ph": 7.4,
  "total_alkalinity": 95,
  "cya": 35,
  "total_hardness": 220,
  "notes": "Weekly strip photo via Gemini"
}
```

**Chemical dose (`dose_YYYYMMDD.json`):**
```json
{
  "type": "dose",
  "date": "2026-12-26",
  "chemical": "liquid_chlorine_12_5pct",
  "amount": 450,
  "unit": "mL",
  "notes": "Evening chlorine boost"
}
```

**Operational update (`ops_YYYYMMDD.json`):**
```json
{
  "type": "ops_update",
  "date": "2026-12-26",
  "pump_hours": 7.0,
  "swc_output_pct": 45,
  "cover_on": 0.8,
  "cover_interlock_active": true,
  "auto_acid_doser_ml_per_day": 0
}
```

---

## Manual CLI Commands

### Run a 7-day forecast
```bash
python3 main.py predict --days 7
python3 main.py predict --days 7 --pump-hours 8 --swc-output 70 --cover-on 0.8 --cover-interlock
python3 main.py predict --days 7 --weather-file data/sample_weather.csv --offline
```

### Log a test strip, dose, or shop test directly
```bash
python3 main.py log-strip --date 2026-12-30 --fc 2.5 --ph 7.4
python3 main.py log-dose --date 2026-12-23 --chemical liquid_chlorine_12_5pct --amount 450 --unit mL
python3 main.py log-shop --date 2027-02-17 --fc 2.8 --tc 2.9 --ph 7.4 --ta 95 --cya 38 --salt 3350 --th 255 --ch 210 --mg 45 --phosphates 0.12 --temp 25.0
python3 main.py status
```

---

## Reading `output/latest_forecast.json` from an External AI Agent

| Top-level key | Purpose |
|---|---|
| `last_synced_at` | ISO-8601 timestamp in AWST (`+08:00`) of the last Google Drive sync. |
| `ingested_files` | List of files inspected in `inbox/` during the last sync (`ingested`, `skipped`, or `error` with details). |
| `current_estimated_state` | Latest estimated chemistry (`free_chlorine_ppm`, `ph`, `total_alkalinity_ppm`, `cya_ppm`, `salt_ppm`, `calcium_hardness_ppm`, `total_hardness_ppm`, `phosphates_ppm`, `water_temp_c`). |
| `forecast` | 7-day trajectory (`weather`, `operations`, `breakdown`, end-of-day `state`, and `out_of_range_flags`). |
| `alerts` | Structured flags for parameters currently out of range or projected to drift out of range (`critical` / `warning` / `info`). |
| `recommendations` | Prioritised (`high` / `medium` / `low`) plain-English dosing and InverCHLOR/pump/cover actions sized for 20,000 L fibreglass. |

---

## Running Tests

```bash
pytest -v
```
