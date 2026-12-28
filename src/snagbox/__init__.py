"""snagbox: phone-first downloader built on yt-dlp."""
__version__ = "0.10.0"

from .core import (  # noqa: F401
    BlockedError,
    GeoBlockedError,
    LimitError,
    Limits,
    NetworkError,
    clean_partials,
    default_dir,
    download,
    fetch_file,
    fmt_for_height,
    has_impersonate,
    limit_message,
    list_files,
    probe,
    proxy_url,
    redact_proxy,
)
