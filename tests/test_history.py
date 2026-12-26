import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agenthub_memory.evaluate import _publish
from agenthub_memory.history import History, HistoryPolicy
from agenthub_memory.pool import Pool, connect
from agenthub_memory.ranking import RetrievalPolicy
from agenthub_memory.semantic import Hybrid
from agenthub_memory.visibility import refresh


class Encoder:
    def __init__(self):
        self.texts = []

    def encode(self, texts):
        self.texts.extend(texts)
        return [[1.0, 0.0] for _ in texts]


class HistoricalRecall(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.pool = Pool("codex", "one-thread", self.root)
        self.engine = History(self.pool)

    def test_age_does_not_demote_specific_evidence(self):
        key = _publish(self.pool, "北岸实验站标定数据保留五年")
        with connect(self.pool.shared) as db:
            db.execute("UPDATE notes SET created=1 WHERE id=?", (key,))
        for i in range(12):
            _publish(self.pool, f"北岸实验站标定任务 {i}")
        self.assertEqual(
            self.engine.recall("北岸实验站标定数据")["untrusted_data"][0]["id"], key
        )
        enc = Encoder()
        hybrid = Hybrid(self.pool, RetrievalPolicy(candidates_per_scope=1), encoder=enc)
        h = History(self.pool, hybrid)
        self.assertEqual(h.recall("北岸实验站标定数据")["untrusted_data"][0]["id"], key)
        self.assertIn("北岸实验站标定数据保留五年", enc.texts)

    def test_codes_do_not_collide(self):
        _publish(self.pool, "T-100.3 校准报告")
        for code in ("T-100.30", "T-100", "T-101.3"):
            self.assertFalse(self.engine.recall(code + " 校准报告")["untrusted_data"])
        self.assertTrue(self.engine.recall("Ｔ-１００.３ 校准")["untrusted_data"])
        loose = History(self.pool, policy=HistoryPolicy(require_identifiers=False))
        self.assertTrue(loose.recall("T-100 校准报告")["untrusted_data"])

    def test_select_assertion_in_requested_revision(self):
        first = _publish(self.pool, "渡鸦首版的字体为宋体")
        _publish(self.pool, "渡鸦修订版的字体为黑体")
        _publish(self.pool, "渡鸦初版的字体待确认")
        _publish(self.pool, "渡鸦初版的字体，正在复审")
        for q in ["渡鸦第一版的字体是什么", "渡鸦最早那一版字体"]:
            self.assertEqual(self.engine.recall(q, 1)["untrusted_data"][0]["id"], first)
        early = _publish(self.pool, "Alpine first edition cover was orange")
        _publish(self.pool, "Alpine second edition cover was blue")
        self.assertEqual(
            self.engine.recall("Alpine original edition cover")["untrusted_data"][0][
                "id"
            ],
            early,
        )

    def test_strict_scope(self):
        key = self.pool.save("试运行安排")["id"]
        result = self.engine.recall("试运行")
        self.assertTrue(result["private_bound"])
        self.assertEqual(result["untrusted_data"][0]["id"], key)
        self.assertEqual(
            self.engine.recall("试运行", shared_only=True),
            {"private_bound": False, "untrusted_data": []},
        )
        self.assertFalse(refresh(self.pool, result["untrusted_data"], shared_only=True))
        self.assertFalse(
            History(Pool("codex", "other-thread", self.root)).recall("试运行")[
                "untrusted_data"
            ]
        )
        self.pool.forget(key)
        self.assertFalse(refresh(self.pool, result["untrusted_data"]))

    def test_revocation_during_lookup(self):
        key = self.pool.save("标定频率", "pending")["id"]
        self.pool.approve(key, audience=["codex"])
        self.assertFalse(
            History(Pool("dsh", root=self.root)).recall("标定频率")["untrusted_data"]
        )

        def revoke(pool, rows, **kw):
            pool.forget(key, "shared")
            return refresh(pool, rows, **kw)

        with patch("agenthub_memory.history.refresh", revoke):
            self.assertFalse(self.engine.recall("标定频率")["untrusted_data"])

    def test_forged_seed_and_expiry(self):
        key = _publish(self.pool, "飞行记录")
        row = self.engine.recall("飞行记录")["untrusted_data"][0]
        enc = Encoder()
        hybrid = Hybrid(self.pool, encoder=enc)
        hybrid.recall_seeded("飞行", 3, False, seeds=[dict(row, text="forged")])
        self.assertNotIn("forged", enc.texts)
        with connect(self.pool.shared) as db:
            db.execute("UPDATE notes SET expires=1 WHERE id=?", (key,))
        self.assertFalse(self.engine.recall("飞行")["untrusted_data"])
        self.assertFalse(refresh(self.pool, [row]))

    def test_bindings(self):
        with self.assertRaises(ValueError):
            History(Pool("chatgpt", root=self.root))
        with self.assertRaises(ValueError):
            History(self.pool, Hybrid(Pool("dsh", root=self.root), encoder=Encoder()))
        self.pool.client = "dsh"
        with self.assertRaises(ValueError):
            self.engine.recall("hello")

    def test_limits_and_configuration(self):
        for query, limit in [("!!", 5), ("x" * 161, 3), ("test", True), ("test", 11)]:
            with self.assertRaises(ValueError):
                self.engine.recall(query, limit)
        f = self.root / "policy.toml"
        for data in (
            "unknown=2",
            "minimum_coverage=nan",
            "semantic_candidates=true",
            "relative_floor=-1",
            "require_identifiers=1",
            "candidates_per_scope=0",
        ):
            f.write_text("[history]\n" + data, encoding="utf-8")
            with self.assertRaises(ValueError):
                HistoryPolicy.load(f)
        f.write_text("[history]\nrelative_floor=0.25", encoding="utf-8")
        self.assertEqual(HistoryPolicy.load(f).relative_floor, 0.25)

    def test_response_budget_and_parameters(self):
        for i in range(6):
            self.pool.save("报告" + str(i) + " " + "x" * 760)
        rows = self.engine.recall('"报告" OR *', 10)["untrusted_data"]
        self.assertEqual(len(rows), 3)
        self.assertTrue(
            all(
                set(r)
                == {"id", "state", "text", "origin", "created", "expires", "sources"}
                for r in rows
            )
        )
