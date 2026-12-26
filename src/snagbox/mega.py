"""Public Mega file and folder links. Needs the `cryptography` package
(Termux: pkg install python-cryptography)."""
from __future__ import annotations

import base64
import json
import random
import re
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from yt_dlp.utils import DownloadError

from .cloud import MAX_FILES, Item, Listing, clean_name, open_url, stream

API = "https://g.api.mega.co.nz/cs"
ERRORS = {-2: "the link is invalid", -3: "Mega is busy, try again", -4: "too many requests, try later",
          -9: "the file or folder no longer exists", -11: "access denied", -16: "it was taken down",
          -17: "transfer quota reached, try later", -18: "temporarily unavailable"}


def parse(url: str) -> Optional[tuple]:
    """(kind, handle, key, inner_handle) for a Mega link, else None."""
    u = urlparse(url)
    if u.hostname not in ("mega.nz", "mega.co.nz"):
        return None
    m = re.match(r"/(file|folder)/([\w-]+)", u.path)
    if m:
        key, _, rest = u.fragment.partition("/")
        inner = rest.split("/")[-1] if rest else ""
        return (m.group(1), m.group(2), key, inner) if key else None
    m = re.match(r"(F?)!([\w-]+)!([\w-]+)", u.fragment)
    if m:
        return ("folder" if m.group(1) else "file"), m.group(2), m.group(3), ""
    return None


def b64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def _cipher(key: bytes, mode: str, iv: bytes = b""):
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError:
        raise DownloadError("Mega needs the cryptography package. Termux: pkg install python-cryptography") from None
    m = {"ecb": lambda: modes.ECB(), "cbc": lambda: modes.CBC(iv), "ctr": lambda: modes.CTR(iv)}[mode]()
    return Cipher(algorithms.AES(key), m)


def unpack_key(key: bytes) -> tuple:
    """A 32-byte file key holds the AES key and the CTR start value. Folder keys are 16 bytes."""
    if len(key) == 32:
        aes = bytes(a ^ b for a, b in zip(key[:16], key[16:]))
        return aes, key[16:24] + b"\0" * 8
    if len(key) == 16:
        return key, b""
    raise DownloadError("The Mega link's key is incomplete.")


def read_name(attr: str, aes: bytes) -> str:
    d = _cipher(aes, "cbc", b"\0" * 16).decryptor()
    raw = d.update(b64(attr)) + d.finalize()
    if not raw.startswith(b"MEGA{"):
        raise DownloadError("Couldn't read the name. Is the Mega link's key complete?")
    return json.loads(raw[4:].rstrip(b"\0").decode("utf-8", "replace")).get("n") or "file"


def _api(command: dict, folder: str = ""):
    url = f"{API}?id={random.randint(1, 10**9)}" + (f"&n={folder}" if folder else "")
    with open_url(url, data=json.dumps([command]).encode(), headers={"Content-Type": "application/json"}) as r:
        reply = json.loads(r.read())
    value = reply[0] if isinstance(reply, list) else reply
    if isinstance(value, int):
        raise DownloadError(f"Mega says: {ERRORS.get(value, f'error {value}')}.")
    return value


def _folder_items(nodes: list, folder_key: bytes, handle: str, inner: str) -> tuple:
    by_id, names, keys = {n["h"]: n for n in nodes}, {}, {}
    for n in nodes:
        enc = n.get("k", "").split("/")[0].split(":")[-1]
        if not enc:
            continue
        raw = b64(enc)
        d = _cipher(folder_key, "ecb").decryptor()
        keys[n["h"]] = d.update(raw) + d.finalize()
        names[n["h"]] = read_name(n["a"], unpack_key(keys[n["h"]])[0])
    root = next((n["h"] for n in nodes if n.get("p") not in by_id), None)

    def chain(h):
        out, seen = [], set()
        while h in by_id and h not in seen:
            seen.add(h)
            out.append(h)
            h = by_id[h].get("p")
        return out

    items = []
    for n in nodes:
        h = n["h"]
        if n.get("t") != 0 or h not in keys or (inner and inner not in chain(h)):
            continue
        parents = [clean_name(names.get(p, "folder"), "folder") for p in chain(h)[1:] if p != root]
        items.append(Item(clean_name(names[h]), n.get("s", 0), "/".join(reversed(parents)),
                          {"node": h, "folder": handle, "key": keys[h]}))
    if len(items) > MAX_FILES:
        raise DownloadError(f"That folder has more than {MAX_FILES} files.")
    return names.get(inner or root, "Mega folder"), items


def resolve(url: str) -> Listing:
    parsed = parse(url)
    if not parsed:
        raise DownloadError("That isn't a complete Mega link (the part after # is needed).")
    kind, handle, key, inner = parsed
    if kind == "file":
        info = _api({"a": "g", "p": handle})
        name = clean_name(read_name(info["at"], unpack_key(b64(key))[0]))
        return Listing("mega", name, [Item(name, info["s"], data={"public": handle, "key": b64(key)})])
    nodes = _api({"a": "f", "c": 1, "r": 1, "ca": 1}, handle).get("f") or []
    title, items = _folder_items(nodes, unpack_key(b64(key))[0], handle, inner)
    if not items:
        raise DownloadError("That Mega folder has no files.")
    return Listing("mega", clean_name(title, "Mega folder"), items, True)


def fetch(item: Item, outdir: Path, limits=None, on_progress=None, cancel=None) -> Path:
    d = item.data
    if "public" in d:
        info = _api({"a": "g", "g": 1, "p": d["public"]})
    else:
        info = _api({"a": "g", "g": 1, "n": d["node"]}, d["folder"])
    if "g" not in info:
        raise DownloadError("Mega didn't give a download address.")
    aes, start = unpack_key(d["key"])
    decrypt = _cipher(aes, "ctr", start).decryptor()
    with open_url(info["g"]) as r:
        return stream(r, Path(outdir) / item.name, info["s"], limits, on_progress, cancel, decrypt.update)
