import tempfile
import unittest
from pathlib import Path

from agenthub_memory import evolution
from agenthub_memory.evaluate import _publish
from agenthub_memory.grounding import EvidencePolicy, select, supported
from agenthub_memory.owner import dispatch
from agenthub_memory.pool import Pool, connect
from agenthub_memory.projects import Projects


class Evidence(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.projects = Projects(self.root)
        self.pool = Pool("codex", "session1", self.root)

    def test_select(self):
        _publish(self.pool, "导游须持证上岗。")
        result = select(self.pool, self.pool.recall, "导游有多少人")
        self.assertEqual(result["evidence_status"], "insufficient")
        self.assertEqual(result["untrusted_data"], [])
        self.assertEqual(
            select(self.pool, self.pool.recall, "missing")["evidence_status"], "empty"
        )
        self.assertEqual(
            select(self.pool, self.pool.recall, "导游")["evidence_status"], "candidate"
        )

    def test_scope_and_late_conflict(self):
        _publish(self.pool, "聚会时间：晚上")
        _publish(self.pool, "聚会时间=明早", ["dsh"])
        self.pool.save("聚会时间：中午", "pending")
        self.assertEqual(
            select(self.pool, self.pool.recall, "聚会时间")["evidence_status"],
            "candidate",
        )
        self.pool.save("聚会时间：明早")
        self.assertEqual(
            select(self.pool, self.pool.recall, "聚会时间", 1)["evidence_status"],
            "conflict",
        )
        self.assertFalse(
            select(self.pool, self.pool.recall, "聚会时间", 1)["untrusted_data"]
        )
        self.assertEqual(
            select(self.pool, self.pool.recall, "聚会时间", 1, shared_only=True)[
                "evidence_status"
            ],
            "candidate",
        )
        with self.assertRaises(ValueError):
            select(Pool("chatgpt", root=self.root), self.pool.recall, "聚会时间")

    def test_access_revoked(self):
        key = _publish(self.pool, "设备清单")

        def changed(*args, **kwargs):
            result = self.pool.recall(*args, **kwargs)
            self.pool.forget(key, "shared")
            return result

        self.assertEqual(
            select(self.pool, changed, "设备")["evidence_status"], "changed"
        )

    def test_settings(self):
        f = self.root / "settings.toml"
        f.write_text('[evidence]\nrequired=["cost"]\ntyped=false')
        config = EvidencePolicy.load(f)
        self.assertFalse(supported("train", "train", config))
        self.assertTrue(supported("how much", "the cost varies", config))
        self.assertFalse(supported("how many seats", "new train", EvidencePolicy()))
        for body in ('typed="yes"', "unknown=true", 'required="a"', "required=[1]"):
            f.write_text("[evidence]\n" + body)
            with self.assertRaises(ValueError):
                EvidencePolicy.load(f)

    def decision(self, a, b):
        with connect(self.pool.shared) as db:
            x, y = [
                evolution.token(self.pool, db, evolution.note(db, k, "shared"))
                for k in (a, b)
            ]
        return dict(
            space="global",
            op="adjudicate",
            keep=a,
            retire=b,
            keep_token=x,
            retire_token=y,
        )

    def test_case_sensitive_values_are_reviewable(self):
        from agenthub_memory.review import compare
        from agenthub_memory.lifecycle import _candidates
        import time

        for key, first, second in (
            ("腕表功耗", "5mW", "5MW"),
            ("uplink rate", "10Mb/s", "10MB/s"),
            ("source directory", "/Data/LibA", "/data/liba"),
        ):
            with self.subTest(key=key):
                left, right = f"{key}={first}", f"{key}：{second}"
                self.assertEqual(compare(left, right), "同名不同内容")
                self.assertEqual(compare(left, f"{key.upper()}: {first}"), "重复候选")
                a, b = [_publish(self.pool, text) for text in (left, right)]
                self.assertEqual(
                    select(self.pool, self.pool.recall, key, 1)["evidence_status"],
                    "conflict",
                )
                with connect(self.pool.shared) as db:
                    flags = list(_candidates(db, int(time.time()), key))
                self.assertEqual({row["id"] for row in flags}, {a, b})
                self.assertEqual(
                    dispatch(self.projects, self.decision(a, b)),
                    dict(kept=a, expired=b),
                )

    def test_versioned_decision(self):
        a, b = [_publish(self.pool, t) for t in ("Language: en", "language=fr")]
        data = self.decision(a, b)
        with self.assertRaises(ValueError):
            dispatch(self.projects, data, console=True)
        for token in ("keep_token", "retire_token"):
            with self.assertRaises(ValueError):
                dispatch(self.projects, {**data, token: "stale"})
        self.assertEqual(dispatch(self.projects, data), dict(kept=a, expired=b))
        with self.assertRaises(ValueError):
            dispatch(self.projects, data)
        result = select(self.pool, self.pool.recall, "language")
        self.assertEqual([r["id"] for r in result["untrusted_data"]], [a])
        with connect(self.pool.shared) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM notes").fetchone()[0], 2)

    def test_do_not_mix_grants_or_fields(self):
        a, b, c = [
            _publish(self.pool, t)
            for t in ("day: Monday", "day: Tuesday", "night: Friday")
        ]
        d = _publish(self.pool, "day: Sunday", ["codex"])
        for key in (c, d):
            with self.assertRaises(ValueError):
                dispatch(self.projects, self.decision(a, key))
        self.pool.cloud_access(b, True)
        with self.assertRaises(ValueError):
            dispatch(self.projects, self.decision(a, b))
