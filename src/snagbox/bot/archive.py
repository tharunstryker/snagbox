"""Zip a downloaded folder, or safely unpack a downloaded archive."""
from __future__ import annotations

import tarfile
import zipfile
from pathlib import Path

from ..cloud import MAX_FILES, clean_name

SUFFIXES = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")


def is_archive(path: Path) -> bool:
    return path.name.lower().endswith(SUFFIXES)


def make_zip(folder: Path, dest: Path, cancel=None) -> Path:
    """Store (not compress: media barely shrinks) everything under folder."""
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_STORED, allowZip64=True) as z:
        for path in sorted(p for p in folder.rglob("*") if p.is_file()):
            if cancel is not None and cancel.is_set():
                break
            z.write(path, path.relative_to(folder))
    return dest


def _target(outdir: Path, name: str) -> Path:
    """A path inside outdir, whatever the archive claims the name is."""
    parts = [clean_name(p) for p in name.replace("\\", "/").split("/") if p not in ("", ".", "..")]
    return outdir.joinpath(*parts) if parts else outdir / "file"


def extract(path: Path, outdir: Path, max_bytes: int, cancel=None) -> list:
    """Unpack to outdir and return the files. Raises ValueError if it can't be done safely."""
    if path.name.lower().endswith(".zip"):
        archive = zipfile.ZipFile(path)
        members = [(i.filename, i.file_size, i) for i in archive.infolist() if not i.is_dir()]
        opener = archive.open
    else:
        archive = tarfile.open(path)
        members = [(m.name, m.size, m) for m in archive.getmembers() if m.isfile()]  # no links
        opener = archive.extractfile
    with archive:
        if not members or len(members) > MAX_FILES:
            raise ValueError(f"the archive is empty or has more than {MAX_FILES} files")
        if sum(size for _, size, _ in members) > max_bytes:
            raise ValueError("the unpacked files are too big")
        out, written = [], 0
        for name, _, member in members:
            if cancel is not None and cancel.is_set():
                break
            dest = _target(outdir, name)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with opener(member) as src, open(dest, "wb") as f:
                while True:
                    chunk = src.read(1 << 20)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > max_bytes:  # sizes in the header can lie
                        raise ValueError("the unpacked files are too big")
                    f.write(chunk)
            out.append(dest)
    return out
