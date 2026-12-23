"""snagbox: phone-first downloader built on yt-dlp."""
__version__ = "0.3.2"

from .core import (  # noqa: F401
    BlockedError,
    LimitError,
    Limits,
    NetworkError,
    clean_partials,
    default_dir,
    download,
    fetch_file,
    fmt_for_height,
    limit_message,
    list_files,
    probe,
)
