"""ffmpeg helpers (thumbnails, screenshots) and splitting of oversized files."""
from __future__ import annotations

import json
import random
import shutil
import subprocess
import time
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


# ------------------------------------------------------- playable videos ---
# Telegram plays MP4 with H.264/HEVC (8-bit) picture and AAC/MP3 sound, with the index at the front.
PLAYABLE_VIDEO = {"h264", "hevc"}
PLAYABLE_PIX = {"yuv420p", "yuvj420p"}
PLAYABLE_AUDIO = {"aac", "mp3"}


def probe_video(path: Path) -> Optional[dict]:
    """Codec, size and length of a video, or None if ffprobe can't read it."""
    if not shutil.which("ffprobe"):
        return None
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
            capture_output=True, timeout=60, check=True).stdout
        data = json.loads(out)
        video = next(s for s in data["streams"] if s.get("codec_type") == "video"
                     and not s.get("disposition", {}).get("attached_pic"))
    except (subprocess.SubprocessError, OSError, ValueError, KeyError, StopIteration):
        return None
    audio = next((s for s in data["streams"] if s.get("codec_type") == "audio"), None)
    width, height = video.get("width") or 0, video.get("height") or 0
    turns = [d.get("rotation", 0) for d in video.get("side_data_list", [])]
    turns.append(video.get("tags", {}).get("rotate", 0))
    if any(abs(int(float(t))) % 180 == 90 for t in turns):  # phone videos stored sideways
        width, height = height, width
    length = data.get("format", {}).get("duration") or video.get("duration") or 0
    return {"vcodec": video.get("codec_name"), "pix": video.get("pix_fmt"),
            "acodec": audio.get("codec_name") if audio else None,
            "width": width, "height": height, "duration": int(float(length))}


def can_play(info: dict) -> bool:
    return info["vcodec"] in PLAYABLE_VIDEO and info["pix"] in PLAYABLE_PIX


def _ffmpeg(args: list, cancel=None, timeout: float = 1800) -> bool:
    """Run ffmpeg, stopping it on Cancel or timeout. True on success."""
    try:
        proc = subprocess.Popen(["ffmpeg", "-y", "-nostdin", "-loglevel", "error", *args],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return False
    end = time.monotonic() + timeout
    try:
        while proc.poll() is None:
            if (cancel is not None and cancel.is_set()) or time.monotonic() > end:
                return False
            time.sleep(0.2)
        return proc.returncode == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def make_streamable(path: Path, info: dict, cancel=None) -> Optional[Path]:
    """Repack into MP4 (picture untouched, sound converted only if needed). None if it failed."""
    if not can_play(info) or not shutil.which("ffmpeg"):
        return None
    outdir = path.parent / "ready"
    outdir.mkdir(exist_ok=True)
    out = outdir / (path.stem + ".mp4")
    sound = ["-c:a", "copy"] if info["acodec"] in PLAYABLE_AUDIO else ["-c:a", "aac", "-b:a", "192k"]
    tag = ["-tag:v", "hvc1"] if info["vcodec"] == "hevc" else []
    ok = _ffmpeg(["-i", str(path), "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "copy", *tag, *sound,
                  "-movflags", "+faststart", str(out)], cancel)
    if ok and out.stat().st_size:
        return out
    out.unlink(missing_ok=True)
    return None


def split_video(path: Path, info: dict, limit: int, cancel=None) -> Optional[list]:
    """Cut into parts that each play on their own. None if that isn't possible."""
    size = path.stat().st_size
    if not info.get("duration") or not shutil.which("ffmpeg"):
        return None
    outdir = path.parent / "parts"
    for fill in (0.9, 0.7):  # cuts land on keyframes, so parts are uneven
        shutil.rmtree(outdir, ignore_errors=True)
        outdir.mkdir()
        seconds = max(1, info["duration"] * limit * fill / size)
        ok = _ffmpeg(["-i", str(path), "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-f", "segment",
                      "-segment_time", f"{seconds:.2f}", "-reset_timestamps", "1",
                      "-segment_format_options", "movflags=+faststart",
                      str(outdir / f"{path.stem} - part %02d.mp4")], cancel)
        parts = sorted(outdir.glob("*.mp4"))
        if not ok:
            break
        if parts and all(p.stat().st_size <= limit for p in parts):
            return parts
    shutil.rmtree(outdir, ignore_errors=True)
    return None
