"""Telegram bot front-end. Install with: pip install "snagbox[bot]" """
from .config import BotConfig, ConfigError, load_config  # noqa: F401


def run_forever(*args, **kwargs):
    from .app import run_forever as _run

    return _run(*args, **kwargs)


def main() -> int:
    from .app import main as _main

    return _main()
