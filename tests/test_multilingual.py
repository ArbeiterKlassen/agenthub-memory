"""Synthetic concept search checks. All data lives in temporary stores."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agenthub_memory.evaluate import _publish
from agenthub_memory.grounding import EvidencePolicy, select
from agenthub_memory.history import History
from agenthub_memory.multilingual import Lexicon, Multilingual
from agenthub_memory.pool import Pool, connect
from agenthub_memory.projects import Projects

SUBJECTS = (
    ("telescope", "望远镜", "望遠鏡"),
    ("microscope", "显微镜", "顕微鏡"),
    ("air sampler", "空气采样器", "空気採取器"),
    ("barometer", "气压计", "気圧計"),
    ("thermostat", "恒温器", "温度調節器"),
    ("data recorder", "数据记录仪", "データ記録計"),
)
FIELDS = (
    ("sampling interval", "采样间隔", "測定間隔"),
    ("maintenance cycle", "维护周期", "保守周期"),
    ("alarm threshold", "报警阈值", "警報基準"),
)


def measure():
    """For every instrument, leave one attribute unanswered in all languages."""
    with tempfile.TemporaryDirectory() as folder:
        pool = Pool("codex", root=Path(folder))
        engine = Multilingual(pool, Lexicon(SUBJECTS + FIELDS))
        cases = []
        for i, subject in enumerate(SUBJECTS):
            for j, field in enumerate(FIELDS):
                language = (i + j) % 3
                key = None
                if i % 3 != j:
                    phrase = f"{subject[language]} {field[language]}"
                    key = _publish(pool, f"{phrase} = {100 + 3 * i + j}")
                for q in range(3):
                    query = f"{subject[q]} {field[q]}"
                    kind = (
                        "missing" if not key else "same" if q == language else "cross"
                    )
                    cases.append((kind, query, key))
        report = {}
        for label, recall in (("lexical", pool.recall), ("lexicon", engine.recall)):
            counts = {kind: [0, 0] for kind in ("same", "cross", "missing")}
            for kind, query, key in cases:
                rows = recall(query, 3)["untrusted_data"]
                correct = bool(rows and rows[0]["id"] == key) if key else not rows
                counts[kind][0] += int(correct)
                counts[kind][1] += 1
            report[label] = counts
        return report


class Aliases(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.pool = Pool("codex", "local-session", self.root)
        self.lexicon = Lexicon(SUBJECTS + FIELDS)
        self.engine = Multilingual(self.pool, self.lexicon)

    def test_synthetic_matrix(self):
        report = measure()
        self.assertEqual(
            report["lexicon"],
            {"same": [12, 12], "cross": [24, 24], "missing": [18, 18]},
        )
        self.assertGreater(report["lexicon"]["cross"][0], report["lexical"]["cross"][0])

    def test_configuration(self):
        file = self.root / "lexicon.toml"
        file.write_text(
            'max_probes=1\n[[concept]]\nterms=["Point Cloud","点云","点群"]',
            encoding="utf-8-sig",
        )
        lexicon = Lexicon.load(file)
        self.assertEqual(lexicon.expand("ＰＯＩＮＴ  cloud"), ("点云",))
        self.assertEqual(lexicon.expand("点群の使い方"), ("point cloud の使い方",))
        for invalid in (
            "x=1",
            "[[concept]]\nterms=2",
            '[[concept]]\nterms=["foo","bar"]\nexec="no"',
            "[[[",
            "x" * 65537,
        ):
            file.write_text(invalid, encoding="utf-8")
            with self.assertRaises(ValueError):
                Lexicon.load(file)
        with self.assertRaises(ValueError):
            Lexicon.load(self.root)

    def test_limits_and_ambiguity(self):
        for groups in (
            (),
            (("foo",),),
            (("foo", "ＦＯＯ"),),
            (("foo", "bar"), ("baz", "BAR")),
            (("foo", "123"),),
            (("foo", "。"),),
            (("foo", "a" * 61),),
            (("foo", "bar\u200b"),),
            (tuple("word" + str(i) for i in range(9)),),
            tuple(("alias" + str(i), "name" + str(i)) for i in range(129)),
        ):
            with self.assertRaises(ValueError):
                Lexicon(groups)
        for size in (0, True, 9, 1.5):
            with self.assertRaises(ValueError):
                Lexicon(SUBJECTS, size)
        for limit in (True, 0, 11):
            with self.assertRaises(ValueError):
                self.engine.recall("望远镜", limit)

    def test_longest_phrase_and_boundaries(self):
        lex = Lexicon((("cloud", "云端"), ("point cloud", "点云"), ("café", "咖啡")))
        self.assertEqual(lex.expand("Point Cloud定位"), ("点云 定位",))
        self.assertEqual(lex.expand("offcloud cloudy cloud42"), ())
        self.assertEqual(lex.expand("CAFÉ"), ("咖啡",))
        self.assertEqual(lex.expand("decafé"), ())
        _publish(self.pool, "a point cloud")
        self.assertFalse(Multilingual(self.pool, lex).recall("云端")["untrusted_data"])

    def test_fair_probes(self):
        lex = Lexicon(SUBJECTS + FIELDS, 2)
        query = "telescope telescope sampling interval"
        self.assertEqual(lex.expand(query), ("望远镜 采样间隔", "望遠鏡 測定間隔"))
        with patch.object(self.pool, "recall", wraps=self.pool.recall) as spy:
            Multilingual(self.pool, lex).recall(query, shared_only=True)
            self.assertEqual(spy.call_count, 3)
            self.assertTrue(
                all(call.kwargs["shared_only"] for call in spy.call_args_list)
            )

    def test_unknown_query_preserves_primary(self):
        _publish(self.pool, "unrelated keyword")
        with patch.object(self.pool, "recall", wraps=self.pool.recall) as spy:
            actual = self.engine.recall("keyword", 2)
            spy.assert_called_once_with("keyword", 2, shared_only=False)
        self.assertEqual(actual, self.pool.recall("keyword", 2))

    def test_scope_and_explicit_qualifiers(self):
        _publish(self.pool, "望远镜 采样间隔 Alpha 20")
        _publish(self.pool, "望远镜 采样间隔 Beta 30", ["dsh"])
        self.pool.save("望远镜 采样间隔 Beta 28", "pending")
        self.pool.save("望远镜 采样间隔 Beta 15")
        query = "telescope sampling interval beta"
        hits = self.engine.recall(query)["untrusted_data"]
        self.assertEqual([x["state"] for x in hits], ["private"])
        self.assertFalse(self.engine.recall(query, shared_only=True)["untrusted_data"])
        self.assertFalse(self.engine.recall(query + " 99")["untrusted_data"])
        other = Multilingual(Pool("codex", "other-session", self.root), self.lexicon)
        self.assertFalse(other.recall(query)["untrusted_data"])

    def test_refresh_after_revocation(self):
        key = _publish(self.pool, "望远镜 采样间隔 32")
        recall = self.pool.recall

        def revoke(query, *args, **kwargs):
            result = recall(query, *args, **kwargs)
            if query == "望远镜":
                self.assertTrue(result["untrusted_data"])
                self.pool.forget(key, "shared")
            return result

        with patch.object(self.pool, "recall", revoke):
            self.assertFalse(self.engine.recall("telescope")["untrusted_data"])

    def test_history_integration_and_compound_identifiers(self):
        key = _publish(self.pool, "望远镜 采样间隔 25")
        with connect(self.pool.path("shared")) as db:
            db.execute("UPDATE notes SET created=1 WHERE id=?", (key,))
        for i in range(12):
            _publish(self.pool, f"校准中 望远镜 库存 {i}")
            _publish(self.pool, f"标记 采样间隔 位置 {i}")
        history = History(self.pool)
        engine = Multilingual(self.pool, self.lexicon, engine=history)
        query = "telescope sampling interval"
        with patch.object(history, "recall", wraps=history.recall) as spy:
            hits = engine.recall(query, 1)["untrusted_data"]
            self.assertEqual([r["id"] for r in hits], [key])
            spy.assert_called_once_with(query, 10, shared_only=False)
        _publish(self.pool, "显微镜 UNIT-34.7")
        self.assertFalse(engine.recall("microscope UNIT-34")["untrusted_data"])
        self.assertTrue(engine.recall("microscope UNIT-34.7")["untrusted_data"])

    def test_project_and_client_boundaries(self):
        projects = Projects(self.root)
        workspace = self.root / "workspace"
        workspace.mkdir()
        projects.configure(workspace, "lab", ["codex"])
        project = projects.pool("codex", workspace)
        _publish(self.pool, "望远镜 采样间隔 1")
        engine = Multilingual(project, self.lexicon)
        self.assertFalse(engine.recall("telescope")["untrusted_data"])
        _publish(project, "望远镜 采样间隔 2")
        self.assertEqual(
            engine.recall("telescope")["untrusted_data"][0]["state"], "project"
        )
        with self.assertRaises(ValueError):
            Multilingual(project, self.lexicon, engine=self.engine)
        projects.configure(workspace, "lab", ["dsh"])
        with self.assertRaises(ValueError):
            engine.recall("telescope")
        with self.assertRaises(ValueError):
            Multilingual(Pool("chatgpt", root=self.root), self.lexicon)
        self.pool.client = "dsh"
        with self.assertRaises(ValueError):
            self.engine.recall("telescope")

    def test_duplicate_probes_and_total_budget(self):
        for i in range(6):
            _publish(self.pool, ("telescope 望远镜 望遠鏡 " + str(i)).ljust(770, "x"))
        rows = self.engine.recall("telescope", 10)["untrusted_data"]
        self.assertEqual(len({r["id"] for r in rows}), 3)
        self.assertLessEqual(sum(len(r["text"]) for r in rows), 3000)
        self.assertEqual(len(self.engine.recall("telescope", 1)["untrusted_data"]), 1)

    def test_focus_never_supplies_typed_evidence_or_required_phrases(self):
        _publish(self.pool, "望远镜 采样间隔 尚待确认")
        query = "what sampling interval for telescope"
        hit = select(
            self.pool, self.engine.recall, query, matcher=self.engine.supported
        )
        self.assertEqual(hit["evidence_status"], "insufficient")
        self.assertEqual(hit["untrusted_data"], [])
        # A known alias must not certify a record explicitly marked unconfirmed.
        _publish(self.pool, "望远镜 采样间隔 为二十秒")
        hit = select(self.pool, self.engine.recall, query, matcher=self.engine.supported)
        self.assertEqual(hit["evidence_status"], "candidate")
        self.assertEqual([r["text"] for r in hit["untrusted_data"]], ["望远镜 采样间隔 为二十秒"])
        self.assertNotIn("sampling", hit["untrusted_data"][0]["text"])
        text = "望远镜 采样间隔 尚待确认"
        self.assertFalse(
            self.engine.supported(query, text, EvidencePolicy(required=("telescope",)))
        )
        self.assertFalse(
            self.engine.supported("how many telescope", text, EvidencePolicy())
        )
        self.assertFalse(
            self.engine.supported(
                "which location for telescope", text, EvidencePolicy()
            )
        )
