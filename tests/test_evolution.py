"""Only temporary databases. No desktop clients or external services."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from agenthub_memory import evolution, lessons
from agenthub_memory.pool import Pool, connect, terms
from agenthub_memory.projects import Projects
from agenthub_memory.review import review, change


def entry(pool, key, state="pending"):
    return next(r for r in review(pool, state)["items"] if r["id"] == key)


class Evolution(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.owner = Pool("codex", root=self.root)
        self.reader = Pool("dsh", root=self.root)
        self.cloud = Pool("chatgpt", root=self.root)
        self.old = self.owner.approve(self.owner.save("输出：简明", "pending")["id"], ["dsh"])["id"]
        self.owner.cloud_access(self.old, True)
        self.new = self.reader.save("输出：详细", "pending")["id"]

    def args(self):
        row = entry(self.owner, self.new)
        peer, = row["similar"]
        self.assertEqual(peer["audience"], ["dsh"])
        self.assertEqual(peer["state"], "shared")
        return self.owner, row["id"], row["token"], peer["id"], peer["token"]

    def test_keep_only_removes_confirmed_candidate(self):
        args = self.args()
        result = evolution.resolve(*args, "keep")
        self.assertEqual(result["id"], self.old)
        self.assertFalse(review(self.owner, "pending")["items"])
        self.assertTrue(self.cloud.recall("输出")["untrusted_data"])
        with self.assertRaises(ValueError):
            evolution.resolve(*args, "keep")
        log = evolution.events(self.owner)
        self.assertEqual(log["counts"], review(self.owner, "shared")["counts"])
        self.assertEqual(log["items"][0]["action"], "keep")
        self.assertNotIn("输出", str(log))

    def test_similarity_only_tokenizes_each_peer_once_per_snapshot(self):
        for title in ("one two three four five", "one two three four five six", "short", "unrelated"):
            self.owner.save(title, "pending")
        with patch("agenthub_memory.review.terms", wraps=terms) as split:
            page = review(self.owner, "pending")
            self.assertEqual(split.call_count, 6)
            self.assertEqual(sum(r["reason"] == "内容相近" for i in page["items"] for r in i["similar"]), 2)
            review(self.owner, "pending")
            self.assertEqual(split.call_count, 12)

    def test_no_visibility_until_explicit_approval(self):
        prior = self.args()
        evolution.resolve(*prior, "replace")
        row = entry(self.owner, self.new)
        self.assertNotEqual(row["token"], prior[2])
        self.assertEqual(row["replacement"]["token"], prior[4])
        self.assertEqual(row["replacement"]["audience"], ["dsh"])
        self.assertFalse(row["replacement"]["stale"])
        self.assertEqual(self.reader.listing("shared")[0]["text"], "输出：简明")
        with self.assertRaises(ValueError):
            change(self.owner, "approve", self.new, "pending", clients=["codex"])
        with self.assertRaises(ValueError):
            change(self.owner, "approve", self.new, "pending", expected_token=prior[2])
        change(self.owner, "approve", self.new, "pending", expected_token=row["token"])
        self.assertFalse(self.cloud.recall("输出")["untrusted_data"])
        self.assertFalse(self.owner.listing("shared"))
        self.assertFalse(self.reader.recall("简明")["untrusted_data"])
        self.assertEqual(self.reader.recall("详细")["untrusted_data"][0]["id"], self.new)
        self.assertEqual(entry(self.owner, self.new, "shared")["previous"], self.old)
        self.assertEqual(change(self.owner, "history", self.new, "shared")["versions"][0]["id"], self.old)
        with connect(self.owner.shared) as db:
            self.assertFalse(db.execute("SELECT id FROM cloud_access").fetchone())
            self.assertEqual(db.execute("SELECT COUNT(*) FROM words").fetchone()[0], 1)
        self.assertIn("replace-approved", [e["action"] for e in evolution.events(self.owner)["items"]])

    def test_stale_after_grant_change_even_when_reverted(self):
        args = self.args()
        self.owner.cloud_access(self.old, False)
        self.owner.cloud_access(self.old, True)
        with self.assertRaises(ValueError):
            evolution.resolve(*args, "keep")
        for op in ("access", "remove", "deny-cloud", "history", "expiry", "revise"):
            with self.subTest(op=op), self.assertRaises(ValueError):
                change(self.owner, op, self.old, "shared", "输出：英文", expected_token=args[4],
                       days=3, clients=[])
        self.assertTrue(entry(self.owner, self.old, "shared")["cloud"])

    def test_replacement_stale_after_remove_then_cancel(self):
        evolution.resolve(*self.args(), "replace")
        change(self.owner, "remove", self.old, "shared")
        view = entry(self.owner, self.new)
        self.assertTrue(view["replacement"]["stale"])
        self.assertIsNone(view["replacement"]["token"])
        with self.assertRaises(ValueError):
            self.owner.approve(self.new)
        evolution.resolve(self.owner, self.new, view["token"], self.old, None, "cancel")
        self.assertIsNone(entry(self.owner, self.new)["replacement"])

    def test_candidate_changed_after_decision(self):
        evolution.resolve(*self.args(), "replace")
        token = entry(self.owner, self.new)["token"]
        self.owner.save("输出：详细", "pending")
        with self.assertRaises(ValueError):
            self.owner.approve(self.new, expected_token=token)
        with self.assertRaises(ValueError):
            change(self.owner, "revise", self.new, "pending", "输出：法语")
        change(self.owner, "access", self.old, "shared", clients=[])
        self.assertTrue(entry(self.owner, self.new)["replacement"]["stale"])
        with self.assertRaises(ValueError):
            self.owner.approve(self.new)

    def test_rollback_on_fts_error(self):
        evolution.resolve(*self.args(), "replace")
        token = entry(self.owner, self.new)["token"]
        with patch("agenthub_memory.pool.terms", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.owner.approve(self.new)
        self.assertEqual(entry(self.owner, self.new)["token"], token)
        self.assertTrue(entry(self.owner, self.old, "shared")["cloud"])

    def test_concurrent_decisions_one_winner(self):
        args = self.args()
        def run(action):
            try:
                evolution.resolve(*args, action)
                return True
            except ValueError:
                return False
        with ThreadPoolExecutor(max_workers=2) as threads:
            self.assertEqual(sum(threads.map(run, ["replace", "keep"])), 1)
        self.assertTrue(self.cloud.recall("输出")["untrusted_data"])

    def test_invalid_peers_and_cloud_rejected(self):
        unrelated = self.owner.approve(self.owner.save("作者：本人", "pending")["id"])["id"]
        args = self.args()
        with self.assertRaises(ValueError):
            evolution.resolve(*args[:3], unrelated, entry(self.owner, unrelated, "shared")["token"], "keep")
        with self.assertRaises(ValueError):
            evolution.resolve(self.cloud, *args[1:], "keep")
        with self.assertRaises(ValueError):
            evolution.events(self.cloud)
        self.assertEqual(len(review(self.owner, "shared")["items"]), 2)

    def test_old_schema_and_audit_pagination(self):
        with connect(self.owner.shared) as db:
            db.execute("DROP TRIGGER clean_evolution")
            for name in ("decisions", "replacements", "transfer_limits"):
                db.execute("DROP TABLE " + name)
        self.assertEqual(evolution.events(self.owner)["items"], [])
        evolution.resolve(*self.args(), "keep")
        for _ in range(20):
            self.owner.cloud_access(self.old, False)
        self.assertTrue(evolution.events(self.owner)["more"])
        self.assertEqual(evolution.events(self.owner, 20)["items"][0]["action"], "keep")
        self.assertFalse(evolution.events(self.owner, 20)["more"])


class Transfer(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.dirs = [self.root / p for p in ("origin", "other")]
        for d in self.dirs:
            d.mkdir()
        self.books = Projects(self.root / "store")
        self.src = self.books.configure(self.dirs[0], "Origin", ["dsh", "codex"])
        self.dst = self.books.configure(self.dirs[1], "Other", ["dsh", "codex", "agy"])
        self.origin = self.books.owner_pool(self.src)
        self.target = self.books.owner_pool(self.dst)
        self.original = dict(title="输出检查", context="换版", decision="检查日志", evidence="已测")
        self.fields = dict(title="回归检查", context="重新部署", decision="检查编译日志", evidence="可重复执行")
        self.key = lessons.propose(self.origin, self.original)["id"]
        self.origin.approve(self.key, ["dsh"])
        change(self.origin, "expiry", self.key, "shared", days=1)

    def send(self, commit=False, fields=None):
        token = entry(self.origin, self.key, "shared")["token"]
        return evolution.transfer(self.books, self.src, self.dst, self.key, token,
                                  self.fields if fields is None else fields, commit=commit)

    def test_transfer_is_sanitized_pending_only(self):
        preview = self.send()
        self.assertFalse(self.target.shared.exists())
        self.assertEqual(preview["ceiling"], ["dsh"])
        self.assertEqual(preview["text"], lessons.render(self.fields))
        result = self.send(preview["preview"])
        self.assertTrue(result["new"])
        self.assertEqual(result["state"], "pending")
        key = result["id"]
        self.assertNotEqual(key, self.key)
        row = entry(self.target, key)
        self.assertEqual(row["ceiling"], ["dsh"])
        self.assertTrue(row["lesson"])
        self.assertNotIn("输出检查", str(row))
        self.assertNotIn(self.key, str(row) + str(evolution.events(self.target)))
        with self.assertRaises(ValueError):
            self.send(preview["preview"])
        self.assertFalse(self.books.pool("dsh", self.dirs[1]).recall("回归")["untrusted_data"])
        with self.assertRaises(ValueError):
            self.target.approve(key, ["codex"])
        self.target.approve(key)
        self.assertFalse(self.books.pool("agy", self.dirs[1]).listing("shared"))
        self.assertEqual(self.books.pool("dsh", self.dirs[1]).listing("shared")[0]["id"], key)
        self.assertEqual(entry(self.target, key, "shared")["expires"], preview["expires"])
        with patch("time.time", return_value=time.time() + 2 * 86400):
            self.assertFalse(self.books.pool("dsh", self.dirs[1]).listing("shared"))

    def test_cap_survives_revisions_and_replacement(self):
        row = self.send(self.send()["preview"])
        new = change(self.target, "revise", row["id"], "pending", "回归：待复核")["id"]
        self.target.approve(new)
        pending = self.target.save("回归：应复核", "pending")["id"]
        evolution.resolve(self.target, pending, entry(self.target, pending)["token"],
                          new, entry(self.target, new, "shared")["token"], "replace")
        self.target.approve(pending)
        self.assertEqual(entry(self.target, pending, "shared")["ceiling"], ["dsh"])
        with self.assertRaises(ValueError):
            change(self.target, "access", pending, "shared", clients=["agy"])
        with self.assertRaises(ValueError):
            change(self.target, "expiry", pending, "shared", days=0)

    def test_revision_and_replacement_keep_transfer_screening(self):
        key = self.send(self.send()["preview"])["id"]
        with self.assertRaises(ValueError):
            change(self.target, "revise", key, "pending", "回归：联系 example@example.invalid")
        key = change(self.target, "revise", key, "pending", "回归：复核")["id"]
        self.target.approve(key)
        new = self.target.save("回归：见 C:/example/test.md", "pending")["id"]
        evolution.resolve(self.target, new, entry(self.target, new)["token"],
                          key, entry(self.target, key, "shared")["token"], "replace")
        with self.assertRaises(ValueError):
            self.target.approve(new)
        self.assertEqual(entry(self.target, key, "shared")["text"], "回归：复核")

    def test_pending_transfer_requires_owner_review(self):
        draft = self.send(self.send()["preview"])["id"]
        allowed = self.books.pool("dsh", self.dirs[1])
        blocked = self.books.pool("agy", self.dirs[1])
        regular = allowed.save("另一个候选", "pending")["id"]
        for client in (allowed, blocked):
            self.assertEqual([r["id"] for r in client.listing("pending")], [regular])
            self.assertEqual(client.forget(draft, "pending"), {"removed": 0})
            with self.assertRaises(ValueError):
                client.save(lessons.render(self.fields), "pending")
        self.assertEqual(entry(self.target, draft)["sources"], ["owner"])
        self.target.approve(draft)
        self.assertFalse(blocked.recall("回归")["untrusted_data"])
        with self.assertRaises(ValueError):
            blocked.export_lesson(draft)
        self.assertEqual(allowed.recall("回归")["untrusted_data"][0]["id"], draft)

    def test_approval_race_and_payload_change(self):
        preview = self.send()["preview"]
        with self.assertRaises(ValueError):
            self.send(preview, dict(self.fields, evidence="改过"))
        self.books.configure(self.dirs[1], "Other", ["dsh"])
        with self.assertRaises(ValueError):
            self.send(preview)
        change(self.origin, "access", self.key, "shared", clients=["codex"])
        with self.assertRaises(ValueError):
            self.send()
        self.assertFalse(self.target.shared.exists())

    def test_block_private_and_unstructured_sources(self):
        for state in ("private", "pending", "shared"):
            p = self.books.pool("dsh", self.dirs[0], "mock-1234")
            key = p.save("非结构化", "private" if state == "private" else "pending")["id"]
            token = "unknown"
            if state == "shared":
                p.approve(key)
                token = entry(self.origin, key, "shared")["token"]
            with self.assertRaises(ValueError):
                evolution.transfer(self.books, self.src, self.dst, key, token, self.fields)
        for dest in ("global", self.src, "unknown"):
            with self.assertRaises(ValueError):
                evolution.transfer(self.books, self.src, dest, self.key, "invalid", self.fields)
        self.assertFalse(self.target.shared.exists())

    def test_reject_paths_secrets_and_verbatim(self):
        for evidence in (r"C:\local\data", "/demo/me/a", "user@example.net",
                         "00000000000", "token=abc", "Origin", "https://example.net", "foo/bar.py"):
            with self.subTest(case=evidence), self.assertRaises(ValueError):
                self.send(fields=dict(self.fields, evidence=evidence))
        with self.assertRaises(ValueError):
            self.send(fields=self.original)
        self.assertFalse(self.target.shared.exists())
