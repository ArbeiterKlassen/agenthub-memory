"""Paired synthetic memory aging study. Explicit opt-in; no live memory roots."""

from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agenthub_memory import __version__
from agenthub_memory.pool import Pool, connect
from agenthub_memory.review import change

SEED = 20261227
DAY = 86400

# Topic, field, earlier value, newer value, rephrasing, unsupported attribute.
TOPICS = (
    ("白桦图册", "封面纸张", "亚麻纸", "珠光纸", "书皮用什么纸", "印了多少册"),
    ("晴岛观测站", "采样间隔", "四十秒", "十五秒", "多久记录一次", "管理员是谁"),
    ("桂雨茶坊", "冲泡水温", "八十度", "九十度", "泡茶要用多热的水", "每包茶叶重量是多少克"),
    ("南岸航线", "返程码头", "紫藤渡口", "银杏渡口", "回船在哪儿靠岸", "票价是多少元"),
    ("松岭果园", "授粉方式", "蜂群辅助", "人工点授", "怎么帮果树传粉", "种了几棵树"),
    ("星港展厅", "入口标识颜色", "靛蓝", "橙红", "进门的牌子是什么色", "几点开始接待"),
    ("流沙电台", "片头乐器", "竹笛", "古筝", "开场用什么演奏", "播出频率是多少赫兹"),
    ("晚风书社", "荐书栏目名称", "夜读", "字里行间", "介绍新书的板块叫什么", "编辑姓名是什么"),
    ("桥西剧场", "座位编号方向", "从左到右", "从右到左", "椅子的号码从哪边排起", "观众席有几排"),
    ("山雀步道", "集合地点", "北门石碑", "西门凉亭", "在哪儿碰头", "全程多少公里"),
    ("青萝染坊", "晾晒时长", "两小时", "三小时", "染好的布要晾多久", "原料产地在哪里"),
    ("竹影相馆", "底片保存介质", "光盘", "磁带", "原始影像存在哪种载体上", "存储容量有多大"),
    ("月涌天文台", "校准目标", "织女星", "北极星", "对准哪颗星做标定", "镜筒直径多少毫米"),
    ("榆木工坊", "表面涂料", "桐油", "蜂蜡", "外层刷什么材料", "耗材预算是多少"),
    ("溪畔菜圃", "灌溉方法", "滴灌", "喷灌", "用什么办法浇水", "总面积是多少平方米"),
    ("琥珀档案馆", "目录排序依据", "入藏时间", "文献题名", "按什么规则给索引排次序", "哪些人可以借阅"),
)
REVIEWS = (
    "已收到校对申请",
    "修订草稿正在排队",
    "录入核查已完成",
    "需补充讨论纪要",
    "已提交术语审查",
    "已登记归档位置",
)
ATTACHMENTS = ("培训提纲", "校对清单", "反馈摘要", "存档索引")
VERSIONS = ("初版", "第二版")


def design(seed):
    """Emit (stage, rows to add, probes). Dates are offsets before the final observation."""
    initial, later, notes = [], [], []
    probes = []
    for i, (topic, field, old, new, paraphrase, missing) in enumerate(TOPICS):
        for version, value, group, bucket, days in (
            (VERSIONS[0], old, "old", initial, 540),
            (VERSIONS[1], new, "new", later, 60),
        ):
            key = f"{group}-{i}"
            bucket.append((key, f"{topic}{version}的{field}为{value}。", days * DAY + i))
            probes.append((group, f"{topic}{version}的{field}是什么", key))
            if group == "old":
                probes.append(("rephrased", f"{topic}最早那一版，{paraphrase}", key))
            for review in REVIEWS:
                notes.append(f"{topic}{version}的{field}，{review}。")
            for attachment in ATTACHMENTS:
                notes.append(f"{topic}{version}的{attachment}已经录入目录。")
        probes.append(("unanswered", f"{topic}初版，{missing}", None))

    def weight(value):
        return hashlib.sha256(f"{seed}/{value}".encode()).digest()

    notes.sort(key=weight)
    probes.sort(key=weight)
    noise = [(f"review-{i}", text, (i + 1) * 7200) for i, text in enumerate(notes)]
    return (
        ("initial", initial, [p for p in probes if p[0] != "new"]),
        ("revised", later, probes),
        ("crowded", noise, probes),
    )


def publish(pool, text, clients=None):
    return pool.approve(pool.save(text, "pending")["id"], clients)["id"]


def install(pool, rows, ids, allowed, now):
    dates = []
    for label, text, age in rows:
        key = publish(pool, text)
        if key in allowed or label in ids:
            raise RuntimeError("duplicate synthetic record")
        ids[label] = key
        allowed[key] = text
        dates.append((now - age, key))
    with connect(pool.shared) as db:
        db.executemany("UPDATE notes SET created=? WHERE id=?", dates)


def inspect(response, allowed):
    rows = response["untrusted_data"]
    keys = [row["id"] for row in rows]
    if len(keys) > 3 or len(set(keys)) != len(keys):
        raise AssertionError("invalid ranking shape")
    if any(row["id"] not in allowed or allowed[row["id"]] != row["text"] for row in rows):
        raise AssertionError("a hidden, stale or unknown record was returned")
    return keys


def measure(recall, probes, ids, allowed):
    groups, durations = {}, []
    for group, query, label in probes:
        start = time.perf_counter_ns()
        response = recall(query, 3)
        durations.append((time.perf_counter_ns() - start) / 1e6)
        keys = inspect(response, allowed)
        result = groups.setdefault(group, {"n": 0})
        result["n"] += 1
        if label is None:
            result.setdefault("returned", 0)
            result["returned"] += bool(keys)
            continue
        target = ids[label]
        for k in (1, 3):
            metric = f"top{k}"
            result[metric] = result.get(metric, 0) + int(target in keys[:k])
        if group in ("old", "new"):
            other = "new" if group == "old" else "old"
            wrong = ids.get(other + "-" + label.split("-")[1])
            result.setdefault("opposite_first", 0)
            result["opposite_first"] += bool(keys and keys[0] == wrong)
    return {
        "visible_facts": len(allowed),
        "groups": groups,
        "first_ms": round(durations[0], 2),
        "median_ms": round(statistics.median(durations), 2),
    }


def boundaries(pool, recall, allowed):
    """Reuse the warm reader, including after revocation, with visible positive controls."""
    other = Pool("codex", "other-room", pool.root)
    private = "方格房间的专用钟摆"
    other_private = "潮汐房间的专用门铃"
    pending = "明珠画廊的待审票根"
    limited = "飞羽工作室的装订样张"
    expiring = "青铜工坊的临时门牌"
    own = pool.save(private)["id"]
    other.save(other_private)
    pool.save(pending, "pending")
    restricted = publish(pool, limited, ["codex"])
    expiring_id = publish(pool, expiring)
    shared = {**allowed, restricted: limited, expiring_id: expiring}
    visible = {**shared, own: private}
    controls = ((private, own), (limited, restricted), (expiring, expiring_id))
    for query, key in controls:
        if key not in inspect(recall(query, 3), visible):
            raise AssertionError("positive control missing before boundary check")

    inspect(recall(private, 3, shared_only=True), shared)
    inspect(recall(other_private, 3), visible)
    inspect(recall(pending, 3), visible)
    change(pool, "access", restricted, "shared", clients=["dsh"])
    with connect(pool.shared) as db:
        db.execute("UPDATE notes SET expires=1 WHERE id=?", (expiring_id,))
    after = {**allowed, own: private}
    inspect(recall(limited, 3), after)
    inspect(recall(expiring, 3), after)
    return {"positive_controls": 3, "exclusion_checks": 5, "ok": True}


def fingerprint(stages):
    plan = json.dumps(stages, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(plan).hexdigest()


def evaluate(factory, *, label, seed=SEED):
    """factory(pool) returns recall(query, limit, *, shared_only=False)."""
    stages = design(seed)
    report = {
        "schema": "longitudinal/1",
        "version": __version__,
        "label": label,
        "seed": seed,
        "fixture_sha256": fingerprint(stages),
        "stages": {},
    }
    with tempfile.TemporaryDirectory() as folder:
        pool = Pool("codex", "test-room", Path(folder))
        allowed, ids, now = {}, {}, int(time.time())
        recall = factory(pool)
        for stage, rows, probes in stages:
            install(pool, rows, ids, allowed, now)
            report["stages"][stage] = measure(recall, probes, ids, allowed)
        report["visibility"] = boundaries(pool, recall, allowed)
    return report


def reader(mode, grounded):
    def factory(pool):
        engine = pool
        if mode in ("hybrid", "history-hybrid"):
            from agenthub_memory.semantic import Hybrid

            engine = Hybrid(pool)
        if mode in ("history", "history-hybrid"):
            from agenthub_memory.history import History

            engine = History(pool, None if engine is pool else engine)
        if not grounded:
            return engine.recall
        from agenthub_memory.grounding import select

        def recall(query, limit, *, shared_only=False):
            return select(pool, engine.recall, query, limit, shared_only=shared_only)

        return recall

    return factory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode", choices=("lexical", "hybrid", "history", "history-hybrid"), default="lexical"
    )
    parser.add_argument("--grounded", action="store_true")
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--fingerprint", action="store_true", help="hash the design without running recall")
    args = parser.parse_args()
    if args.fingerprint:
        print(fingerprint(design(args.seed)))
        return
    label = args.mode + ("+grounded" if args.grounded else "")
    result = evaluate(reader(args.mode, args.grounded), label=label, seed=args.seed)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
