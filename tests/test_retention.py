"""Verify local rotation and recovery against synthetic data only."""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from agenthub_memory import retention, snapshot
from agenthub_memory.pool import Pool
from agenthub_memory.retention import Repository, Schedule
from agenthub_memory.vault import Vault


class Rotation(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        self.source = self.work / "source"
        self.store = self.work / "store"
        self.repo = Repository(self.store)
        pool = Pool("codex", "local-operator", self.source)
        pool.approve(pool.save("sample-confidential", "pending")["id"])
        pool.save("private-only")

    def rotate(self, keep=1, **overrides):
        return self.repo.run(Schedule(keep=keep), force=True, root=self.source, **overrides)

    def test_preview_has_no_side_effects(self):
        self.assertTrue(self.rotate(dry_run=True)["new_store"])
        self.assertFalse(self.store.exists())
        key = self.rotate()["id"]
        plan = self.rotate(dry_run=True)
        self.assertEqual(plan["archive"], [key])
        self.assertEqual(len(self.repo.inventory()), 1)
        self.assertFalse(list((self.store / "archive").iterdir()))

    def test_force_interval_and_policy_override(self):
        key = self.rotate()["id"]
        t = int(key.split("-")[0])
        schedule = Schedule(interval=47, keep=2)
        with patch.object(retention.time, "time_ns", return_value=t + 20 * retention.NS):
            self.assertEqual(
                self.repo.run(schedule, root=self.source), {"status": "not_due", "next_in": 27}
            )
        with patch.object(retention.time, "time_ns", return_value=t + 47 * retention.NS):
            self.assertEqual(self.repo.run(schedule, root=self.source)["status"], "created")
        with patch.object(retention.time, "time_ns", return_value=t + 48 * retention.NS):
            self.assertEqual(self.rotate()["archived"], 2)
        self.assertEqual([p["area"] for p in self.repo.inventory()], ["active", "archive", "archive"])

    def test_backward_time_retains_every_point(self):
        self.rotate()
        before = self.repo.inventory()
        with patch.object(retention.time, "time_ns", return_value=0), self.assertRaises(ValueError):
            self.rotate()
        self.assertEqual(before, self.repo.inventory())

    def test_archived_points_verified_and_rehearsed(self):
        key = self.rotate()["id"]
        self.rotate()
        self.assertEqual(self.repo.check(key)["status"], "verified")
        self.assertEqual(self.repo.check(key, rehearse=True)["area"], "archive")
        self.assertFalse((self.store / "archive" / key / "private").exists())
        self.assertNotIn("sample-confidential", str(self.repo.inventory()))
        self.assertNotIn(str(self.source), (self.store / retention.MARKER).read_text())

    def test_selection_not_silently_widened(self):
        vault = self.work / "paper"
        vault.mkdir()
        Vault("codex", vault, self.source, init=True)
        result = self.rotate(private=True, vaults=["codex"])
        self.assertEqual(result["databases"], 3)
        for settings in ({}, {"private": True}, {"private": True, "vaults": ["dsh"]}):
            with self.assertRaises(ValueError):
                self.rotate(**settings)
        with self.assertRaises(ValueError):
            self.repo.run(root=vault, private=True, vaults=["codex"])
        self.assertEqual(len(self.repo.inventory()), 1)

    def test_default_source_cannot_switch_after_scope_check(self):
        alt = self.work / "other"
        Pool("codex", root=alt).save("unrelated", "pending")
        with patch.object(snapshot, "default_root", side_effect=[self.source, alt]):
            with self.assertRaisesRegex(ValueError, "source changed"):
                self.repo.run()
        self.assertEqual(self.repo.inventory(), [])

    def test_refuse_collision_with_foreign_store_and_sources(self):
        for path in (self.source, self.source / "backup", self.work):
            with self.assertRaises(ValueError):
                Repository(path).run(root=self.source)
        self.store.mkdir()
        user_file = self.store / "personal.txt"
        user_file.write_text("unchanged")
        with self.assertRaises(ValueError):
            self.rotate()
        self.assertEqual(user_file.read_text(), "unchanged")

    def test_foreign_content_never_archived(self):
        key = self.rotate()["id"]
        stray = self.store / "active" / key / "user-file"
        stray.write_text("preserve")
        with self.assertRaisesRegex(RuntimeError, "archive incomplete"):
            self.rotate()
        self.assertEqual(stray.read_text(), "preserve")
        self.assertEqual([p["area"] for p in self.repo.inventory()], ["active", "active"])

    def test_database_and_manifest_corruption(self):
        keys = [self.rotate(keep=2)["id"] for _ in range(2)]
        for key, file in zip(keys, ("shared.sqlite3", "manifest.json")):
            path = self.store / "active" / key / file
            path.write_bytes(path.read_bytes() + b" ")
            for rehearse in (False, True):
                with self.assertRaises(ValueError):
                    self.repo.check(key, rehearse=rehearse)
        with self.assertRaisesRegex(RuntimeError, "archive incomplete"):
            self.rotate()
        self.assertEqual(len(self.repo.inventory()), 3)
        self.assertFalse(list((self.store / "archive").iterdir()))

    def test_hardlinks_rejected(self):
        key = self.rotate()["id"]
        manifest = self.store / "active" / key / "manifest.json"
        alias = self.work / "alias"
        os.link(manifest, alias)
        with self.assertRaises(ValueError):
            self.repo.check(key)
        with self.assertRaisesRegex(RuntimeError, "archive incomplete"):
            self.rotate()
        self.assertEqual(alias.read_bytes(), manifest.read_bytes())

    def test_reparse_directory_rejected(self):
        self.rotate()
        orig = Path.lstat
        archive = self.store / "archive"

        def stat_value(path):
            if path == archive:

                class FakeLink:
                    st_mode = 0o040755
                    st_file_attributes = 0x400

                return FakeLink()
            return orig(path)

        with patch.object(Path, "lstat", stat_value), self.assertRaises(ValueError):
            self.rotate()
        self.assertEqual(len(self.repo.inventory()), 1)

    def test_lock_excludes_independent_process(self):
        self.rotate()
        command = [
            sys.executable,
            "-B",
            "-m",
            "agenthub_memory.retention",
            "--root",
            str(self.source),
            "--store",
            str(self.store),
            "run",
            "--force",
        ]
        with self.repo._locked():
            result = subprocess.run(
                command,
                capture_output=True,
                timeout=10,
                cwd=Path(__file__).resolve().parents[1],
                check=False,
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn(b"busy", result.stderr)
        self.assertEqual(len(self.repo.inventory()), 1)
        self.assertEqual(self.rotate()["archived"], 1)

    def test_never_retire_if_snapshot_or_rehearsal_failed(self):
        self.rotate()
        before = self.repo.inventory()
        for method in ("create", "recover"):
            with patch.object(snapshot, method, side_effect=OSError()), self.assertRaises(OSError):
                self.rotate()
            self.assertEqual(before, self.repo.inventory())
        with self.assertRaises(ValueError):
            self.repo.run(Schedule(min_free_mib=10**14), root=self.source, force=True)
        self.assertEqual(before, self.repo.inventory())

    def test_invalid_point_and_policy(self):
        self.rotate()
        for key in ("../active", "C:/bad", ".", "", "0" * 20 + "-" + "0" * 64):
            with self.assertRaises(ValueError):
                self.repo.check(key)
        for options in (
            {"keep": 0},
            {"keep": True},
            {"interval": -1},
            {"timeout": 601},
            {"min_free_mib": -1},
        ):
            with self.assertRaises(ValueError):
                Schedule(**options)

    def test_watch_runs_on_demand_and_honors_sleep_interval(self):
        output = io.StringIO()
        with (
            redirect_stdout(output),
            patch.object(retention.time, "sleep", side_effect=KeyboardInterrupt) as pause,
        ):
            rc = retention.main(
                ["--root", str(self.source), "--store", str(self.store), "watch", "--interval", "73"]
            )
        self.assertEqual(rc, 130)
        pause.assert_called_once_with(73)
        data = json.loads(output.getvalue())
        self.assertEqual(data["status"], "created")
        self.assertNotIn("sample-confidential", output.getvalue())
        for action in (["list"], ["verify", data["id"]], ["rehearse", data["id"]]):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(retention.main(["--store", str(self.store), *action]), 0)

    def test_cli_error_hides_path_and_sensitive_text(self):
        self.rotate()
        with (
            patch.object(snapshot, "create", side_effect=OSError("sensitive")),
            redirect_stderr(io.StringIO()) as err,
        ):
            rc = retention.main(["--root", str(self.source), "--store", str(self.store), "run", "--force"])
        self.assertEqual(rc, 1)
        self.assertNotIn("sensitive", err.getvalue())
        self.assertNotIn(str(self.source), err.getvalue())

    def test_forward_version_blocked_and_legacy_snapshot_rehearses(self):
        key = self.rotate()["id"]
        source = self.store / "active" / key
        path = source / "manifest.json"
        data = json.loads(path.read_text())
        with patch.object(snapshot, "__version__", "1.2.0"):
            for version in ("0.5.0", "1.0.0", "1.1.0", "1.1.9", "1.2.0"):
                data["version"] = version
                path.write_text(json.dumps(data))
                self.assertEqual(snapshot.recover(source)["status"], "rehearsed")
            for version in ("1.2.1", "1.20.0", "2.0.0", None, True, "1.01.0", "1.0.0-rc"):
                data["version"] = version
                path.write_text(json.dumps(data))
                with self.assertRaises(ValueError):
                    snapshot.recover(source)
