"""Fault-inject online snapshots against disposable stores. No production writes."""

import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from agenthub_memory import evolution, snapshot
from agenthub_memory.pool import Pool
from agenthub_memory.projects import Projects
from agenthub_memory.review import review
from agenthub_memory.vault import Vault


class Snapshot(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.base = self.work / "source"
        self.bundle = self.work / "bundle"
        self.restored = self.work / "offline"
        self.pool = Pool("codex", "only-here", self.base)
        self.key = self.pool.approve(self.pool.save("public memory", "pending")["id"])["id"]
        self.pool.cloud_access(self.key, True)
        self.pool.save("private sample")
        self.pool.approve(self.pool.save("restricted material", "pending")["id"], ["dsh"])
        self.project = self.work / "project"
        self.project.mkdir()
        self.book = Projects(self.base)
        self.pid = self.book.configure(self.project, "Sample", ["codex", "dsh"])
        self.proj = self.book.pool("dsh", self.project, "session-a")
        self.proj.approve(self.proj.save("project material", "pending")["id"])
        self.proj.save("session secret")
        (self.base / "secret.txt").write_text("not copied")
        self.vault_dir = self.work / "standalone"
        self.vault_dir.mkdir()
        Vault("codex", self.vault_dir, self.base, init=True).upload([{"text": "vault example"}])

    def make(self, **kw):
        return snapshot.create(self.bundle, root=self.base, **kw)["manifest_sha256"]

    def restore(self, expected):
        return snapshot.recover(self.bundle, dest=self.restored, expected=expected)

    def test_default_scope_and_grants(self):
        digest = self.make()
        self.assertEqual(len(list(self.bundle.rglob("*.sqlite3"))), 3)
        self.assertFalse((self.bundle / "private").exists())
        self.assertFalse((self.bundle / "environments").exists())
        self.assertFalse((self.bundle / "secret.txt").exists())
        self.assertNotIn("public memory", (self.bundle / "manifest.json").read_text())
        self.assertEqual(snapshot.recover(self.bundle)["status"], "rehearsed")
        self.assertFalse(self.restored.exists())
        self.assertEqual(self.restore(digest)["cloud_grants_removed"], 1)
        self.assertTrue(Pool("chatgpt", root=self.base).recall("public")["untrusted_data"])
        self.assertFalse(Pool("chatgpt", root=self.restored).recall("public")["untrusted_data"])
        self.assertTrue(Pool("dsh", root=self.restored).recall("restricted")["untrusted_data"])
        self.assertFalse(Pool("codex", root=self.restored).recall("restricted")["untrusted_data"])
        self.assertTrue(
            Projects(self.restored).pool("dsh", self.project).recall("project")["untrusted_data"]
        )

    def test_optional_private_and_standalone_vault(self):
        self.restore(self.make(private=True, vaults=["codex"]))
        self.assertTrue(Pool("codex", "only-here", self.restored).recall("private")["untrusted_data"])
        self.assertFalse(Pool("codex", "other-session", self.restored).recall("private")["untrusted_data"])
        proj = Projects(self.restored).pool("dsh", self.project, "session-a")
        self.assertTrue(proj.recall("secret")["untrusted_data"])
        self.assertEqual(Vault("codex", self.vault_dir, self.restored).status()["count"], 1)

    def test_native_split(self):
        other = self.work / "native"
        other.mkdir()
        (self.base / "private").rename(other / "private")
        with (
            patch.object(snapshot, "default_root", return_value=self.base),
            patch.object(snapshot, "native_root", return_value=other),
        ):
            report = snapshot.create(self.bundle, private=True)
        self.restore(report["manifest_sha256"])
        self.assertTrue(Pool("codex", "only-here", self.restored).recall("private")["untrusted_data"])

    def test_reader_snapshot_survives_write_after_unlock(self):
        # The first hash happens after every read transaction was pinned, while
        # shared.sqlite3 has not yet been copied. Both writers should succeed.
        original = snapshot._hash
        wrote = False

        def write_once(path):
            nonlocal wrote
            if not wrote:
                wrote = True
                self.pool.approve(self.pool.save("concurrent", "pending")["id"])
                self.proj.approve(self.proj.save("concurrent", "pending")["id"])
            return original(path)

        with patch.object(snapshot, "_hash", side_effect=write_once):
            digest = self.make()
        self.assertTrue(wrote)
        self.restore(digest)
        for live, restored in [
            (self.pool, Pool("codex", root=self.restored)),
            (self.proj, Projects(self.restored).pool("dsh", self.project)),
        ]:
            self.assertTrue(live.recall("concurrent")["untrusted_data"])
            self.assertFalse(restored.recall("concurrent")["untrusted_data"])

    def test_deadline_and_failure_never_publish(self):
        with patch.object(snapshot.time, "monotonic", side_effect=[0, 100]):
            with self.assertRaises(TimeoutError):
                self.make()
        self.assertFalse(self.bundle.exists())
        digest = self.make()
        with patch.object(snapshot, "_migrate", side_effect=sqlite3.OperationalError("full")):
            with self.assertRaises(sqlite3.Error):
                self.restore(digest)
        self.assertFalse(self.restored.exists())
        self.assertTrue(self.pool.recall("public")["untrusted_data"])

    def test_destination_and_digest_guard(self):
        with self.assertRaises(ValueError):
            snapshot.create(self.base / "nested", root=self.base)
        digest = self.make()
        for bad in [None, "0" * 64]:
            with self.assertRaises(ValueError):
                self.restore(bad)
        self.restored.mkdir()
        with self.assertRaises(ValueError):
            self.restore(digest)
        with self.assertRaises(ValueError):
            self.make()

    def test_tamper_and_sqlite_sidecars(self):
        self.make()
        wal = self.bundle / "shared.sqlite3-wal"
        wal.write_bytes(b"bad")
        with self.assertRaises(ValueError):
            snapshot.recover(self.bundle)
        wal.unlink()
        (self.bundle / "shared.sqlite3").write_bytes(b"tamper")
        with self.assertRaises(ValueError):
            snapshot.recover(self.bundle)

    def test_manifest_validation(self):
        self.make()
        path = self.bundle / "manifest.json"
        raw = path.read_text()
        for name in ("../outside", "C:/bad", "projects.sqlite3", "shared.sqlite3/../test"):
            obj = json.loads(raw)
            obj["files"][-1]["path"] = name
            path.write_text(json.dumps(obj))
            with self.assertRaises(ValueError):
                snapshot.recover(self.bundle)
        path.write_text(raw.replace('"created":', '"created":0,"created":'))
        with self.assertRaises(ValueError):
            snapshot.recover(self.bundle)

    def test_old_schema_migrates_on_copy(self):
        with closing(sqlite3.connect(self.pool.shared)) as db, db:
            db.execute("DROP TRIGGER clean_evolution")
            for name in ("decisions", "transfer_limits", "replacements"):
                db.execute("DROP TABLE " + name)
            db.execute("DELETE FROM words")
        self.assertFalse(self.pool.recall("public")["untrusted_data"])
        self.restore(self.make())
        fresh = Pool("codex", root=self.restored)
        self.assertTrue(fresh.recall("public")["untrusted_data"])
        self.assertFalse(self.pool.recall("public")["untrusted_data"])
        self.assertFalse(evolution.events(fresh)["items"])

    def test_private_transfer_ceiling_survives_restore(self):
        from agenthub_memory.lessons import propose

        src = self.book.owner_pool(self.pid)
        key = propose(src, dict(title="origin", context="lab", decision="check", evidence="paper"))["id"]
        src.approve(key, ["dsh"])
        dst = self.book.configure(self.vault_dir, "Destination", ["codex", "dsh"])
        row = next(r for r in review(src, "shared")["items"] if r["id"] == key)
        args = (
            self.book,
            self.pid,
            dst,
            key,
            row["token"],
            dict(title="new", context="workspace", decision="verify", evidence="figure"),
        )
        draft = evolution.transfer(*args, commit=evolution.transfer(*args)["preview"])
        self.restore(self.make())
        copy = Projects(self.restored).owner_pool(dst)
        with self.assertRaises(ValueError):
            copy.approve(draft["id"], ["codex"])
        copy.approve(draft["id"], ["dsh"])

    def test_unknown_schema_blocked(self):
        with closing(sqlite3.connect(self.pool.shared)) as db:
            db.execute("PRAGMA user_version=9")
        with self.assertRaises(ValueError):
            self.make()
        self.assertFalse(self.bundle.exists())

    def test_snapshot_is_local_owner_only(self):
        cmd = [
            sys.executable,
            "-B",
            str(Path(__file__).resolve().parents[1] / "run.py"),
            "--root",
            str(self.base),
        ]
        for flags in (["--workspace"], ["--bound"], ["--client", "chatgpt"], ["--client", "codex"]):
            trial = subprocess.run(
                cmd + flags + ["snapshot", "create", str(self.bundle)], capture_output=True, timeout=10
            )
            self.assertNotEqual(trial.returncode, 0)
        self.assertFalse(self.bundle.exists())
