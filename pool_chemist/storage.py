"""Persistence helpers for YAML config, JSON pool state, and agent-readable forecast output."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Union

import yaml

from .models import AppConfig, ForecastOutput, PoolStore


def load_config(path: Union[str, Path]) -> AppConfig:
    """Load AppConfig from a YAML file."""
    cfg_path = Path(path)
    if not cfg_path.exists():
        raise FileNotFoundError(f"Configuration file not found: {cfg_path}")
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    return AppConfig.model_validate(raw)


def load_store(path: Union[str, Path]) -> PoolStore:
    """Load PoolStore from JSON file."""
    store_path = Path(path)
    if not store_path.exists():
        raise FileNotFoundError(f"Pool state file not found: {store_path}")
    raw = json.loads(store_path.read_text(encoding="utf-8"))
    return PoolStore.model_validate(raw)


def save_store(store: PoolStore, path: Union[str, Path]) -> Path:
    """Persist PoolStore to JSON file."""
    store_path = Path(path)
    store_path.parent.mkdir(parents=True, exist_ok=True)
    store.last_updated = datetime.now(timezone.utc)
    store_path.write_text(store.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return store_path


def save_forecast(forecast: ForecastOutput, path: Union[str, Path]) -> Path:
    """Write structured agent-readable forecast JSON."""
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(forecast.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return out_path
