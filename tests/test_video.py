import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from snagbox.bot.media import make_streamable, probe_video, split_video


def make(path, *codec, seconds=6):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25",
                    "-f", "lavfi", "-i", "sine", "-t", str(seconds), *codec, str(path)], check=True)
    return path


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class TestVideo(unittest.TestCase):
    def test_mkv_becomes_faststart_mp4(self):
        with tempfile.TemporaryDirectory() as d:
            src = make(Path(d, "a.mkv"), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "ac3")
            out = make_streamable(src, probe_video(src))
            info, data = probe_video(out), out.read_bytes()
            self.assertEqual((out.suffix, info["vcodec"], info["acodec"]), (".mp4", "h264", "aac"))
            self.assertLess(data.index(b"moov"), data.index(b"mdat"))

    def test_unplayable_is_left_alone(self):
        with tempfile.TemporaryDirectory() as d:
            src = make(Path(d, "a.mkv"), "-c:v", "libx264", "-pix_fmt", "yuv420p10le", "-c:a", "aac")
            self.assertIsNone(make_streamable(src, probe_video(src)))

    def test_every_part_plays(self):
        with tempfile.TemporaryDirectory() as d:
            src = make(Path(d, "a.mp4"), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "25",
                       "-c:a", "aac", seconds=20)
            limit = src.stat().st_size // 3
            parts = split_video(src, probe_video(src), limit)
            self.assertGreater(len(parts), 2)
            for part in parts:
                self.assertLessEqual(part.stat().st_size, limit)
                self.assertEqual(probe_video(part)["vcodec"], "h264")
