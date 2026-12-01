"""Persistent user settings (JSON under ~/.config/torrentguard)."""

from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import asdict, fields
from typing import Any

CONFIG_DIR = os.path.join(os.path.expanduser("~"), ".config", "torrentguard")
CONFIG_PATH = os.path.join(CONFIG_DIR, "settings.json")


def load() -> dict[str, Any]:
    try:
        with open(CONFIG_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save(data: dict[str, Any]) -> bool:
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".settings-", dir=CONFIG_DIR)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2, sort_keys=True)
                fh.write("\n")
            os.chmod(tmp, 0o600)
            os.replace(tmp, CONFIG_PATH)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        return True
    except OSError:
        return False


def settings_dict(settings: Any) -> dict[str, Any]:
    return asdict(settings)


def apply_dict(settings: Any, data: dict[str, Any]) -> Any:
    """Copy known keys from a dict onto a Settings dataclass, type-coerced."""
    known = {f.name: f.type for f in fields(settings)}
    for key, value in data.items():
        if key not in known:
            continue
        current = getattr(settings, key)
        try:
            if isinstance(current, bool):
                if isinstance(value, bool):
                    pass
                elif isinstance(value, str):
                    text = value.strip().lower()
                    if text in ("1", "true", "yes", "on"):
                        value = True
                    elif text in ("0", "false", "no", "off", ""):
                        value = False
                    else:
                        continue
                elif isinstance(value, (int, float)):
                    value = bool(value)
                else:
                    continue
            elif isinstance(current, float):
                value = float(value)
                if not math.isfinite(value):
                    continue
            elif isinstance(current, int):
                value = int(value)
            elif current is None and isinstance(value, (int, float)):
                value = float(value)
        except (TypeError, ValueError):
            continue
        setattr(settings, key, value)
    return settings
