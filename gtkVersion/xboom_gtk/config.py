"""Small on-disk preferences file.

Only the last speaker address is stored. No frames, logs, credentials or
telemetry are written anywhere by this application.
"""

from __future__ import annotations

import configparser
import os
from pathlib import Path

SECTION = "connection"
KEY = "last_address"


def default_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base) if base else Path.home() / ".config"
    return root / "xboom-gtk" / "config.ini"


def load_last_address(path: Path | None = None) -> str:
    target = path or default_path()
    parser = configparser.ConfigParser()
    try:
        if not parser.read(target):
            return ""
    except (OSError, configparser.Error):
        return ""
    return parser.get(SECTION, KEY, fallback="").strip()


def save_last_address(address: str, path: Path | None = None) -> None:
    target = path or default_path()
    parser = configparser.ConfigParser()
    try:
        parser.read(target)
    except (OSError, configparser.Error):
        parser = configparser.ConfigParser()
    if not parser.has_section(SECTION):
        parser.add_section(SECTION)
    parser.set(SECTION, KEY, address)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as stream:
        parser.write(stream)
