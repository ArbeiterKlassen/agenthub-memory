import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agenthub_memory.doctor import diagnose
from agenthub_memory.pool import CLIENTS


class Doctor(unittest.TestCase):
    def test_isolated_default(self):
        with tempfile.TemporaryDirectory() as work, patch("tempfile.tempdir", work), \
                patch("agenthub_memory.pool.default_root", side_effect=AssertionError), \
                patch("agenthub_memory.pool.native_root", side_effect=AssertionError), \
                patch("agenthub_memory.projects.default_root", side_effect=AssertionError):
            report = diagnose()
            self.assertTrue(report["ok"], report)
            self.assertEqual(set(report["clients"]), set(CLIENTS))
            for client in report["clients"].values():
                self.assertEqual(client["host"], "unverified")
                self.assertEqual(client["stdio"], "not_run")
            self.assertFalse(list(Path(work).iterdir()))
            self.assertNotIn(work, json.dumps(report))
            self.assertNotIn("canary", json.dumps(report))

    def test_no_details_on_failure(self):
        with patch("agenthub_memory.doctor._probe", side_effect=ValueError("private_text")):
            report = diagnose()
        self.assertFalse(report["ok"])
        self.assertNotIn("private_text", json.dumps(report))

    def test_one_client_failure_is_not_green(self):
        with patch("agenthub_memory.doctor.Vault.search", side_effect=ValueError("private_text")):
            report = diagnose()
        self.assertFalse(report["ok"])
        self.assertEqual(report["clients"]["dsh"]["step"], "vault")
        self.assertEqual(report["clients"]["chatgpt"]["engine"], "pass")
        self.assertNotIn("private_text", json.dumps(report))
