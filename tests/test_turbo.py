import asyncio
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from snagbox.bot import turbo


class Stop(Exception):
    pass


class Session:
    parts: dict = {}
    broken = False

    def __init__(self, *a, **k):
        pass

    async def start(self):
        if Session.broken:
            raise OSError("no connection")

    async def stop(self):
        pass

    async def invoke(self, rpc):
        await asyncio.sleep(0)
        Session.parts[rpc["file_part"]] = rpc["bytes"]
        return True


class Client:
    def __init__(self):
        self.normal = 0
        value = mock.AsyncMock(return_value=2)
        self.storage = types.SimpleNamespace(dc_id=value, auth_key=value, test_mode=value)

    def rnd_id(self):
        return 7

    async def save_file(self, path, **kw):
        self.normal += 1
        return "normal"


def fake_pyrogram():
    raw = types.SimpleNamespace(
        functions=types.SimpleNamespace(upload=types.SimpleNamespace(SaveBigFilePart=dict)),
        types=types.SimpleNamespace(InputFileBig=dict))
    return {"pyrogram": types.SimpleNamespace(StopTransmission=Stop, raw=raw),
            "pyrogram.session": types.SimpleNamespace(Session=Session)}


class TestTurbo(unittest.TestCase):
    def setUp(self):
        Session.parts, Session.broken = {}, False
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.file = Path(self.dir.name, "big.bin")
        self.file.write_bytes(bytes(range(256)) * 45000)  # about 11 MB
        patch = mock.patch.dict(sys.modules, fake_pyrogram())
        patch.start()
        self.addCleanup(patch.stop)
        self.client = Client()
        turbo.install(self.client)

    def upload(self, progress=None):
        return asyncio.run(self.client.save_file(str(self.file), progress=progress))

    def test_all_parts_arrive(self):
        seen = []
        result = self.upload(lambda done, total: seen.append(done))
        data = b"".join(Session.parts[i] for i in range(result["parts"]))
        self.assertEqual(data, self.file.read_bytes())
        self.assertEqual((seen[-1], self.client.normal), (len(data), 0))

    def test_falls_back(self):
        Session.broken = True
        self.assertEqual(self.upload(), "normal")

    def test_cancel_is_not_retried_with_normal_upload(self):
        def stop(*a):
            raise Stop

        with self.assertRaises(Stop):
            self.upload(stop)
        self.assertEqual(self.client.normal, 0)
