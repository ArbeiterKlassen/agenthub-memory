import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from agenthub_memory.__main__ import dsh_request
from agenthub_memory.pool import Pool, codex_excerpt, read_lesson


class MemoryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.a = Pool("dsh", "session-a", self.root)
        self.b = Pool("dsh", "session-b", self.root)
        self.c = Pool("codex", "session-a", self.root)
        self.free = Pool("agy", root=self.root)

    def hits(self, p, q="窗函数"):
        return p.recall(q)["untrusted_data"]

    def test_boundaries(self):
        key = self.a.save("窗函数 private")["id"]
        for p in (self.b, self.c, self.free):
            self.assertFalse(self.hits(p))
        self.assertEqual(self.b.forget(key)["removed"], 0)
        self.assertEqual(self.hits(Pool("dsh", "session-a", self.root))[0]["id"], key)
        self.assertFalse(self.a.recall("窗函数", shared_only=True)["untrusted_data"])
        self.assertEqual(self.a.forget(key)["removed"], 1)
        self.assertFalse(self.hits(self.a))

    def test_review_and_revoke(self):
        key = self.a.save("窗函数 shared", "pending")["id"]
        self.assertFalse(self.hits(self.a))
        self.assertFalse(self.hits(self.free))
        self.free.approve(key)
        for p in (self.a, self.b, self.c, self.free):
            self.assertEqual(self.hits(p)[0]["id"], key)
        dup = self.c.save("窗函数   shared", "pending")["id"]
        self.assertFalse(self.free.approve(dup)["new"])
        self.assertEqual(len(self.hits(self.a)), 1)
        self.free.forget(key, "shared")
        self.assertFalse(self.hits(self.c))
        self.assertFalse(self.free.listing("pending"))

    def test_fail_closed(self):
        for value in [
            "",
            "a" * 801,
            "api_key=abc",
            "SECRET: test",
            "x\u202ey",
            "sk-" + "x" * 20,
        ]:
            with self.assertRaises(ValueError):
                self.a.save(value, "pending")
        with self.assertRaises(ValueError):
            self.free.save("test")
        with self.assertRaises(ValueError):
            self.a.save("test", "shared")
        with self.assertRaises(ValueError):
            Pool("dsh", "../bad", self.root)
        with self.assertRaises(ValueError):
            dsh_request(
                self.root,
                {
                    "session": "abcd",
                    "op": "remember",
                    "args": {"text": "T", "scope": "pending"},
                },
            )
        with self.assertRaises(ValueError):
            dsh_request(
                self.root, {"session": "abcd", "op": "approve", "args": {"key": "T"}}
            )

    def test_concurrent_duplicate(self):
        with ThreadPoolExecutor(12) as t:
            ids = list(
                t.map(
                    lambda i: self.a.save("并发窗函数 " + str(i % 16))["id"], range(96)
                )
            )
        self.assertEqual(len(set(ids)), 16)
        self.assertEqual(len(self.hits(self.a)), 5)

    def test_budget(self):
        for i in range(12):
            self.a.save("窗函数" + "x" * 780 + str(i))
        self.assertEqual(len(self.a.recall("窗函数", 10)["untrusted_data"]), 3)
        with self.assertRaises(ValueError):
            self.a.recall("abc", 11)

    def test_fts(self):
        self.a.save("SCIS 与 MyLiNeXt 的审稿记录")
        for q in ["mylinext", "SCIS", "审稿", "稿", '" OR 审稿*', "ＳＣＩＳ"]:
            self.assertTrue(self.hits(self.a, q))
        self.assertFalse(self.hits(self.a, "OccWorld"))

    def test_lesson_import(self):
        file = self.root / "test.md"
        body = "---\ntitle: 窗函数\nconfidence: 0.8\nexpires: permanent\ntimes_seen: 3\nupdated: 2026-12-16\n---\n\nHann"
        file.write_text(body, encoding="utf8")
        self.a.save(**read_lesson(file))
        self.assertTrue(self.hits(self.a, "hann"))
        self.assertFalse(self.hits(self.b))
        for upd in [
            "expires: 2000-01-01",
            "status: archived",
            "superseded_by: lesson",
            "confidence: nan",
        ]:
            file.write_text(
                body.replace(
                    "expires: permanent"
                    if "confidence" not in upd
                    else "confidence: 0.8",
                    upd,
                ),
                encoding="utf8",
            )
            with self.assertRaises(ValueError):
                self.a.save(**read_lesson(file))

    def test_export_roundtrip(self):
        key = self.a.save("论文规范\n数字需可追溯", "pending")["id"]
        with self.assertRaises(ValueError):
            self.a.export_lesson(key)
        with self.assertRaises(ValueError):
            self.a.export_lesson(self.a.save("私密")["id"])
        self.a.approve(key)
        path = self.root / "lesson.md"
        path.write_text(self.a.export_lesson(key), encoding="utf8")
        self.assertEqual(read_lesson(path)["text"], "论文规范\n数字需可追溯")

    def test_codex_excerpt(self):
        folder = self.root / "memories" / "extensions" / "ad_hoc" / "notes"
        folder.mkdir(parents=True)
        f = folder / "sample.md"
        f.write_text("omitted\nonly this\nomitted", encoding="utf8")
        self.assertEqual(codex_excerpt(f.name, 2, 2, self.root), "only this")
        for name in ["../sample.md", "rollout.jsonl", "memory_summary.md"]:
            with self.assertRaises(ValueError):
                codex_excerpt(name, 1, 1, self.root)

    def test_expiry(self):
        now = int(time.time())
        self.a.save("窗函数", expires=now + 2)
        with patch("agenthub_memory.pool.time.time", return_value=now + 3):
            self.assertFalse(self.hits(self.a))
            self.assertFalse(self.a.listing("private"))
