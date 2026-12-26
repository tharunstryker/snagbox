import os
import tempfile
import unittest
from unittest import mock

from snagbox import updates


class TestUpdates(unittest.TestCase):
    def test_compare(self):
        self.assertTrue(updates.is_newer("0.10.0", "0.9.9"))
        self.assertFalse(updates.is_newer("0.6.1", "0.6.1"))

    def test_checks_once_and_survives_offline(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": d}, clear=True):
            with mock.patch.object(updates, "_ask_pypi", return_value="99.0.0") as ask:
                self.assertEqual(updates.newer_version(), "99.0.0")
                self.assertEqual(updates.newer_version(), "99.0.0")
                self.assertEqual(ask.call_count, 1)
            with mock.patch.object(updates, "_ask_pypi", side_effect=OSError):
                self.assertEqual(updates.newer_version(0), "99.0.0")
