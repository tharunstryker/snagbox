"""Bot tests. No Telegram needed: a fake IO object stands in for the Pyrogram adapter."""
import asyncio
import functools
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from http.server import ThreadingHTTPServer as _S
from pathlib import Path
from unittest import mock

from snagbox import Limits, download, probe
from snagbox.bot import logic
from snagbox.bot.config import BotConfig, ConfigError, load_config
from snagbox.bot.runner import JobRunner, Stats
from tests.test_core import H, PAYLOAD

INFO = {"title": "My Video", "duration": 125, "uploader": "Chan", "has_audio": True,
        "heights": [1080, 720, 480, 360, 240],
        "sizes": {1080: 90_000_000, 720: 25_000_000, 480: 14_000_000, 360: 9_000_000, 240: 0}}


class FakeIO:
    def __init__(self):
        self.edits, self.sent, self.closed = [], [], False

    async def edit(self, text, rows=None):
        self.edits.append((text, rows))

    async def send(self, path, kind, caption, name, meta, progress, should_stop):
        progress(10, 100)
        self.sent.append({"kind": kind, "caption": caption, "name": name,
                          "existed": Path(path).exists(), "size": Path(path).stat().st_size})

    async def close(self):
        self.closed = True

    @property
    def last(self):
        return self.edits[-1][0]

    @property
    def last_rows(self):
        return self.edits[-1][1]


class TestLogic(unittest.TestCase):
    def test_extract_url(self):
        self.assertEqual(logic.extract_url("look https://youtu.be/abc?si=1 nice"), "https://youtu.be/abc?si=1")
        self.assertEqual(logic.extract_url("(https://x.com/a)."), "https://x.com/a")
        self.assertIsNone(logic.extract_url("no link here"))
        self.assertIsNone(logic.extract_url(None))

    def test_quality_rows(self):
        rows = logic.quality_rows("tok", INFO)
        flat = [b for r in rows for b in r]
        labels = [l for l, _ in flat]
        self.assertIn("720p · ~23.8M", labels)
        self.assertIn("🎧 Audio (m4a)", labels)
        self.assertEqual(labels[-1], "✖ Close")
        self.assertTrue(all(len(d) < 64 for _, d in flat))          # Telegram callback limit
        below = logic.quality_rows("tok", INFO, below=480, audio=False)
        self.assertEqual([l.split()[0] for l, _ in [b for r in below for b in r]][:-1], ["360p", "240p"])

    def test_best_when_no_heights(self):
        rows = logic.quality_rows("t", {"heights": [], "has_audio": True})
        self.assertEqual(rows[0][0][1], "q:t:best")

    def test_cb_roundtrip(self):
        self.assertEqual(logic.parse_cb(logic.cb("abc", "720")), ("abc", "720"))
        self.assertIsNone(logic.parse_cb("garbage"))

    def test_sessions_expire(self):
        st = logic.SessionStore(ttl=0.05)
        s = st.new("u", INFO, 1)
        self.assertIs(st.get(s.token), s)
        time.sleep(0.1)
        self.assertIsNone(st.get(s.token))

    def test_progress_text(self):
        t = logic.progress_text("⬇️", "Downloading", "720p", {"done": 5e6, "total": 10e6, "percent": 50, "speed": 2e6, "eta": 3})
        self.assertIn("50%", t)
        self.assertIn("ETA 3s", t)


class TestConfig(unittest.TestCase):
    def test_missing(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ConfigError) as cm:
                load_config()
        self.assertIn("BOT_TOKEN", str(cm.exception))

    def test_ok_and_owners(self):
        env = {"BOT_TOKEN": "1:x", "API_ID": "123", "API_HASH": "h", "OWNER_ID": "5, 6"}
        with mock.patch.dict(os.environ, env, clear=True):
            cfg = load_config()
        self.assertEqual(cfg.owners, {5, 6})
        self.assertEqual(cfg.limits.max_total, 600)

    def test_bad_number(self):
        env = {"BOT_TOKEN": "1:x", "API_ID": "abc", "API_HASH": "h", "OWNER_ID": "5"}
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaises(ConfigError):
                load_config()


class AsyncBase(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = _S(("127.0.0.1", 0), H)
        cls.srv.daemon_threads = True
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def make(self, url_path="/ok.mp4", **kw):
        self.tmp = Path(tempfile.mkdtemp())
        lim = kw.pop("limits", Limits(max_total=600, stall=60, max_size=2 * 1024**3))
        cfg = BotConfig(token="x", api_id=1, api_hash="h", owners={1}, dir=self.tmp, limits=lim, **kw)
        self.stats = Stats()
        self.runner = JobRunner(cfg, self.stats)
        self.store = logic.SessionStore()
        self.sess = self.store.new(self.base + url_path, dict(INFO), 1)
        self.io = FakeIO()


class TestRunner(AsyncBase):
    async def test_success(self):
        self.make()
        await self.runner.run(self.io, self.sess, "480")
        self.assertEqual(len(self.io.sent), 1)
        s = self.io.sent[0]
        self.assertTrue(s["existed"])
        self.assertEqual(s["kind"], "video")
        self.assertIn("480p", s["caption"])
        self.assertEqual(s["name"], "My Video.mp4")
        self.assertTrue(self.io.closed)
        self.assertEqual(self.stats.ok, 1)
        self.assertFalse((self.tmp / self.sess.token).exists())      # cleaned up

    async def test_timeout_message_and_retry_buttons(self):
        self.make("/drip.mp4", limits=Limits(max_total=2, stall=60, max_size=2 * 1024**3))
        await self.runner.run(self.io, self.sess, "480")
        self.assertIn("took too long", self.io.last)
        self.assertIn("Try another link", self.io.last)
        labels = [l for r in self.io.last_rows for l, _ in r]
        self.assertTrue(any(l.startswith("360p") for l in labels), labels)
        self.assertFalse(any(l.startswith("720p") for l in labels))   # only LOWER qualities
        self.assertEqual(self.io.sent, [])
        self.assertEqual(self.stats.failed, 1)
        self.assertFalse((self.tmp / self.sess.token).exists())

    async def test_stall_message(self):
        self.make("/hang.mp4", limits=Limits(max_total=600, stall=3, max_size=2 * 1024**3))
        await self.runner.run(self.io, self.sess, "480")
        self.assertIn("stopped sending data", self.io.last)

    async def test_cancel(self):
        self.make("/drip.mp4")
        task = asyncio.create_task(self.runner.run(self.io, self.sess, "480"))
        await asyncio.sleep(1.5)
        self.assertTrue(self.runner.is_active(self.sess.token))
        self.assertTrue(self.runner.cancel_token(self.sess.token))
        await asyncio.wait_for(task, 20)
        self.assertIn("Cancelled", self.io.last)
        self.assertEqual(self.io.sent, [])
        self.assertFalse(self.runner.is_active(self.sess.token))

    async def test_too_big_for_telegram(self):
        self.make(max_upload=1000)
        await self.runner.run(self.io, self.sess, "480")
        self.assertIn("Too big for Telegram", self.io.last)
        self.assertEqual(self.io.sent, [])
        self.assertFalse((self.tmp / self.sess.token).exists())

    async def test_queue_full(self):
        self.make(max_queue=0)
        await self.runner.run(self.io, self.sess, "480")
        self.assertIn("Too many jobs", self.io.last)

    async def test_one_at_a_time(self):
        self.make("/drip.mp4", limits=Limits(max_total=2, stall=60, max_size=2 * 1024**3))
        s2 = self.store.new(self.base + "/ok.mp4", dict(INFO), 1)
        io2 = FakeIO()
        t1 = asyncio.create_task(self.runner.run(self.io, self.sess, "480"))
        await asyncio.sleep(0.5)
        t2 = asyncio.create_task(self.runner.run(io2, s2, "480"))
        await asyncio.sleep(0.5)
        self.assertIn("Queued", io2.edits[0][0])
        await asyncio.wait_for(asyncio.gather(t1, t2), 30)
        self.assertEqual(len(io2.sent), 1)          # second job ran after the first finished
        self.assertEqual(self.io.sent, [])

    async def test_probe(self):
        info = await asyncio.to_thread(probe, self.base + "/ok.mp4")
        self.assertIn("title", info)
        self.assertFalse(info["is_live"])


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class TestAudio(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.srvdir = Path(tempfile.mkdtemp())
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=duration=2:size=320x240:rate=15",
                        "-f", "lavfi", "-i", "sine=duration=2", "-shortest", "-pix_fmt", "yuv420p",
                        str(self.srvdir / "clip.mp4")], check=True)
        handler = functools.partial(SimpleHTTPRequestHandler, directory=str(self.srvdir))
        handler.log_message = lambda *a, **k: None
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), type("Q", (SimpleHTTPRequestHandler,), {
            "log_message": lambda *a, **k: None,
            "__init__": lambda s, *a, **k: SimpleHTTPRequestHandler.__init__(s, *a, directory=str(self.srvdir), **k)}))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/clip.mp4"

    def tearDown(self):
        self.srv.shutdown()

    async def test_audio_only_core(self):
        out = Path(tempfile.mkdtemp())
        path = await asyncio.to_thread(download, self.url, "best", out, quiet=True, audio_only=True)
        self.assertEqual(path.suffix, ".m4a")
        self.assertTrue(path.exists())

    async def test_audio_job_and_video_meta(self):
        tmp = Path(tempfile.mkdtemp())
        cfg = BotConfig(token="x", api_id=1, api_hash="h", owners={1}, dir=tmp)
        runner, store, io = JobRunner(cfg, Stats()), logic.SessionStore(), FakeIO()
        s = store.new(self.url, dict(INFO), 1)
        await runner.run(io, s, "audio")
        self.assertEqual(io.sent[0]["kind"], "audio")
        s2 = store.new(self.url, dict(INFO), 1)
        io2 = FakeIO()
        await runner.run(io2, s2, "480")
        self.assertEqual(io2.sent[0]["kind"], "video")


class TestApp(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        try:
            import pyrogram  # noqa: F401
        except ImportError:
            self.skipTest("pyrofork not installed")

    async def test_build_app_registers_handlers(self):
        from snagbox.bot.app import build_app
        cfg = BotConfig(token="1:x", api_id=1, api_hash="h", owners={7})
        app, stats, runner = build_app(cfg)      # built inside a running loop, like run_forever()
        await asyncio.sleep(0.2)
        mine = [h for hs in app.dispatcher.groups.values() for h in hs
                if type(h).__name__ != "ConversationHandler"]      # pyrofork adds its own
        self.assertEqual(len(mine), 8)

    async def test_owner_filter(self):
        from types import SimpleNamespace as NS
        from snagbox.bot.app import owner_filter
        f = owner_filter({7})
        self.assertTrue(await f(None, NS(from_user=NS(id=7))))
        self.assertFalse(await f(None, NS(from_user=NS(id=8))))
        self.assertFalse(await f(None, NS(from_user=None)))


if __name__ == "__main__":
    unittest.main()
