import asyncio
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from snagbox import drive
from snagbox.bot import picker
from snagbox.bot.archive import extract
from snagbox.bot.config import BotConfig
from snagbox.bot.logic import Session, extract_urls
from snagbox.bot.runner import JobRunner, Stats
from snagbox.bot.settings import Settings
from snagbox.cloud import Item, Listing


class IO:
    def __init__(self):
        self.sent, self.texts, self.rows = {}, [], None

    async def edit(self, text, rows=None):
        self.texts.append(text)
        self.rows = rows

    async def send(self, path, kind, caption, name, meta, progress, stop):
        self.sent[name] = path.read_bytes()

    async def close(self):
        pass


def run(files, **options):
    def fetch(item, folder, **kw):
        if item.name not in files:
            raise drive.DownloadError("gone")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / item.name).write_bytes(files[item.name])
        return folder / item.name

    names = list(files) + options.pop("missing", [])
    listing = Listing("drive", "Pack", [Item(n, 1) for n in names], True)
    with tempfile.TemporaryDirectory() as d, mock.patch.object(drive, "fetch", fetch):
        settings = Settings(Path(d, "cfg"))
        settings.set(1, thumb="off", **options)
        sess = Session("tok", "u", {"title": "Pack", "direct": True, "listing": listing}, 1)
        io = IO()
        asyncio.run(JobRunner(BotConfig("t", 1, "h", {1}, dir=Path(d, "w")), Stats(), settings).run(io, sess, "file"))
    return io, sess


class TestExtras(unittest.TestCase):
    def test_folder_as_zip(self):
        io, _ = run({"a.txt": b"A", "b.txt": b"B"}, zip=True)
        self.assertEqual(list(io.sent), ["Pack.zip"])

    def test_unzip_before_upload(self):
        with tempfile.TemporaryDirectory() as d:
            z = Path(d, "x.zip")
            with zipfile.ZipFile(z, "w") as f:
                f.writestr("one.txt", "1")
                f.writestr("../../escape.txt", "2")
            data = z.read_bytes()
            out = extract(z, Path(d, "out"), 1000)
            self.assertTrue(all(Path(d, "out") in p.parents for p in out))
            with self.assertRaises(ValueError):
                extract(z, Path(d, "small"), 1)
        io, _ = run({"x.zip": data}, unzip=True)
        self.assertEqual(sorted(io.sent), ["escape.txt", "one.txt"])

    def test_failed_files_can_be_retried(self):
        io, sess = run({"a.txt": b"A"}, missing=["lost.txt"])
        self.assertEqual([i.name for i in sess.info["failed"]], ["lost.txt"])
        self.assertEqual(io.rows[0][0][1], "r:tok")

    def test_picker_and_links(self):
        picked = set()
        picker.apply("t9.1", picked, 12)
        self.assertEqual(picked, {9})
        picker.apply("all", picked, 12)
        self.assertEqual(len(picked), 12)
        self.assertEqual(extract_urls("https://a.com/1, https://b.com/2\nhttps://a.com/1"),
                         ["https://a.com/1", "https://b.com/2"])
