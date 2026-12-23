"""Bot settings. Read from environment variables, then Colab Secrets."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from ..core import Limits, default_dir


class ConfigError(Exception):
    pass


def _get(name: str, default=None):
    v = os.environ.get(name)
    if v:
        return v
    try:  # Google Colab "Secrets" panel
        from google.colab import userdata  # type: ignore

        return userdata.get(name)
    except Exception:  # noqa: BLE001 - not on Colab, or secret missing/not shared
        return default


get_setting = _get   # public: env var first, then Colab Secrets


@dataclass
class BotConfig:
    token: str
    api_id: int
    api_hash: str
    owners: set
    dir: Path = field(default_factory=default_dir)
    limits: Limits = field(default_factory=Limits.bot)
    max_upload: int = 2000 * 1024**2     # Telegram bots: about 2 GB per file
    upload_timeout: float = 900.0        # seconds
    max_queue: int = 3


def load_config() -> BotConfig:
    need = {"BOT_TOKEN": _get("BOT_TOKEN"), "API_ID": _get("API_ID"),
            "API_HASH": _get("API_HASH"), "OWNER_ID": _get("OWNER_ID")}
    missing = [k for k, v in need.items() if not v]
    if missing:
        raise ConfigError(
            "Missing: " + ", ".join(missing) + ".\n"
            "Set them as environment variables or Colab Secrets (turn on 'Notebook access').\n"
            "BOT_TOKEN from @BotFather, API_ID and API_HASH from my.telegram.org, "
            "OWNER_ID = your numeric Telegram ID (send /id to the bot to see it)."
        )
    try:
        api_id = int(need["API_ID"])
        owners = {int(x) for x in str(need["OWNER_ID"]).replace(" ", "").split(",") if x}
    except ValueError:
        raise ConfigError("API_ID and OWNER_ID must be numbers (OWNER_ID may be a comma-separated list).") from None
    if not owners:
        raise ConfigError("OWNER_ID is empty.")

    cfg = BotConfig(token=need["BOT_TOKEN"], api_id=api_id, api_hash=need["API_HASH"], owners=owners)
    lim = cfg.limits
    lim.max_total = float(_get("SNAGBOX_MAX_TOTAL", 10)) * 60        # minutes
    lim.stall = float(_get("SNAGBOX_STALL", 60))                     # seconds
    lim.max_size = int(float(_get("SNAGBOX_MAX_SIZE_MB", 2000)) * 1024**2)
    cfg.upload_timeout = float(_get("SNAGBOX_UPLOAD_TIMEOUT", 15)) * 60
    return cfg
