import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from agenthub_memory.pool import Pool, connect
from agenthub_memory.projects import Projects
from agenthub_memory.review import change, review
from agenthub_memory.lessons import propose


class Library(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.owner = Pool("codex", root=self.root)
        self.dsh = Pool("dsh", root=self.root)
        self.cloud = Pool("chatgpt", root=self.root)
        self.key = self.owner.save("输出：简明", "pending")["id"]

    def hits(self, pool):
        return [r["text"] for r in pool.recall("输出")["untrusted_data"]]

    def test_selective_and_cloud(self):
        change(self.owner, "approve", self.key, "pending", clients=["dsh"])
        self.assertFalse(self.hits(self.owner))
        self.assertFalse(self.owner.listing("shared"))
        with self.assertRaises(ValueError):
            self.owner.export_lesson(self.key)
        self.assertTrue(self.hits(self.dsh))
        self.assertTrue(self.dsh.listing("shared"))
        self.assertIn("简明", self.dsh.export_lesson(self.key))
        self.assertFalse(self.hits(self.cloud))
        change(self.owner, "allow-cloud", self.key, "shared")
        self.assertTrue(self.hits(self.cloud))
        change(self.owner, "access", self.key, "shared", clients=[])
        self.assertFalse(self.hits(self.dsh))
        self.assertTrue(self.hits(self.cloud))
        change(self.owner, "deny-cloud", self.key, "shared")
        self.assertFalse(self.hits(self.cloud))
        with self.assertRaises(ValueError):
            change(self.owner, "access", self.key, "shared", clients=["chatgpt"])

    def test_revisions_and_revoke(self):
        change(self.owner, "approve", self.key, "pending", clients=["dsh"])
        change(self.owner, "allow-cloud", self.key, "shared")
        key = change(self.owner, "revise", self.key, "shared", "输出：详细")["id"]
        self.assertFalse(self.hits(self.cloud))
        self.assertFalse(self.hits(self.owner))
        self.assertEqual(self.hits(self.dsh), ["输出：详细"])
        self.assertEqual(change(self.owner, "history", key, "shared")["versions"][0]["id"], self.key)
        change(self.owner, "remove", key, "shared")
        with connect(self.owner.shared) as db:
            self.assertFalse(db.execute("SELECT id FROM metadata").fetchone())

    def test_contributors_no_widening(self):
        self.assertFalse(self.dsh.save("输出：简明", "pending")["new"])
        change(self.owner, "approve", self.key, "pending", clients=["codex"])
        duplicate = self.dsh.save("输出：简明", "pending")["id"]
        self.assertFalse(change(self.owner, "approve", duplicate, "pending", clients=["dsh"])["new"])
        self.assertFalse(self.hits(self.dsh))
        self.assertEqual(review(self.owner, "shared")["items"][0]["sources"], ["codex", "dsh"])
        self.dsh.save("输出: 详细", "pending")
        self.assertEqual(review(self.owner, "pending")["items"][0]["similar"][0]["reason"], "同名不同内容")

    def test_expiry(self):
        self.owner.approve(self.key)
        self.owner.cloud_access(self.key, True)
        change(self.owner, "expiry", self.key, "shared", days=2)
        self.assertEqual(review(self.owner, "expiring")["counts"]["expiring"], 1)
        self.assertFalse(self.hits(self.cloud))
        with patch("time.time", return_value=time.time()+3*86400):
            self.assertFalse(self.hits(self.dsh))
            self.assertFalse(review(self.owner, "expiring")["items"])
            with self.assertRaises(ValueError):
                change(self.owner, "expiry", self.key, "shared", days=0)

    def test_project_only(self):
        project = Projects(self.root)
        folder = self.root / "paper"
        folder.mkdir()
        pid = project.configure(folder, "paper", ["codex", "dsh"])
        fields = dict(title="输出检查", context="换版", decision="检查日志", evidence="tests/check.py")
        with self.assertRaises(ValueError):
            propose(self.owner, fields)
        for c in ("codex", "dsh"):
            key = propose(project.pool(c, folder), fields)["id"]
        owner = project.owner_pool(pid)
        self.assertFalse(self.hits(owner))
        self.assertEqual(review(owner, "pending")["items"][0]["sources"], ["codex", "dsh"])
        with self.assertRaises(ValueError):
            change(owner, "approve", key, "pending", clients=["grok"])
        change(owner, "approve", key, "pending", clients=["dsh"])
        with self.assertRaises(ValueError):
            change(owner, "allow-cloud", key, "shared")
        self.assertTrue(self.hits(project.pool("dsh", folder)))
        self.assertFalse(self.hits(project.pool("codex", folder)))
        self.assertFalse(self.hits(self.dsh))
        with self.assertRaises(ValueError):
            propose(owner, dict(fields, evidence="token=redacted"))

