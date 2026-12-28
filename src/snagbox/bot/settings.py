"""Per-owner bot settings, kept in a small JSON file so they survive restarts."""
from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULTS = {"channel": None, "channel_title": "", "thumb": "auto", "as_doc": False, "shots": 0, "zip": False, "unzip": False}
SHOT_CHOICES = (0, 1, 3, 5, 10)


class Settings:
    def __init__(self, folder: Path = None):
        self.folder = Path(folder) if folder else (
            Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "snagbox")
        self.file = self.folder / "bot-settings.json"
        try:
            self.data = json.loads(self.file.read_text("utf-8"))
        except (OSError, ValueError):
            self.data = {}

    def get(self, user: int) -> dict:
        return {**DEFAULTS, **self.data.get(str(user), {})}

    def set(self, user: int, **changes) -> None:
        self.data[str(user)] = {**self.get(user), **changes}
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data), "utf-8")
        tmp.replace(self.file)

    def thumb_path(self, user: int) -> Path:
        return self.folder / f"thumb-{user}.jpg"


def menu(s: dict, has_thumb: bool) -> tuple:
    """(text, rows) of the main /settings screen."""
    where = f"Channel: {s['channel_title']}" if s["channel"] else "My private chat (PM)"
    thumb = {"auto": "Automatic", "custom": "My picture", "off": "Off"}[s["thumb"]]
    upload = "File" if s["as_doc"] else "Video"
    shots = s["shots"] or "Off"
    text = (f"⚙️ Settings\n\n📤 Upload to: {where}\n🖼 Thumbnail: {thumb}"
            f"\n🎞 Videos upload as: {upload}\n📸 Screenshots: {shots}")
    if s["thumb"] == "custom" and not has_thumb:
        text += "\n\n⚠️ No picture saved yet. Open Thumbnail and add one."
    zipped = "One zip" if s["zip"] else "File by file"
    unzip = "Extract" if s["unzip"] else "Keep"
    text += f"\n🗜 Folders: {zipped}\n📂 Archives: {unzip}"
    return text, [[(f"🗜 Folders: {zipped}", "s:zip")], [(f"📂 Archives: {unzip}", "s:unzip")],
                  [("📤 Upload destination", "s:dest")], [("🖼 Thumbnail", "s:thumb")],
                  [(f"🎞 Upload as: {upload}", "s:as")], [(f"📸 Screenshots: {shots}", "s:shots")],
                  [("✖ Close", "s:close")]]
