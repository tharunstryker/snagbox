"""Tell users when PyPI has a newer snagbox, and install it if they ask.

SNAGBOX_AUTO_UPDATE=1      install new versions automatically (off by default)
SNAGBOX_NO_UPDATE_CHECK=1  never contact PyPI
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Optional

from . import __version__

PYPI = "https://pypi.org/pypi/snagbox/json"
DAY = 24 * 3600


def _numbers(version: str) -> tuple:
    return tuple(int(n) for n in re.findall(r"\d+", version)[:3])


def is_newer(latest: str, current: str = __version__) -> bool:
    return _numbers(latest) > _numbers(current)


def _cache() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "snagbox" / "update.json"


def _ask_pypi() -> str:
    with urllib.request.urlopen(PYPI, timeout=3) as r:
        return json.loads(r.read())["info"]["version"]


def newer_version(max_age: float = DAY) -> Optional[str]:
    """The newer version number, or None. Never raises; asks PyPI at most once per max_age."""
    if os.environ.get("SNAGBOX_NO_UPDATE_CHECK"):
        return None
    try:
        saved = json.loads(_cache().read_text("utf-8"))
    except (OSError, ValueError):
        saved = {}
    latest = saved.get("latest", "")
    if time.time() - saved.get("checked", 0) >= max_age:
        try:
            latest = _ask_pypi()
        except Exception:  # noqa: BLE001 - offline is fine
            pass
        try:
            _cache().parent.mkdir(parents=True, exist_ok=True)
            _cache().write_text(json.dumps({"checked": time.time(), "latest": latest}), "utf-8")
        except OSError:
            pass
    return latest if latest and is_newer(latest) else None


def auto_update_enabled() -> bool:
    return os.environ.get("SNAGBOX_AUTO_UPDATE", "").lower() in ("1", "true", "yes", "on")


def install(version: str) -> bool:
    """pip install that exact release. True on success."""
    return subprocess.call([sys.executable, "-m", "pip", "install", "-U", f"snagbox=={version}"]) == 0


def warning(version: str) -> str:
    return f"⚠️ snagbox {version} is out (you have {__version__}). Update: pip install -U snagbox"
