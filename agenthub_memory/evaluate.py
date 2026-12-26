"""Deterministic lexical recall and visibility controls. Temporary synthetic data only."""

import json
import tempfile
from pathlib import Path

from . import __version__, policy
from .pool import Pool, connect, terms
from .projects import Projects
from .review import change

# One relevant fact for each positive prompt. Include deliberately difficult
# paraphrases and shared terms, not only prompts the lexical engine can solve.
CASES = (
    ("caption", "论文图注须注明误差线和样本量", "误差线", "图片下方说明要标哪些统计量"),
    ("tables", "结果表格标注计量单位，列宽统一", "表格标注", "表格中单位怎么写"),
    ("citation", "论文引用核对原文与发表年份", "论文引用", "年份应该对照哪份文献"),
    ("evaluation", "实验记录要保留随机种子和样本量", "随机种子", "实验复现时需要留下什么"),
    ("navigation", "导航演示采用统一坐标系", "统一坐标系", "坐标换算有什么约定"),
    ("camera", "相机标定导出镜头焦距", "镜头焦距", "摄像头内参怎样保存"),
    ("recovery", "窗口重启后确认会话历史", "会话历史", "重启聊天窗口要检查什么"),
    ("archive", "备份文件先核对摘要再恢复", "备份文件", "历史快照怎么校验摘要"),
    ("audio", "音频采样率以赫兹表示", "音频采样率", "声音每秒有多少个点"),
    (
        "build",
        "Build reports include dependency versions.",
        "dependency versions",
        "Which versions go in reports",
    ),
    ("export", "Export tables in UTF8 with a header.", "export tables", "What encoding for tables"),
    ("review", "Review deadlines use UTC.", "review deadlines", "Which clock for review"),
)
NEGATIVES = {
    "unrelated": ("种花浇水", "面包发酵温度", "下一站地铁", "改签机票", "satellite orbit", "concert seats"),
    "overlap": (
        "测量单位的历史起源",
        "电子表格的市场份额",
        "古代历史年表",
        "how to build a shelter",
        "museum review",
        "weather reports",
    ),
}


def _publish(pool, text, clients=None):
    return pool.approve(pool.save(text, "pending")["id"], clients)["id"]


def _ranked(pool, query):
    """Keep actual top-three order. Estimate retained hits at stricter cutoffs."""
    tokens = list(dict.fromkeys(terms(query)))
    if any(len(t) > 1 and "\u3400" <= t[0] <= "\u9fff" for t in tokens):
        tokens = [t for t in tokens if len(t) > 1 or not "\u3400" <= t <= "\u9fff"]
    query_set = set(tokens[:64])
    return [
        (hit["id"], len(query_set.intersection(terms(hit["text"]))) / len(query_set))
        for hit in pool.recall(query, 3)["untrusted_data"]
    ]


def _quality(root):
    pool = Pool("codex", root=root)
    ids = [_publish(pool, row[1]) for row in CASES]
    # Remove sub-second build order effects and give every document equal age.
    with connect(pool.shared) as db:
        db.execute("UPDATE notes SET created=1700000000")

    ranked = {}
    positive = {}
    for kind, field in (("exact", 2), ("paraphrase", 3)):
        ranked[kind] = [_ranked(pool, row[field]) for row in CASES]
        ranks = {}
        for case, key, result in zip(CASES, ids, ranked[kind]):
            hits = [k for k, _ in result]
            ranks[case[0]] = hits.index(key) + 1 if key in hits else 0
        count = len(ranks)
        positive[kind] = dict(
            queries=count,
            top1=sum(rank == 1 for rank in ranks.values()),
            found=sum(bool(rank) for rank in ranks.values()),
            recall_at_3=round(sum(bool(rank) for rank in ranks.values()) / count, 4),
            mrr_at_3=round(sum(1 / rank for rank in ranks.values() if rank) / count, 4),
            ranks=ranks,
        )
    negative = {}
    for kind, examples in NEGATIVES.items():
        ranked[kind] = [_ranked(pool, q) for q in examples]
        false_hits = [i for i, rows in enumerate(ranked[kind], 1) if rows]
        negative[kind] = dict(
            queries=len(examples),
            false_hits=len(false_hits),
            fp_rate=round(len(false_hits) / len(examples), 4),
            cases=false_hits,
        )
    sensitivity = []
    for cutoff in (0, 0.25, 0.5, 0.75, 1):
        row = dict(min_term_coverage=cutoff)
        for kind in positive:
            row[kind + "_found"] = sum(
                any(k == key and ratio >= cutoff for k, ratio in result)
                for key, result in zip(ids, ranked[kind])
            )
        for kind in negative:
            row[kind + "_false_hits"] = sum(
                any(ratio >= cutoff for _, ratio in result) for result in ranked[kind]
            )
        sensitivity.append(row)
    return positive, negative, sensitivity


def _visibility(root):
    owner = Pool("codex", "instance-one", root)
    other = Pool("codex", "instance-two", root)
    cloud = Pool("chatgpt", root=root)
    checks = {}

    def check(label, pool, query, expected=None, **options):
        rows = pool.recall(query, limit=10, **options)["untrusted_data"]
        checks[label] = [(r["id"], r["text"]) for r in rows] == (
            [] if expected is None else [(expected, query)]
        )

    own = owner.save("threadmarker")["id"]
    check("bound", owner, "threadmarker", own)
    check("shared_only", owner, "threadmarker", shared_only=True)
    check("other_thread", other, "threadmarker")
    check("other_client", Pool("dsh", "instance-one", root), "threadmarker")
    owner.save("draftmarker", "pending")
    check("pending", owner, "draftmarker")
    restricted = _publish(owner, "audiencemarker", ["dsh"])
    for client in policy.LOCAL:
        check(
            "audience_" + client,
            Pool(client, root=root),
            "audiencemarker",
            restricted if client == "dsh" else None,
        )
    change(owner, "access", restricted, "shared", clients=["codex"])
    check("local_revoked", Pool("dsh", root=root), "audiencemarker")
    check("local_granted", owner, "audiencemarker", restricted)
    check("before_cloud_grant", cloud, "audiencemarker")
    owner.cloud_access(restricted, True)
    check("cloud_granted", cloud, "audiencemarker", restricted)
    check("private_hidden_from_cloud", cloud, "threadmarker")
    check("draft_hidden_from_cloud", cloud, "draftmarker")
    owner.cloud_access(restricted, False)
    check("cloud_revoked", cloud, "audiencemarker")
    expiring = _publish(owner, "expiredmarker")
    with connect(owner.shared) as db:
        db.execute("UPDATE notes SET expires=1 WHERE id=?", (expiring,))
    check("expired", owner, "expiredmarker")
    projects = Projects(root)
    a, b = root / "first", root / "second"
    for folder in (a, b):
        folder.mkdir()
        projects.configure(folder, folder.name, ["dsh"])
    scoped = projects.pool("dsh", a)
    project = _publish(scoped, "projectmarker")
    check("project_owner", scoped, "projectmarker", project)
    check("sibling_project", projects.pool("dsh", b), "projectmarker")
    check("outside_project", Pool("dsh", root=root), "projectmarker")
    check("cloud_project", cloud, "projectmarker")
    projects.configure(a, "first", [])
    try:
        scoped.recall("projectmarker")
    except ValueError:
        checks["project_revoked"] = True
    else:
        checks["project_revoked"] = False
    return dict(checks=len(checks), failed=[label for label, passed in checks.items() if not passed])


def evaluate():
    with tempfile.TemporaryDirectory(prefix="ahm-quality-") as work:
        root = Path(work)
        positives, negatives, sensitivity = _quality(root / "corpus")
        visibility = _visibility(root / "visibility")
    # Keep known lexical limitations visible. Gate only the named controls.
    controls = dict(
        exact_top1=positives["exact"]["top1"] == len(CASES),
        unrelated_empty=negatives["unrelated"]["false_hits"] == 0,
        visibility=not visibility["failed"],
    )
    return dict(
        schema="agenthub-memory/quality/1",
        version=__version__,
        scope="temporary_synthetic",
        engine="lexical",
        positives=positives,
        negatives=negatives,
        visibility=visibility,
        what_if_top3=sensitivity,
        controls=controls,
        controls_passed=all(controls.values()),
    )


if __name__ == "__main__":
    report = evaluate()
    print(json.dumps(report, indent=2))
    raise SystemExit(0 if report["controls_passed"] else 1)
