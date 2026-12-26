import tempfile
import unittest
from pathlib import Path

from agenthub_memory.pool import Pool
from agenthub_memory.projects import Projects
from agenthub_memory.review import change, review


class TestPolicy(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.base = Path(work.name)
        self.pr = Projects(self.base / "db")
        self.one = self.base / "alpha"
        self.two = self.one / "nested"
        self.two.mkdir(parents=True)
        self.key = self.pr.configure(self.one, "one", ["codex", "agy"])
        self.pr.configure(self.two, "two", ["dsh"])
        self.a = self.pr.pool("codex", self.one, "chat-one")
        self.b = self.pr.pool("dsh", self.two, "chat-one")

    def test_access(self):
        self.a.approve(self.a.save("paper one", "pending")["id"])
        self.a.save("paper private")
        self.assertEqual(len(self.a.recall("paper")["untrusted_data"]), 2)
        self.assertEqual(
            self.pr.pool("agy", self.one).recall("paper")["untrusted_data"][0]["state"],
            "project",
        )
        self.assertFalse(self.b.recall("paper")["untrusted_data"])
        self.assertFalse(
            Pool("codex", "chat-one", self.pr.root).recall("paper")["untrusted_data"]
        )
        with self.assertRaises(ValueError):
            self.pr.pool("codex", self.two)
        with self.assertRaises(ValueError):
            self.pr.pool("codex", self.base)
        with self.assertRaises(ValueError):
            self.pr.owner_pool("../alpha")
        with self.assertRaises(ValueError):
            self.pr.configure(self.two, "two", ["chatgpt"])
        self.pr.configure(self.one, "one", [])
        with self.assertRaises(ValueError):
            self.a.recall("paper")
        with self.assertRaises(ValueError):
            self.a.save("test", "pending")

    def test_revision(self):
        k = self.a.save("图注：完整句", "pending")["id"]
        n = change(self.a, "revise", k, "pending", "图注：简洁")["id"]
        with self.assertRaises(ValueError):
            change(self.a, "approve", k, "pending")
        change(self.a, "approve", n, "pending")
        self.a.save("图注：英文", "pending")
        self.assertEqual(review(self.a, "pending")["items"][0]["similar"][0]["id"], n)
        m = change(self.a, "revise", n, "shared", "附表：来源")["id"]
        self.assertFalse(self.a.recall("简洁")["untrusted_data"])
        self.assertEqual(self.a.recall("附表")["untrusted_data"][0]["id"], m)
        self.assertEqual(review(self.a, "shared")["items"][0]["previous"], n)
        with self.assertRaises(ValueError):
            change(self.a, "remove", n, "shared")
        with self.assertRaises(ValueError):
            review(self.a, "private")
        with self.assertRaises(ValueError):
            change(self.a, "remove", n, "private")
        change(self.a, "remove", m, "shared")
        self.assertFalse(self.a.recall("附表")["untrusted_data"])
