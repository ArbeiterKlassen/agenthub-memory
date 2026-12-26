"""No model dependency or external connection is required to exercise setup."""

import hashlib
import io
import json
import stat
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agenthub_memory import polyglot
from agenthub_memory.history import HistoryPolicy
from agenthub_memory.ranking import RetrievalPolicy
from agenthub_memory.semantic import LocalModel


class OfflinePreset(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for key in ("_TOKENIZER", "_MODEL"):
            original = getattr(polyglot, key)
            blob = original.name.encode()
            artifact = replace(
                original, size=len(blob), sha256=hashlib.sha256(blob).hexdigest()
            )
            (self.root / original.name).write_bytes(blob)
            handle = patch.object(polyglot, key, artifact)
            handle.start()
            self.addCleanup(handle.stop)
        self.model = self.root / polyglot._MODEL.name

    def test_roundtrip(self):
        initial = polyglot.prepare(self.root)
        self.assertEqual(len(initial["verified"]), 2)
        self.assertEqual(
            set(initial["created"]), {"encoder.toml", "retrieval.toml", "history.toml"}
        )
        policy = RetrievalPolicy.load(self.root / "retrieval.toml")
        profile = LocalModel.load(policy.encoder_manifest)
        self.assertEqual(profile.model, self.model.name)
        self.assertEqual(profile.model_sha256, polyglot._MODEL.sha256)
        self.assertEqual(profile.tokenizer_sha256, polyglot._TOKENIZER.sha256)
        self.assertEqual(profile.pooling, "mean")
        self.assertEqual((profile.document_prefix, profile.query_prefix), ("", ""))
        self.assertEqual(profile.max_length, 128)
        self.assertLessEqual(profile.batch_size, 12)
        age = HistoryPolicy.load(self.root / "history.toml")
        self.assertTrue(age.require_identifiers)
        self.assertGreater(age.minimum_coverage, HistoryPolicy().minimum_coverage)
        self.assertEqual(polyglot.prepare(self.root)["created"], [])
        self.assertEqual(
            polyglot.prepare(self.root, wide=True)["created"], ["retrieval-wide.toml"]
        )
        wide = RetrievalPolicy.load(self.root / "retrieval-wide.toml")
        self.assertLess(wide.minimum_score, policy.minimum_score)

    def test_tampering_and_missing_files(self):
        self.model.write_bytes(b"x" * polyglot._MODEL.size)
        with self.assertRaisesRegex(ValueError, "checksum"):
            polyglot.prepare(self.root)
        self.model.write_bytes(b"short")
        with self.assertRaisesRegex(ValueError, "size"):
            polyglot.prepare(self.root)
        self.model.unlink()
        with self.assertRaises(FileNotFoundError):
            polyglot.prepare(self.root)
        self.assertFalse(list(self.root.glob("*.toml")))

    def test_do_not_overwrite_modified_settings(self):
        custom = self.root / "history.toml"
        custom.write_bytes(b"private settings")
        with self.assertRaisesRegex(ValueError, "different settings"):
            polyglot.prepare(self.root, wide=True)
        self.assertEqual(custom.read_bytes(), b"private settings")
        self.assertEqual(list(self.root.glob("*.toml")), [custom])

    def test_partial_run_can_resume(self):
        previous = self.root / "encoder.toml"
        payload = polyglot._presets(False)[previous.name].replace("\n", "\r\n").encode()
        previous.write_bytes(payload)
        result = polyglot.prepare(self.root)
        self.assertEqual(result["unchanged"], [previous.name])
        self.assertEqual(previous.read_bytes(), payload)

    def test_reject_links_and_non_regular_targets(self):
        for mode, flags in (
            (stat.S_IFLNK, 0),
            (stat.S_IFREG, stat.FILE_ATTRIBUTE_REPARSE_POINT),
        ):
            data = SimpleNamespace(st_mode=mode, st_file_attributes=flags, st_size=0)
            with (
                patch.object(Path, "lstat", return_value=data),
                self.assertRaises(ValueError),
            ):
                polyglot._regular(self.model)
        (self.root / "retrieval.toml").mkdir()
        with self.assertRaises(ValueError):
            polyglot.prepare(self.root)
        self.assertFalse((self.root / "encoder.toml").exists())
        with self.assertRaises(TypeError):
            polyglot.prepare(self.root, wide=1)

    def test_diagnostics_do_not_echo_operator_paths(self):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = polyglot.main(["prepare", str(self.root / "confidential")])
        self.assertEqual(rc, 1)
        self.assertFalse(json.loads(out.getvalue())["ok"])
        self.assertNotIn("confidential", out.getvalue())
        self.assertNotIn(str(self.root), out.getvalue())


class Metadata(unittest.TestCase):
    def test_pins_and_offline_description(self):
        out = io.StringIO()
        with (
            patch("socket.socket.connect", side_effect=AssertionError),
            redirect_stdout(out),
        ):
            self.assertEqual(polyglot.main(["files"]), 0)
        data = json.loads(out.getvalue())
        self.assertEqual(len(data["files"]), 2)
        self.assertEqual(sum(f["bytes"] for f in data["files"]), 127535388)
        self.assertRegex(data["revision"], "^[0-9a-f]{40}$")
        for f in data["files"]:
            self.assertRegex(f["sha256"], "^[0-9a-f]{64}$")
            self.assertTrue(
                f["url"].startswith(
                    f"https://huggingface.co/{data['repository']}/resolve/{data['revision']}/"
                )
            )
            self.assertTrue(f["url"].endswith("/" + f["name"]))
            self.assertEqual(Path(f["name"]).name, f["name"])
