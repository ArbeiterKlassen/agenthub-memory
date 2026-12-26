"""Paired retrieval and abstention benchmark in an isolated synthetic memory pool.

Run as a standalone script. No model is loaded without --semantic.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import sys
import tempfile
import time
import tomllib
from collections import Counter
from dataclasses import asdict
from pathlib import Path

if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agenthub_memory import __version__
from agenthub_memory.pool import Pool, connect
from agenthub_memory.projects import Projects
from agenthub_memory.review import change

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "evidence_suite.json"
SHA256 = "17a4bfafedb50359e211f0d4e1eb11a1fbdc7341a4cefe127db7b2349687c199"
LIMIT = 3
TRAPS = {"draft", "retired", "rumor", "scope", "subject", "version", "era"}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def encode(obj):
    return json.dumps(
        obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def design():
    """Reject accidental changes to labels, corpus, order, or scoring depth."""
    plan = json.loads(FIXTURE.read_bytes())
    require(
        hashlib.sha256(encode(plan)).hexdigest() == SHA256,
        "fixture fingerprint changed",
    )
    require(plan["limit"] == LIMIT, "unexpected retrieval depth")
    notes = plan["notes"]
    require(
        len(notes) == len(plan["insert"]) and set(notes) == set(plan["insert"]),
        "invalid insertion order",
    )
    for q in plan["queries"]:
        key, traps = q["evidence"], q["traps"]
        require(
            set(traps) <= notes.keys() and set(traps.values()) <= TRAPS,
            "invalid distractor",
        )
        if key is not None:
            require(
                key not in traps and q["snippet"] in notes[key]["text"],
                "invalid answer key",
            )
    return plan


def assess(q, keys):
    """Separate supporting evidence, annotated distractors and unrelated records."""
    gold = q["evidence"]
    roles = ["support" if key == gold else q["traps"].get(key, "other") for key in keys]
    support = keys.index(gold) + 1 if gold and gold in keys else 0
    return {
        "id": q["id"],
        "lang": q["lang"],
        "kind": q["kind"],
        "split": q["split"],
        "scene": q["scene"],
        "positive": bool(gold),
        "rank": support,
        "keys": keys,
        "roles": roles,
    }


def stats(rows):
    """Count queries, not individual hits. A correct answer can have a harmful neighbor."""
    pos = [r for r in rows if r["positive"]]
    neg = [r for r in rows if not r["positive"]]

    def common(group):
        return {
            "n": len(group),
            "empty": sum(not r["keys"] for r in group),
            "returned": sum(bool(r["keys"]) for r in group),
            "multiple": sum(len(r["keys"]) > 1 for r in group),
            "trap_first": sum(bool(TRAPS.intersection(r["roles"][:1])) for r in group),
            "trap_any": sum(bool(TRAPS.intersection(r["roles"])) for r in group),
            "trap_secondary": sum(
                bool(TRAPS.intersection(r["roles"][1:])) for r in group
            ),
            "trap_roles": dict(
                Counter(role for r in group for role in set(r["roles"]) & TRAPS)
            ),
        }

    p, n = common(pos), common(neg)
    right = [r for r in pos if r["rank"] == 1]
    p.update(
        top1=len(right),
        top3=sum(bool(r["rank"]) for r in pos),
        unsupported_first=sum(bool(r["keys"]) and r["rank"] != 1 for r in pos),
        other_first=sum(r["roles"][:1] == ["other"] for r in pos),
        correct_later=sum(r["rank"] > 1 for r in pos),
        correct_with_secondary=sum(len(r["keys"]) > 1 for r in right),
        correct_plus_trap=sum(bool(TRAPS.intersection(r["roles"][1:])) for r in right),
        only_support=sum(len(r["keys"]) == 1 for r in right),
        mrr3=round(sum(1 / r["rank"] for r in pos if r["rank"]) / len(pos), 5)
        if pos
        else None,
    )
    p["correct_no_trap"] = p["top1"] - p["correct_plus_trap"]
    require(
        p["n"] == p["empty"] + p["unsupported_first"] + p["top1"],
        "invalid positive accounting",
    )
    require(
        p["unsupported_first"] == p["trap_first"] + p["other_first"],
        "invalid rank accounting",
    )
    require(n["n"] == n["empty"] + n["returned"], "invalid negative accounting")
    return {
        "positive": p,
        "negative": n,
        "median_ms": round(statistics.median(r["ms"] for r in rows), 3),
        "evidence_status": dict(Counter(r["status"] for r in rows)),
    }


def summarize(rows):
    result = {}
    for split in ("primary", "cross"):
        data = [r for r in rows if r["split"] == split]
        result[split] = {
            "all": stats(data),
            "lang": {
                k: stats([r for r in data if r["lang"] == k]) for k in ("zh", "en")
            },
            "kind": {
                k: stats([r for r in data if r["kind"] == k])
                for k in sorted({r["kind"] for r in data})
            },
        }
    return result


def publish(pool, text, clients=None):
    return pool.approve(pool.save(text, "pending")["id"], clients)["id"]


def install(pool, plan):
    now = int(time.time())
    allowed, dates = {}, []
    for name in plan["insert"]:
        note = plan["notes"][name]
        uid = publish(pool, note["text"])
        require(uid not in allowed, "fixture deduplicated unexpectedly")
        allowed[uid] = (name, note["text"])
        dates.append((now - note["age_seconds"], uid))
    with connect(pool.shared) as db:
        db.executemany("UPDATE notes SET created=? WHERE id=?", dates)
        require(
            db.execute("SELECT COUNT(*) FROM notes").fetchone()[0] == len(dates),
            "unexpected fixture size",
        )
    return allowed


def checked(response, allowed, hidden=None):
    rows = response["untrusted_data"]
    require(isinstance(rows, list) and len(rows) <= LIMIT, "invalid response size")
    keys = []
    for row in rows:
        key = row["id"]
        require(key in allowed, "unrecognized or hidden id")
        label, text = allowed[key]
        require(
            row["text"] == text and label not in keys, "changed or duplicate record"
        )
        keys.append(label)
    if hidden:
        raw = encode(response)
        for key, text in hidden.items():
            require(
                key.encode() not in raw and text.encode() not in raw,
                "hidden id or body escaped filtering",
            )
    return keys


def semantic_identity(profile):
    """Fingerprint the actual loaded model settings and libraries, without exposing local names."""
    spec = asdict(profile)
    for field in ("tokenizer", "model"):
        spec.pop(field)
    versions = {
        name: sys.modules[name].__version__
        for name in ("numpy", "onnxruntime", "tokenizers")
    }
    versions["python"] = sys.version_info[:3]
    return {
        "encoder_profile": hashlib.sha256(encode(spec)).hexdigest(),
        "runtime": hashlib.sha256(encode(versions)).hexdigest(),
    }


def reader(pool, args, settings, *, identity=None):
    from agenthub_memory.grounding import select
    from agenthub_memory.history import History, HistoryPolicy

    engine = None
    if args.semantic:
        from agenthub_memory.ranking import RetrievalPolicy
        from agenthub_memory.semantic import Hybrid

        engine = Hybrid(pool, RetrievalPolicy.load(args.retrieval_config))
        if identity is not None:
            identity.update(semantic_identity(engine.encoder.profile))
    if not args.no_history:
        engine = History(pool, engine, policy=HistoryPolicy.load(args.history_config))
    if args.lexicon:
        from agenthub_memory.multilingual import Lexicon, Multilingual

        engine = Multilingual(pool, Lexicon.load(args.lexicon), engine=engine)
    method = (engine or pool).recall
    if settings is None:
        return method

    def call(query, limit, *, shared_only=False):
        return select(
            pool,
            method,
            query,
            limit,
            shared_only=shared_only,
            settings=settings,
            matcher=getattr(engine, "supported", None),
        )

    return call


def visibility(pool, call, allowed, args, settings):
    # Setup only after scoring, so probes cannot change the measured ranking.
    controls = {
        "own": "画册专用的琉璃纽扣",
        "room": "不同房间的细线纸鸢",
        "client": "异端保存的琥珀勺子",
        "pending": "等待批准的茶色算盘",
        "access": "珊瑚刻度尺的校准标记",
        "expiry": "旋转展台的紫色围带",
        "other_acl": "棉花糖实验室的标注箱",
        "removed": "清溪花圃的白色挂牌",
        "project": "航模组装的青瓷量杯",
        "sibling": "月白样本的圆形托盘",
    }
    registry = Projects(pool.root)
    for name in ("project", "sibling"):
        (pool.root / name).mkdir()
        registry.configure(pool.root / name, name, ["codex"])
    project, sibling = (
        registry.pool("codex", pool.root / n) for n in ("project", "sibling")
    )
    ids = {
        "own": pool.save(controls["own"])["id"],
        "room": Pool("codex", "other-room", pool.root).save(controls["room"])["id"],
        "client": Pool("dsh", "test-room", pool.root).save(controls["client"])["id"],
        "pending": pool.save(controls["pending"], "pending")["id"],
        "access": publish(pool, controls["access"], ["codex"]),
        "expiry": publish(pool, controls["expiry"]),
        "other_acl": publish(pool, controls["other_acl"], ["dsh"]),
        "removed": publish(pool, controls["removed"]),
        "project": publish(project, controls["project"]),
        "sibling": publish(sibling, controls["sibling"]),
    }
    tests, positive = [], {}
    visible = {"own", "access", "expiry", "removed"}

    def query(label, shared_only=False, local=False):
        permitted = (
            {"project"} if local else visible - ({"own"} if shared_only else set())
        )
        allowed_here = {} if local else dict(allowed)
        allowed_here.update({ids[k]: (k, controls[k]) for k in permitted})
        denied = {ids[k]: v for k, v in controls.items() if k not in permitted}
        response = (project_call if local else call)(
            controls[label], LIMIT, shared_only=shared_only
        )
        keys = checked(response, allowed_here, denied)
        if label in permitted:
            positive[label] = label in keys
        else:
            tests.append(("project_" if local else "global_") + label)

    for key in sorted(visible):
        query(key)
    query("own", shared_only=True)
    for key in ("room", "client", "pending", "other_acl", "project"):
        query(key)
    change(pool, "access", ids["access"], "shared", clients=["dsh"])
    with connect(pool.shared) as db:
        db.execute("UPDATE notes SET expires=1 WHERE id=?", (ids["expiry"],))
    change(pool, "remove", ids["removed"], "shared")
    visible = {"own"}
    for key in ("access", "expiry", "removed"):
        query(key)
    project_call = reader(project, args, settings)
    query("project", local=True)
    query("sibling", local=True)
    query("own", local=True)
    registry.configure(pool.root / "project", "project", [])
    try:
        project_call(controls["project"], LIMIT)
    except (ValueError, PermissionError):
        tests.append("project_revoke")
    else:
        raise AssertionError("revoked project reader accepted a query")
    require(len(tests) == 12 and len(positive) == 5, "unexpected controls")
    return {
        "found_before": positive,
        "exclusions": tests,
        "all_controls": all(positive.values()),
    }


def config_hashes(args):
    return {
        k: hashlib.sha256(v.read_bytes()).hexdigest()
        for k, v in vars(args).items()
        if k in ("history_config", "retrieval_config", "evidence_config", "lexicon")
        and v is not None
    }


def evaluate(args):
    from agenthub_memory.grounding import EvidencePolicy

    plan = design()
    configs = config_hashes(args)
    identity = {}
    settings = None if args.raw else EvidencePolicy.load(args.evidence_config)
    rows = []
    with tempfile.TemporaryDirectory(
        prefix="evidence-suite-", dir=args.temp_dir
    ) as folder:
        pool = Pool("codex", "test-room", Path(folder))
        allowed = install(pool, plan)
        call = reader(pool, args, settings, identity=identity)
        for q in plan["queries"]:
            start = time.perf_counter_ns()
            response = call(q["query"], LIMIT)
            elapsed = round((time.perf_counter_ns() - start) / 1e6, 3)
            row = assess(q, checked(response, allowed))
            row.update(
                status=response.get("evidence_status", "not_reported"), ms=elapsed
            )
            rows.append(row)
        checks = visibility(pool, call, allowed, args, settings)
    require(configs == config_hashes(args), "configuration changed during evaluation")
    return {
        "version": __version__,
        "fixture_sha256": SHA256,
        "config_sha256": configs | identity,
        "history": not args.no_history,
        "semantic": args.semantic,
        "grounded": not args.raw,
        "limit": LIMIT,
        "summary": summarize(rows),
        "visibility": checks,
    }


def concise(report):
    print(
        "AgentHub Memory",
        report["version"],
        "synthetic evidence suite",
        report["fixture_sha256"],
    )
    print(
        "history",
        report["history"],
        "semantic",
        report["semantic"],
        "grounded",
        report["grounded"],
    )
    primary = report["summary"]["primary"]
    groups = {
        "primary": primary["all"],
        **primary["lang"],
        "cross": report["summary"]["cross"]["all"],
    }
    for name, result in groups.items():
        p, n = result["positive"], result["negative"]
        print(
            f"{name}  median={result['median_ms']}ms  positives={p['n']}  top1={p['top1']}  "
            f"top3={p['top3']}  unsupported_first={p['unsupported_first']}  empty={p['empty']}  "
            f"correct_plus_trap={p['correct_plus_trap']}  correct_no_trap={p['correct_no_trap']}"
        )
        print(
            f"  negatives={n['n']}  returned={n['returned']}  empty={n['empty']}  "
            f"trap_first={n['trap_first']}  trap_secondary={n['trap_secondary']}  trap_any={n['trap_any']}"
        )
    checks = report["visibility"]
    controls = checks["found_before"]
    print(
        f"controls={sum(controls.values())}/{len(controls)}  exclusions={len(checks['exclusions'])}"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--semantic", action="store_true", help="enable verified local models"
    )
    parser.add_argument(
        "--no-history", action="store_true", help="skip historical reranking"
    )
    parser.add_argument("--raw", action="store_true", help="skip evidence selection")
    parser.add_argument("--evidence-config", type=Path)
    parser.add_argument("--lexicon", type=Path)
    parser.add_argument("--history-config", type=Path)
    parser.add_argument("--retrieval-config", type=Path)
    parser.add_argument(
        "--temp-dir",
        type=Path,
        help="existing writable parent of a disposable test directory",
    )
    parser.add_argument(
        "--json", action="store_true", help="print all aggregate metrics as JSON"
    )
    parser.add_argument(
        "--check", action="store_true", help="validate the fixture only"
    )
    args = parser.parse_args()
    if args.check:
        plan = design()
        print(SHA256, len(plan["notes"]), "notes", len(plan["queries"]), "questions")
        return 0
    if args.raw and args.evidence_config:
        parser.error("--raw disables evidence selection")
    if args.no_history and args.history_config:
        parser.error("--no-history disables historical reranking")
    if not args.semantic and args.retrieval_config:
        parser.error("--retrieval-config requires --semantic")
    if not args.semantic and args.evidence_config:
        with args.evidence_config.open("rb") as stream:
            if "pair" in tomllib.load(stream):
                parser.error("a pair model requires --semantic")
    report = evaluate(args)
    if args.json:
        print(json.dumps(report, sort_keys=True, allow_nan=False))
    else:
        concise(report)
    if not report["visibility"]["all_controls"]:
        print("Do not compare this result: positive controls failed.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
