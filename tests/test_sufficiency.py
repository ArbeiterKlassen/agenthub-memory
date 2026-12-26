"""Answerability and late visibility regressions. Only synthetic stores are used."""

import tempfile
import unittest
from pathlib import Path

from agenthub_memory.evaluate import _publish
from agenthub_memory.grounding import EvidencePolicy, _prefix_filter, select, supported
from agenthub_memory.pairwise import PairPolicy, PairScorer
from agenthub_memory.pool import Pool, connect
from agenthub_memory.projects import Projects
from agenthub_memory.review import change, conflict_key
from agenthub_memory.sufficiency import rejection


class Score:
    def __init__(self, values, callback=lambda: None):
        self.policy = PairPolicy(0.0, logit_window=2.0)
        self.values = values
        self.queries = []
        self.callback = callback

    def score(self, query, texts):
        self.queries.append((query, texts))
        self.callback()
        return [self.values[t] for t in texts]


class TextChecks(unittest.TestCase):
    def test_refuse(self):
        for question, text, reason in [
            ("预算是多少", "预算是多少，待确认", "unconfirmed"),
            ("用哪款相机", "用哪款相机？", "question_only"),
            ("Mistral 登记地点", "Mistral 登记地点：", "unconfirmed"),
            ("How many riders?", "How many riders?", "question_only"),
            (
                "How many seats are available",
                "Train T420 leaves soon",
                "missing_quantity",
            ),
            ("Who won?", "Winner: unknown", "unconfirmed"),
            ("草稿保存间隔是多少秒？", "草稿保存间隔暂定 20 秒。", "unconfirmed"),
            (
                "What is the price of Draft mode?",
                "The price of Draft mode is tentative at $30.",
                "unconfirmed",
            ),
            (
                "Who opens the library?",
                "The library opens on Tuesday.",
                "missing_person",
            ),
            ("How many vehicles", "The fare is 22 dollars", "missing_quantity"),
            ("What is the price", "The shipment weighs 2 kg", "missing_price"),
            ("Alto 预计几分钟", "Alto v3 要十秒", "missing_unit"),
            ("Atlas v3 多少人", "Atlas v3 由甲组负责", "missing_quantity"),
            ("编号 21 的包有多少件", "编号 21 的包由码头保管", "missing_quantity"),
            ("7 号站几点开门", "7 号站开放", "missing_time"),
            ("A-120 尺寸", "A-1200 尺寸是 15 厘米", "identifier"),
            ("Amber 2.4", "Amber 2.40", "identifier"),
            ("最早一版的风格", "第二版的风格为拼贴", "identifier"),
            ("first edition colour", "second edition colour red", "identifier"),
            ("灯塔的高度是多少米", "灯塔的宽度是五米", "missing_focus"),
            (
                "What is the height of the pier",
                "The width of the pier is 2.8 m",
                "missing_focus",
            ),
            ("交付时间", "交付时间：明早，该计划已撤回", "unconfirmed"),
        ]:
            with self.subTest(question=question):
                self.assertEqual(rejection(question, text, EvidencePolicy()), reason)

    def test_support(self):
        for question, text in [
            ("负责人", "负责人是徐老师"),
            ("规格待确认的状态", "规格待确认"),
            ("Status of approval?", "Approval pending"),
            ("What time for lunch?", "Lunch at noon"),
            ("How much does admission cost?", "Admission is free."),
            ("How much does parking cost", "Parking costs twelve dollars."),
            ("Who signed the contract?", "Signed by Jay on Tuesday."),
            ("图书馆门票价格是多少", "门票免费"),
            ("截止时间", "截止时间是下午三点"),
            ("几分钟", "从轮渡站步行要五分钟"),
            ("Atlas V３ 分几组", "Atlas v3 共分 12 组"),
            ("original edition colour", "First edition colour green"),
            ("楼高多少米", "楼高 2.5 米"),
            ("V2 截止日期", "v2 资料在 2027-01-03 截止"),
            ("what format", "format: woff"),
            ("需要记住什么", "记住会议议程"),
        ]:
            with self.subTest(question=question):
                self.assertTrue(supported(question, text, EvidencePolicy()))

    def test_relaxed_by_owner_only(self):
        self.assertTrue(supported("日期", "日期待定", EvidencePolicy(assertions=False)))
        self.assertTrue(supported("X-11", "X-10", EvidencePolicy(identifiers=False)))
        self.assertFalse(
            supported("X-11", "X-10", EvidencePolicy(typed=False, focus=False))
        )
        self.assertFalse(supported("X-11", "X-11", EvidencePolicy(required=("area",))))

    def test_policy(self):
        with tempfile.TemporaryDirectory() as folder:
            f = Path(folder) / "policy.toml"
            f.write_text(
                "[evidence]\nminimum_confidence=0.5\nassertions=false\nexplain=true"
            )
            opts = EvidencePolicy.load(f)
            self.assertTrue(opts.explain)
            self.assertFalse(opts.assertions)
            self.assertEqual(opts.minimum_confidence, 0.5)
            for option in (
                "explain=1",
                "assertions='yes'",
                "minimum_confidence=nan",
                "minimum_confidence=true",
                "minimum_confidence=1.1",
                "scorer='anything'",
                "identifiers=2",
                "[pair]\nmodel='nope'",
                "[pair]\nfolder='../other'",
            ):
                with self.subTest(option=option), self.assertRaises(ValueError):
                    f.write_text("[evidence]\n" + option)
                    EvidencePolicy.load(f)

    def test_rank_contract(self):
        policy = PairPolicy(-1.0, logit_window=0.5)
        self.assertEqual(policy.order([3, 3.5, 3, 2.9], 4), [1, 0, 2])
        self.assertEqual(policy.order([-4, -5], 2), [])
        for row in ([1], [1, float("nan")], [float("inf"), 0]):
            with self.assertRaises(ValueError):
                policy.order(row, 2)
        for args in ((True,), (None,), (1, -2), (float("nan"),), (0, 1, 0), (0, 1, 11)):
            with self.assertRaises(ValueError):
                PairPolicy(*args)

    def test_local_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "tokenizer.json").write_bytes(b"{}")
            for model in ("../remote", "local.onnx"):
                with self.assertRaises(ValueError):
                    PairScorer(
                        root,
                        model=model,
                        model_sha256="a" * 64,
                        tokenizer_sha256="b" * 64,
                        minimum_logit=0,
                    )


class Select(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.pool = Pool("codex", "local-session", self.root)

    def call(self, query, *, limit=3, shared_only=False, matcher=None, **options):
        return select(
            self.pool,
            self.pool.recall,
            query,
            limit,
            settings=EvidencePolicy(**options),
            shared_only=shared_only,
            matcher=matcher,
        )

    def test_explanation_and_low_confidence(self):
        self.pool.save("网格采用红色", confidence=0.35)
        self.pool.save("网格明度待核实")
        result = self.call("网格", minimum_confidence=0.6, explain=True)
        self.assertEqual(result["evidence_status"], "insufficient")
        self.assertEqual(result["evidence_reasons"], ["low_confidence", "unconfirmed"])
        self.assertNotIn("红色", str(result))
        hit = self.call("网格")
        self.assertNotIn("evidence_reasons", hit)
        self.assertNotIn("confidence", hit["untrusted_data"][0])
        self.assertEqual(len(hit["untrusted_data"]), 1)

    def test_pair_decisions(self):
        data = {"格式包括磁带": 0.2, "格式包括纸张": 5.0, "格式包括图像": 4.5}
        for text in data:
            _publish(self.pool, text)
        self.pool.save("格式待确认")
        judge = Score(data)
        out = self.call("格式", scorer=judge, explain=True, limit=1)
        self.assertEqual([x["text"] for x in out["untrusted_data"]], ["格式包括纸张"])
        self.assertEqual(set(judge.queries[0][1]), set(data))
        self.assertIn("weak_pair", out["evidence_reasons"])
        out = self.call("格式", scorer=Score(dict.fromkeys(data, -10)))
        self.assertEqual(out["evidence_status"], "insufficient")
        self.assertFalse(out["untrusted_data"])

    def test_no_private_or_limited_model_inputs(self):
        self.pool.save("蓝色 self")
        _publish(self.pool, "蓝色 visible")
        _publish(self.pool, "蓝色 dsh", ["dsh"])
        judge = Score({"蓝色 visible": 1})
        out = self.call("蓝色", shared_only=True, scorer=judge)
        self.assertEqual(judge.queries, [("蓝色", ["蓝色 visible"])])
        self.assertFalse(out["private_bound"])
        self.assertEqual(out["evidence_status"], "candidate")

    def test_rogue_rows_and_scope_forgery(self):
        judge = Score({})

        def fake(*args, **kwargs):
            return {
                "private_bound": True,
                "untrusted_data": [
                    {"id": "x", "text": "not a note", "state": "shared"}
                ],
            }

        out = select(self.pool, fake, "note", settings=EvidencePolicy(scorer=judge))
        self.assertEqual(out["evidence_status"], "changed")
        self.assertFalse(judge.queries)
        with self.assertRaises(ValueError):
            select(self.pool, fake, "note", shared_only=True)

    def test_change_mid_score(self):
        for action in ("revoke", "expire", "edit", "lower", "conflict"):
            with self.subTest(action=action):
                text = action + " mode=compact"
                key = _publish(self.pool, text, ["codex"])

                def mutate(action=action, key=key):
                    if action == "revoke":
                        change(self.pool, "access", key, "shared", clients=["dsh"])
                    elif action == "conflict":
                        _publish(self.pool, action + " mode=wide")
                    else:
                        with connect(self.pool.shared) as db:
                            clause = {
                                "expire": "expires=1",
                                "edit": "text='unrelated'",
                                "lower": "confidence=0",
                            }[action]
                            db.execute(
                                "UPDATE notes SET " + clause + " WHERE id=?", (key,)
                            )

                judge = Score({text: 2}, mutate)
                out = self.call(
                    action, scorer=judge, minimum_confidence=0.25, explain=True
                )
                self.assertFalse(out["untrusted_data"])
                self.assertEqual(
                    out["evidence_status"],
                    "conflict" if action == "conflict" else "changed",
                )
                self.assertNotIn(text, str(out))

    def test_revocation_in_matcher(self):
        key = self.pool.save("blue cloth")["id"]

        def deny(*args):
            self.pool.forget(key)
            return True

        judge = Score({"blue cloth": 1})
        result = self.call("blue", matcher=deny, scorer=judge)
        self.assertEqual(result["evidence_status"], "changed")
        self.assertEqual(result["untrusted_data"], [])
        self.assertEqual(judge.queries, [])

    def test_lower_confidence_before_pair_batch(self):
        key = _publish(self.pool, "blue cloth", ["codex"])
        judge = Score({"blue cloth": 1})

        def lower(*args):
            with connect(self.pool.shared) as db:
                updated = db.execute(
                    "UPDATE notes SET confidence = 0.1 WHERE id = ?", (key,)
                )
                self.assertEqual(updated.rowcount, 1)
            return True

        result = self.call("blue", matcher=lower, scorer=judge, minimum_confidence=0.25)
        self.assertEqual(result["evidence_status"], "changed")
        self.assertEqual(judge.queries, [])

    def test_conflict_prefix_keeps_all_equivalent_spellings(self):
        samples = [
            "aB",
            "A B",
            "重复字段",
            "A组方案",
            "a\u0301gua",
            "aB\u0301cd",
            "🌿组",
            "春雨",
            "spring",
            "tab\tspace",
            "ſpring",
            "ＳＰＲＩＮＧ",
            "ﬁeld",
            "ßa",
        ]
        rows = [
            prefix + key + sep + "val"
            for prefix in ("", " ", "\t")
            for key in samples
            for sep in (":", "：", " =", "＝", "﹕", "﹦")
        ]
        with connect(self.pool.shared) as db:
            db.execute("CREATE TEMP TABLE candidates(text TEXT)")
            db.executemany("INSERT INTO candidates VALUES(?)", [(r,) for r in rows])
            for keys in [{conflict_key(row)} for row in rows[: len(samples) * 6]] + [
                {"ab", "spring", "春雨", "重复字段"},
                {"a组方案", "ss a"},
            ]:
                condition, args = _prefix_filter(keys)
                found = {
                    r[0]
                    for r in db.execute(
                        "SELECT text FROM candidates n WHERE " + condition, args
                    )
                }
                expected = {r for r in rows if conflict_key(r) in keys}
                self.assertTrue(expected <= found)

    def test_contradiction_outside_the_fts_shortlist(self):
        _publish(self.pool, "AX group: dawn")
        other = _publish(self.pool, "ＡＸ group﹕noon")
        with connect(self.pool.shared) as db:
            db.execute(
                "DELETE FROM words WHERE rowid=(SELECT rowid FROM notes WHERE id=?)",
                (other,),
            )
        self.assertEqual(self.call("dawn", limit=1)["evidence_status"], "conflict")

    def test_matcher_cannot_relax_other_guards(self):
        _publish(self.pool, "blue cloth pending")
        self.assertFalse(
            self.call("blue", matcher=lambda *args: True)["untrusted_data"]
        )

    def test_projects(self):
        projects = Projects(self.root)
        work = self.root / "sample"
        work.mkdir()
        projects.configure(work, "example", ["codex"])
        self.pool = projects.pool("codex", work)
        _publish(self.pool, "ticket state=open")
        judge = Score({"ticket state=open": 1.0})
        hit = self.call("ticket", scorer=judge)["untrusted_data"]
        self.assertEqual(hit[0]["state"], "project")
        judge.callback = lambda: projects.configure(work, "example", ["dsh"])
        with self.assertRaises(ValueError):
            self.call("ticket", scorer=judge)

    def test_binding_change(self):
        self.pool.save("blue room")
        with self.assertRaises(ValueError):
            self.call(
                "blue",
                scorer=Score(
                    {"blue room": 1}, lambda: setattr(self.pool, "client", "dsh")
                ),
            )

    def test_invalid_budget(self):
        for limit in (False, 0, 11, 2.0):
            with self.assertRaises(ValueError):
                self.call("test", limit=limit)
        with self.assertRaises(ValueError):
            self.call("test", shared_only=0)
