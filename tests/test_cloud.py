import asyncio
import base64
import io as iolib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from snagbox import drive, mega
from snagbox.bot.config import BotConfig
from snagbox.bot.logic import Session
from snagbox.bot.media import part_count, write_part
from snagbox.bot.runner import JobRunner, Stats
from snagbox.bot.settings import Settings
from snagbox.cloud import Item, Listing, clean_name


class Response:
    def __init__(self, data, headers=None):
        self.buf, self.headers = iolib.BytesIO(data), headers or {}

    def read(self, n=-1):
        return self.buf.read(n)

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


def b64(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def enc(key, mode, data, iv=b""):
    e = mega._cipher(key, mode, iv).encryptor()
    return e.update(data) + e.finalize()


class TestNames(unittest.TestCase):
    def test_android_safe(self):
        self.assertEqual(clean_name("uc?id=1.mp4"), "uc_id=1.mp4")
        self.assertTrue(clean_name("é" * 300 + ".zip").endswith(".zip"))


class TestDrive(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(drive.parse("https://drive.google.com/file/d/ab_1/view?usp=drivesdk")[:2], ("file", "ab_1"))
        self.assertEqual(drive.parse("https://drive.google.com/drive/folders/xy-2")[:2], ("folder", "xy-2"))

    def test_folder_page(self):
        page = ('<title>Stuff</title><div class="flip-entry" id="entry-a">'
                '<a href="https://drive.google.com/file/d/AAA/view?usp=drive_web">'
                '<div class="flip-entry-title">a &amp; b.txt</div></a></div>'
                '<div class="flip-entry" id="entry-b"><a href="https://drive.google.com/drive/folders/BBB">'
                '<div class="flip-entry-title">sub</div></a></div>')
        self.assertEqual(drive.parse_folder(page),
                         ("Stuff", [("file", "AAA", "a & b.txt"), ("folder", "BBB", "sub")]))

    def test_download(self):
        headers = {"Content-Disposition": 'attachment; filename="x?.bin"', "Content-Length": "5"}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(
                drive, "open_url", lambda *a, **k: Response(b"hello", headers)):
            path = drive.fetch(Item("x", data={"id": "1"}), Path(d))
            self.assertEqual((path.name, path.read_bytes()), ("x_.bin", b"hello"))


class TestMega(unittest.TestCase):
    """Builds a fake folder encrypted the way Mega does it."""

    def test_folder_list_and_download(self):
        folder_key, file_key, plain = bytes(range(16)), bytes(range(32, 64)), b"secret data" * 100
        aes, start = mega.unpack_key(file_key)

        def attr(key, name):
            raw = b"MEGA" + json.dumps({"n": name}).encode()
            return b64(enc(key, "cbc", raw + b"\0" * (-len(raw) % 16), b"\0" * 16))

        nodes = [{"h": "root", "p": "x", "t": 1, "k": "root:" + b64(enc(folder_key, "ecb", folder_key)),
                  "a": attr(folder_key, "My folder")},
                 {"h": "f1", "p": "root", "t": 0, "s": len(plain),
                  "k": "root:" + b64(enc(folder_key, "ecb", file_key)), "a": attr(aes, "one.bin")}]

        def fake_open(url, data=None, headers=None, timeout=20):
            if data is None:
                return Response(enc(aes, "ctr", plain, start))
            cmd = json.loads(data)[0]["a"]
            reply = {"f": nodes} if cmd == "f" else {"g": "https://file", "s": len(plain)}
            return Response(json.dumps([reply]).encode())

        with tempfile.TemporaryDirectory() as d, mock.patch.object(mega, "open_url", fake_open):
            listing = mega.resolve(f"https://mega.nz/folder/abc#{b64(folder_key)}")
            self.assertEqual((listing.title, listing.items[0].name, listing.size), ("My folder", "one.bin", len(plain)))
            self.assertEqual(mega.fetch(listing.items[0], Path(d)).read_bytes(), plain)


class FakeIO:
    def __init__(self):
        self.sent, self.texts, self.photos, self.closed = [], [], [], False

    async def edit(self, text, rows=None):
        self.texts.append(text)

    async def send(self, path, kind, caption, name, meta, progress, stop):
        self.sent.append((name, kind, path.read_bytes()))

    async def close(self):
        self.closed = True


class TestRunner(unittest.TestCase):
    def test_folder_with_split_and_one_failure(self):
        def fetch(item, folder, **kw):
            if item.name == "bad.bin":
                raise drive.DownloadError("nope")
            folder.mkdir(parents=True, exist_ok=True)
            (folder / item.name).write_bytes(b"0123456789")
            return folder / item.name

        listing = Listing("drive", "F", [Item("a.bin", 10), Item("bad.bin", 1)], True)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(drive, "fetch", fetch):
            cfg = BotConfig("t", 1, "h", {1}, dir=Path(d), max_upload=4)
            sess = Session("tok", "u", {"title": "F", "direct": True, "listing": listing}, 1)
            io = FakeIO()
            asyncio.run(JobRunner(cfg, Stats()).run(io, sess, "file"))
        self.assertEqual([s[0] for s in io.sent], ["a.bin.001", "a.bin.002", "a.bin.003"])
        self.assertEqual(b"".join(s[2] for s in io.sent), b"0123456789")
        self.assertIn("1 of 2 files uploaded", io.texts[-1])
        self.assertTrue(any("file 1 of 2" in t for t in io.texts))

    def test_parts(self):
        self.assertEqual(part_count(9, 4), 3)


class TestSettings(unittest.TestCase):
    def test_persist(self):
        with tempfile.TemporaryDirectory() as d:
            Settings(d).set(5, shots=3, channel=-100123)
            self.assertEqual((Settings(d).get(5)["shots"], Settings(d).get(5)["channel"]), (3, -100123))


class TestDriveEntries(unittest.TestCase):
    def test_colab_and_docs_entries(self):
        def entry(eid, href, name):
            return (f'<div class="flip-entry" id="entry-{eid}"><a href="{href}">'
                    f'<div class="flip-entry-title">{name}</div></a></div>')

        page = (entry("N1", "https://colab.research.google.com/drive/N1", "bot.ipynb")
                + entry("D1", "https://docs.google.com/document/d/D1/edit", "Notes"))
        self.assertEqual(drive.parse_folder(page)[1],
                         [("file", "N1", "bot.ipynb"), ("document", "D1", "Notes")])
