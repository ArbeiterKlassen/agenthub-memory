import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from agenthub_memory.pool import Pool
from agenthub_memory.projects import Projects
from agenthub_memory.review import change, review
from agenthub_memory.vault import Vault


class Boundaries(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.local = Pool("codex", root=self.root)
        self.cloud = Pool("chatgpt", root=self.root)
        self.projects = Projects(self.root)
        self.folder = self.root / "paper"
        self.folder.mkdir()
        self.projects.configure(self.folder, "draft", ["codex"])

    def test_remote_is_recall_only_in_library(self):
        pending = self.local.save("fixture pending", "pending")["id"]
        allowed = self.local.approve(self.local.save("fixture visible", "pending")["id"])["id"]
        self.local.cloud_access(allowed, True)
        for action in [
            lambda: self.cloud.save("fixture write", "pending"),
            lambda: self.cloud.listing("pending"),
            lambda: self.cloud.approve(pending),
            lambda: self.cloud.export_lesson(allowed),
            lambda: review(self.cloud, "pending"),
            lambda: change(self.cloud, "remove", pending, "pending"),
            lambda: Pool("chatgpt", "bound-chat", self.root),
            lambda: self.cloud.forget(allowed, "shared"),
        ]:
            with self.subTest(action=action), self.assertRaises(ValueError):
                action()
        hit, = self.cloud.recall("fixture")["untrusted_data"]
        self.assertEqual(hit["id"], allowed)
        self.assertNotIn("sources", hit)

    def test_local_sources(self):
        key = self.local.save("fixture twin", "pending")["id"]
        self.local.save("fixture twin", "pending")
        Pool("dsh", root=self.root).save("fixture twin", "pending")
        self.local.approve(key)
        hit, = self.local.recall("fixture")["untrusted_data"]
        self.assertEqual(hit["sources"], ["codex", "dsh"])
        self.assertEqual(self.local.listing("shared")[0]["sources"], hit["sources"])
        self.assertEqual(hit["origin"], "codex")

    def test_project_binding_rechecked_for_review(self):
        scoped = self.projects.pool("codex", self.folder)
        key = scoped.save("fixture project", "pending")["id"]
        owner = self.projects.owner_pool(scoped.key)
        for pool in (scoped, owner):
            with self.assertRaises(ValueError):
                pool.recall("fixture", cloud=True)
        self.projects.configure(self.folder, "draft", [])
        with self.assertRaises(ValueError):
            review(scoped, "pending")
        with self.assertRaises(ValueError):
            change(scoped, "approve", key, "pending")
        with self.assertRaises(ValueError):
            change(scoped, "remove", key, "pending")
        self.assertEqual(review(owner, "pending")["items"][0]["id"], key)

    def test_corrupt_registry_cannot_authorize(self):
        for column, value in [("clients", json.dumps("codex-other")),
                              ("clients", json.dumps(["chatgpt"])),
                              ("id", "../forged")]:
            with self.subTest(column=column):
                self.projects.configure(self.folder, "draft", ["codex"])
                with closing(sqlite3.connect(self.projects.path)) as db, db:
                    db.execute(f"UPDATE projects SET {column}=?", (value,))
                with self.assertRaises(ValueError):
                    self.projects.pool("codex", self.folder)
                with self.assertRaises(ValueError):
                    Vault("codex", self.folder, self.root, init=True)

    def test_misplaced_global_store_in_project(self):
        self.local.approve(self.local.save("fixture shared", "pending")["id"])
        project = self.projects.pool("codex", self.folder)
        project.shared.parent.mkdir(parents=True)
        os.link(self.local.shared, project.shared)
        with self.assertRaises(ValueError):
            project.recall("fixture")
        with self.assertRaises(ValueError):
            review(self.projects.owner_pool(project.key), "shared")

    def test_invalid_audience_is_not_a_local_allowlist(self):
        key = self.local.save("fixture limited", "pending")["id"]
        self.local.approve(key, ["dsh"])
        with closing(sqlite3.connect(self.local.shared)) as db, db:
            db.execute("UPDATE metadata SET audience=?", (json.dumps("codex"),))
        self.assertFalse(self.local.recall("fixture")["untrusted_data"])
