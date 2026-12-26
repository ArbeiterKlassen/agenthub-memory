"""Development cases for answerability. No real data, UI or network needed."""

from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agenthub_memory import __version__
from agenthub_memory.evaluate import _publish
from agenthub_memory.grounding import EvidencePolicy, select
from agenthub_memory.history import History, HistoryPolicy
from agenthub_memory.pool import Pool, connect
from agenthub_memory.ranking import RetrievalPolicy

# Each row provides a fact, a direct request, a reformulation, and an absent field.
CASES = (
    (
        "灯塔监测使用红外相机。",
        "灯塔监测使用什么相机",
        "灯塔用哪类成像设备",
        "灯塔监测的负责人是谁",
    ),
    (
        "松树数据集的授权截止日期是三月十日。",
        "松树数据集的授权截止日期",
        "松树样本允许用到哪天",
        "松树数据集使用什么分辨率",
    ),
    (
        "隔离区的字体为思源宋体。",
        "隔离区的字体是什么",
        "隔离区用的字形叫什么",
        "隔离区的字号是多少",
    ),
    (
        "日海站的信号灯位于北门。",
        "日海站的信号灯在哪里",
        "日海站从哪儿能看到灯",
        "日海站的信号灯归谁管",
    ),
    (
        "潮汐日志以公制单位记录深度。",
        "潮汐日志用什么单位",
        "潮汐日志测深的单位制",
        "潮汐日志发布在哪个平台",
    ),
    (
        "泉眼水样编号在玻璃瓶底部。",
        "泉眼水样编号在哪里",
        "如何找到泉眼样品的标签",
        "泉眼水样由谁保管",
    ),
    (
        "鹿岗无线电站每晚八点开播。",
        "鹿岗无线电站几点开播",
        "鹿岗电台晚上何时开始",
        "鹿岗电台使用哪个频道",
    ),
    (
        "晨星设备 v2 的设计电压为 6 伏。",
        "晨星设备 v2 的设计电压是多少",
        "晨星 v2 要用几伏供电",
        "晨星设备 v2 的设计电流是多少",
    ),
    (
        "Raven build artifacts go to the depot.",
        "Where do Raven build artifacts go",
        "Where are Raven bundles sent",
        "Who signs Raven releases",
    ),
    (
        "The library accepts Nimbus manuscripts in PDF.",
        "Nimbus manuscripts in what format",
        "How should I submit a Nimbus paper",
        "Who approves Nimbus manuscripts",
    ),
    (
        "Harbor mission control opens on Saturday.",
        "Which day is Harbor mission control open",
        "When can I visit the Harbor control room",
        "Who operates Harbor mission control",
    ),
    (
        "Cedar parking costs twelve dollars.",
        "How much does Cedar parking cost",
        "What is the fee to park at Cedar",
        "How many parking spaces does Cedar have",
    ),
    (
        "The Orchard job queue is maintained by Mira.",
        "Who maintains the Orchard queue",
        "Who looks after Orchard jobs",
        "Where does Orchard store job logs",
    ),
    (
        "The Orion depot moved to Florence in 2024.",
        "Where did the Orion depot move",
        "Which city is Orion based in",
        "How much does it cost to ship from Orion",
    ),
    (
        "The Fern counter uses a blue lamp.",
        "What lamp does the Fern counter use",
        "Which color is the light on Fern",
        "What is the lifetime of the Fern lamp",
    ),
    (
        "Press P to pause the Willow demo.",
        "How to pause the Willow demo",
        "Can I suspend the Willow demonstration",
        "How do I quit the Willow demo",
    ),
)

# Known false friends. A query copied into a task is not a recorded answer.
TRAPS = (
    ("林荫计划由谁负责", "林荫计划由谁负责？"),
    ("手稿提交时间", "手稿提交时间：明早，现已作废。"),
    ("方舟归档地点", "方舟归档地点尚未确定。"),
    ("航线 v3 起点", "航线 v30 起点是南岸。"),
    ("角石报告有多少页", "角石报告编号 1732 已放入阅读列表。"),
    ("远足路线的宽度是多少米", "远足路线的长度为 300 米。"),
    ("Who owns ALP-9", "Jo owns ALP-90."),
    ("Where is the Indigo review", "Indigo review location pending."),
    ("How many Larch workers", "Larch is documented in issue #602."),
    ("Quartz deadline", "Quartz deadline: TBD"),
    ("Moonstone release date", "Moonstone release date?"),
    ("Price of Drift", "Drift v1.2 has a new logo."),
)


def run(folder, factory):
    pool = Pool("codex", root=folder)
    questions = []
    keys = []
    for fact, direct, paraphrase, missing in CASES:
        key = _publish(pool, fact)
        keys.append(key)
        questions.extend(
            [
                ("direct", direct, key),
                ("paraphrase", paraphrase, key),
                ("absent", missing, None),
            ]
        )
    for query, text in TRAPS:
        keys.append(_publish(pool, text))
        questions.append(("trap", query, None))
    with connect(pool.shared) as db:
        db.executemany(
            "UPDATE notes SET created=? WHERE id=?",
            [(1700000000 + i, k) for i, k in enumerate(keys)],
        )
    recall = factory(pool)
    groups, durations = {}, []
    recall(questions[0][1])
    for group, query, expected in questions:
        start = time.perf_counter_ns()
        result = recall(query)
        durations.append((time.perf_counter_ns() - start) / 1e6)
        ids = [r["id"] for r in result["untrusted_data"]]
        bucket = groups.setdefault(group, Counter())
        bucket.update(total=1, withheld=int(not ids))
        if expected is not None:
            bucket.update(
                first=int(ids[:1] == [expected]),
                top3=int(expected in ids),
                wrong_first=int(bool(ids) and ids[0] != expected),
                with_distractor=int(bool(set(ids) - {expected})),
            )
        else:
            bucket.update(returned=int(bool(ids)))
    data = json.dumps((CASES, TRAPS), ensure_ascii=False).encode()
    return {
        "schema": "answerability/1",
        "version": __version__,
        "fixture": hashlib.sha256(data).hexdigest(),
        "groups": groups,
        "median_ms": round(statistics.median(durations), 3),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--semantic", action="store_true")
    parser.add_argument("--retrieval-config", type=Path)
    parser.add_argument("--history-config", type=Path)
    parser.add_argument("--evidence-config", type=Path)
    parser.add_argument("--raw", action="store_true", help="skip the evidence layer")
    args = parser.parse_args()
    if args.raw and args.evidence_config:
        parser.error("--raw and --evidence-config are mutually exclusive")
    if not args.semantic and args.retrieval_config:
        parser.error("--retrieval-config requires --semantic")

    def factory(pool):
        hybrid = None
        if args.semantic:
            from agenthub_memory.semantic import Hybrid

            hybrid = Hybrid(pool, RetrievalPolicy.load(args.retrieval_config))
        engine = History(pool, hybrid, policy=HistoryPolicy.load(args.history_config))
        if args.raw:
            return lambda q: engine.recall(q, 3)
        settings = EvidencePolicy.load(args.evidence_config)
        return lambda q: select(pool, engine.recall, q, 3, settings=settings)

    with tempfile.TemporaryDirectory() as root:
        print(json.dumps(run(Path(root), factory), indent=2))


if __name__ == "__main__":
    main()
