"""
user_settings.py - small, non-privileged desktop preferences.

Only presentation and user-controlled local behaviour live here. Protected
technician and model policies are never read from or written to this file.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

SETTINGS_SCHEMA_VERSION = 1
THEMES = ("system", "light", "dark")

DEFAULTS = {
    "schema_version": SETTINGS_SCHEMA_VERSION,
    "theme": "system",
    "preferred_mode": "employee",
    "model_preference": "auto",
    "report_retention_days": 0,
    "show_tool_output": False,
}


def settings_path() -> Path:
    return Path.home() / ".pcaid" / "settings.json"


def load_settings(path=None) -> dict:
    target = Path(path).expanduser() if path else settings_path()
    data = dict(DEFAULTS)
    try:
        with open(target, "r", encoding="utf-8", errors="replace") as handle:
            raw = json.load(handle)
        if isinstance(raw, dict):
            for key in DEFAULTS:
                if key in raw:
                    data[key] = raw[key]
    except (OSError, ValueError):
        pass
    if data.get("theme") not in THEMES:
        data["theme"] = "system"
    if data.get("preferred_mode") not in ("employee", "technician"):
        data["preferred_mode"] = "employee"
    if data.get("model_preference") not in ("auto", "light", "heavy"):
        data["model_preference"] = "auto"
    try:
        data["report_retention_days"] = max(0, int(data.get("report_retention_days") or 0))
    except (TypeError, ValueError):
        data["report_retention_days"] = 0
    data["show_tool_output"] = bool(data.get("show_tool_output"))
    return data


def save_settings(data: dict, path=None) -> str:
    target = Path(path).expanduser() if path else settings_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(target.parent, 0o700)
    except OSError:
        pass
    merged = dict(DEFAULTS)
    merged.update({key: value for key, value in (data or {}).items() if key in DEFAULTS})
    merged["schema_version"] = SETTINGS_SCHEMA_VERSION
    temporary = target.with_suffix(".tmp")
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(merged, handle, ensure_ascii=False, indent=2, sort_keys=True)
    try:
        os.chmod(temporary, 0o600)
    except OSError:
        pass
    os.replace(temporary, target)
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return str(target)
