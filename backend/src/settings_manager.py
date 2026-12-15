import os
import json
import logging
from typing import Dict, Any
from sqlalchemy import inspect, text
from .database import SessionLocal, engine
from .models import ApplicationSettings, UploadStage
from fastapi import HTTPException

logger = logging.getLogger(__name__)

def get_data_dir() -> str:
    env_dir = os.environ.get("UNLIM_CLOUT_DATA_DIR")
    if env_dir:
        os.makedirs(env_dir, exist_ok=True)
        return env_dir
    appdata = os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA")
    if appdata:
        clout_dir = os.path.join(appdata, "UnlimClout")
        os.makedirs(clout_dir, exist_ok=True)
        return clout_dir
    return os.path.dirname(os.path.dirname(__file__))

def get_settings_file() -> str:
    data_dir = get_data_dir()
    return os.path.join(data_dir, "settings.json")

SETTINGS_FILE = get_settings_file()

DEFAULT_SETTINGS: Dict[str, Any] = {
    "drive_enabled": False,
    "worker_url": "http://localhost:8001",
    "staging_dir": "/content/drive/MyDrive/CloutStaging",
    "colab_runtime_type": "cpu",  # 'cpu' | 'gpu'
    "auto_cleanup_parts": True,
    "api_id": 6,
    "api_hash": "eb06d4abfb49dc3eeb1aeb98ae0f581e",
    "bot_token": "",
    "target_chat_id": ""
}

def _legacy_settings() -> Dict[str, Any]:
    """Read existing installations without changing or deleting their JSON file."""
    settings_file = get_settings_file()
    if not os.path.exists(settings_file):
        return DEFAULT_SETTINGS.copy()
    try:
        with open(settings_file, "r", encoding="utf-8") as f:
            data = json.load(f)
            merged = DEFAULT_SETTINGS.copy()
            merged.update(data)
            return merged
    except Exception as e:
        logger.error(f"Error loading settings: {e}")
        return DEFAULT_SETTINGS.copy()

def load_settings(db=None) -> Dict[str, Any]:
    """SQLite is authoritative once saved; otherwise use the legacy JSON file."""
    if db is None:
        # Credentials are loaded before startup creates tables on a new install.
        if not inspect(engine).has_table(ApplicationSettings.__tablename__):
            return _legacy_settings()
        with SessionLocal() as session:
            return load_settings(session)
    row = db.get(ApplicationSettings, 1)
    if row is None:
        return _legacy_settings()
    return {**DEFAULT_SETTINGS, **row.values}


def stage_settings(db, new_settings: Dict[str, Any]) -> Dict[str, Any]:
    """Stage settings in the caller's transaction; never commit here."""
    current = load_settings(db)
    current.update(new_settings)
    if {"bot_token", "target_chat_id", "api_id", "api_hash"}.intersection(new_settings):
        current["telegram_credentials_saved"] = True
    row = db.get(ApplicationSettings, 1)
    if row is None:
        db.add(ApplicationSettings(id=1, values=current))
    else:
        row.values = current
    return current


def save_settings(new_settings: Dict[str, Any]) -> Dict[str, Any]:
    """Serialize updates and atomically persist settings in the catalog database."""
    with SessionLocal() as db:
        db.execute(text("BEGIN IMMEDIATE"))
        old = load_settings(db)
        credentials = {"bot_token", "target_chat_id", "api_id", "api_hash"}
        if (any(str(new_settings[key]) != str(old.get(key, "")) for key in credentials.intersection(new_settings))
                and db.query(UploadStage).filter(UploadStage.status.in_(("pending", "cleanup_required"))).first()):
            raise HTTPException(409, "Finish or clean up unfinished uploads before changing Telegram credentials.")
        current = stage_settings(db, new_settings)
        db.commit()
        return current
