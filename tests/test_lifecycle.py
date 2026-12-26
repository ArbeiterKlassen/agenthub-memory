"""Only synthetic local stores. No host configuration or production data."""

import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from agenthub_memory import evolution, lifecycle
from agenthub_memory.owner import dispatch
from agenthub_memory.pool import Pool, connect
from agenthub_memory.projects import Projects
from agenthub_memory.review import change, review

DAY = lifecycle.DAY


class Lifecycle(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "空 格#号test"
        self.registry = Projects(self.root)
        self.book = Pool("codex", "local", self.root)
        self.now = int(time.time())
        clock = patch("time.time", return_value=self.now)
        self.clock = clock.start()
        self.addCleanup(clock.stop)

    def publish(self, text, age, expires=None, audience=None):
        self.clock.return_value = self.now - age * DAY
        key = self.book.approve(self.book.save(text, "pending", expires=expires)["id"], audience)["id"]
        self.clock.return_value = self.now
        return key

    def inspect(self, **args):
        return dispatch(self.registry, dict(op="list", state="lifecycle", space="global", **args))

    def test_absent_store_and_legacy_no_decisions_untouched(self):
        self.assertFalse(self.inspect()["items"])
        self.assertFalse(self.book.shared.exists())
        key = self.book.save("候选原文", "pending")["id"]
        with connect(self.book.shared) as db:
            db.execute("UPDATE notes SET state='shared',created=?", (self.now - 90 * DAY,))
        with connect(self.book.shared) as db:
            before = list(db.iterdump())
        (item,) = self.inspect()["items"]
        self.assertEqual(item["id"], key)
        self.assertIsNone(item["checked"])
        with connect(self.book.shared) as db:
            self.assertEqual(before, list(db.iterdump()))

    def test_boundaries_expired_and_unpublished(self):
        old = self.publish("过时", 180)
        due = self.publish("长期", 90)
        self.publish("较新", 89)
        self.publish("过期", 95, self.now)
        soon = self.publish("刚刚", 1, self.now + 7 * DAY)
        self.publish("不临期", 1, self.now + 7 * DAY + 1)
        self.book.save("未发布", "pending")
        self.book.save("对话私有")
        snapshot = self.inspect()
        self.assertEqual(snapshot["totals"], dict(all=3, due=2, expiring=1, conflict=0))
        got = snapshot["items"]
        self.assertEqual([x["id"] for x in got], [soon, old, due])
        self.assertEqual([x["stale"] for x in got], [False, True, False])
        self.assertNotIn("对话私有", str(snapshot))
        self.assertNotIn("未发布", str(snapshot))
        self.assertNotIn("过期", str(snapshot))
        self.assertEqual(self.inspect(category="due", query="长期")["totals"]["all"], 1)

    def test_cross_space_and_cloud_denied(self):
        self.publish("全局内容", 150)
        for label in ("one", "two"):
            workspace = self.root / label
            workspace.mkdir()
            key = self.registry.configure(workspace, label, ["dsh"])
            scoped = self.registry.pool("dsh", workspace)
            self.clock.return_value = self.now - 200 * DAY
            scoped.approve(scoped.save(label, "pending")["id"])
            self.clock.return_value = self.now
        result = dispatch(self.registry, dict(op="list", state="lifecycle", space=key))
        self.assertEqual([x["text"] for x in result["items"]], ["two"])
        self.assertEqual([x["text"] for x in self.inspect()["items"]], ["全局内容"])
        with self.assertRaises(ValueError):
            lifecycle.inspect(Pool("chatgpt", root=self.root))

    def test_recheck_only_updates_decisions_and_not_conflicts_or_ttl(self):
        key = self.publish("图注：简明", 92, self.now + DAY, ["dsh"])
        self.book.cloud_access(key, True)
        self.book.save("图注：详细", "pending")
        self.publish("图注=规范", 1)
        self.publish("图注:简明", 1)
        (item,) = self.inspect(category="due")["items"]
        self.assertEqual(item["reasons"], ["conflict", "expiring", "due"])
        self.assertEqual(len(item["peers"]), 2)
        self.assertEqual(item["peers"][0]["state"], "pending")
        original = [Pool(c, root=self.root).recall("图注") for c in ("codex", "dsh", "chatgpt")]
        payload = dict(op="recheck", space="global", state="shared", id=key, token=item["token"])
        for flag in (1, "true", None, False):
            with self.assertRaises(ValueError):
                dispatch(self.registry, dict(payload, confirmed=flag), console=True)
        payload["confirmed"] = True
        with self.assertRaises(ValueError):
            dispatch(self.registry, payload)
        self.assertTrue(dispatch(self.registry, payload, console=True)["rechecked"])
        self.assertEqual(self.inspect(category="due")["items"], [])
        (updated,) = self.inspect(category="expiring")["items"]
        self.assertEqual(updated["reasons"], ["conflict", "expiring"])
        self.assertEqual(updated["expires"], self.now + DAY)
        self.assertEqual(updated["checked"], self.now)
        self.assertEqual(evolution.events(self.book)["items"][0]["action"], "rechecked")
        self.assertEqual(
            original, [Pool(c, root=self.root).recall("图注") for c in ("codex", "dsh", "chatgpt")]
        )
        with self.assertRaises(ValueError):
            dispatch(self.registry, payload, console=True)

    def test_planned_replacement_cannot_be_staled_by_recheck(self):
        key = self.publish("说明：短", 95)
        (before,) = self.inspect()["items"]
        pending = self.book.save("说明：长", "pending")["id"]
        (candidate,) = review(self.book, "pending")["items"]
        evolution.resolve(self.book, pending, candidate["token"], key, before["token"], "replace")
        (item,) = self.inspect()["items"]
        self.assertFalse(item["can_recheck"])
        with self.assertRaises(ValueError):
            lifecycle.recheck(self.book, key, before["token"], True)
        self.book.approve(pending)
        self.assertFalse(self.inspect()["items"])

    def test_changed_access_and_concurrent_rechecks(self):
        key = self.publish("导航提示", 102)
        (old,) = self.inspect()["items"]
        change(self.book, "access", key, "shared", clients=["dsh"])
        with self.assertRaises(ValueError):
            lifecycle.recheck(self.book, key, old["token"], True)
        (item,) = self.inspect()["items"]

        def attempt(_):
            try:
                lifecycle.recheck(self.book, key, item["token"], True)
                return True
            except ValueError:
                return False

        with ThreadPoolExecutor(2) as worker:
            self.assertEqual(sum(worker.map(attempt, range(2))), 1)
        self.clock.return_value += DAY * 90
        self.assertTrue(self.inspect()["items"][0]["can_recheck"])

    def test_pagination_normalization_and_bounded_peers(self):
        for i in range(22):
            self.publish(f"ＰＡＰＥＲ：{i}", 1)
        first = self.inspect(query="paper")
        self.assertTrue(first["more"])
        self.assertEqual(len(first["items"]), 20)
        self.assertEqual(first["totals"]["conflict"], 22)
        self.assertTrue(all(len(item["peers"]) == 3 for item in first["items"]))
        second = self.inspect(offset=20)
        self.assertFalse(second["more"])
        self.assertEqual(len({x["id"] for x in first["items"] + second["items"]}), 22)
        for args in [dict(category="bad"), dict(offset=True), dict(query=[]), dict(offset=-1)]:
            with self.assertRaises(ValueError):
                self.inspect(**args)
