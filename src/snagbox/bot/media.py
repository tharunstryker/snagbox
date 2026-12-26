"""ffmpeg helpers (thumbnails, screenshots) and splitting of oversized files."""
from __future__ import annotations

import random
import shutil
import subprocess
from pathlib import Path
from typing import Optional

VIDEO_EXT = {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
_SCALE = "scale=320:320:force_original_aspect_ratio=decrease"


def _frame(source: Path, dest: Path, at: Optional[float] = None, scale: bool = False) -> Optional[Path]:
    if not shutil.which("ffmpeg"):
        return None
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    if at is not None:
        cmd += ["-ss", f"{at:.2f}"]
    cmd += ["-i", str(source), "-frames:v", "1"]
    if scale:
        cmd += ["-vf", _SCALE]
    try:
        subprocess.run([*cmd, "-q:v", "3", str(dest)], capture_output=True, timeout=60, check=True)
    except (subprocess.SubprocessError, OSError):
        return None
    return dest if dest.is_file() and dest.stat().st_size else None


def make_thumb(source: Path, dest: Path, duration: Optional[int] = None) -> Optional[Path]:
    """A small JPEG: a random frame of a video, or the picture itself."""
    ext = source.suffix.lower()
    if ext in VIDEO_EXT:
        return _frame(source, dest, random.uniform(0.1, 0.6) * duration if duration else 0, True)
    if ext in IMAGE_EXT:
        return _frame(source, dest, None, True)
    return None


def screenshots(source: Path, outdir: Path, count: int, duration: Optional[int]) -> list:
    """[(path, seconds)] at random moments, in time order."""
    if not count or not duration:
        return []
    step = duration / count
    out = []
    for i in range(count):  # one random moment in each equal slice
        at = random.uniform(i * step, (i + 1) * step * 0.98)
        shot = _frame(source, outdir / f"shot{i}.jpg", at)
        if shot:
            out.append((shot, at))
    return out


def part_count(size: int, limit: int) -> int:
    return max(1, -(-size // limit))


def write_part(source: Path, index: int, limit: int) -> Path:
    """Copy part number `index` (from 0) of source into name.001, name.002, ..."""
    dest = source.with_name(f"{source.name}.{index + 1:03d}")
    left = limit
    with open(source, "rb") as src, open(dest, "wb") as out:
        src.seek(index * limit)
        while left:
            chunk = src.read(min(left, 1 << 20))
            if not chunk:
                break
            out.write(chunk)
            left -= len(chunk)
    return dest
