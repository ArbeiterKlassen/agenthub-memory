"""Replay synthetic multilingual questions in a new local store without aliases."""

from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import sys
import tempfile
import time
from dataclasses import asdict
from pathlib import Path

# Include the sibling fixture and the tested source package under python -I.
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agenthub_memory import __version__
from agenthub_memory.evaluate import _publish
from agenthub_memory.grounding import EvidencePolicy, select
from agenthub_memory.history import History, HistoryPolicy
from agenthub_memory.pool import Pool, connect
from agenthub_memory.ranking import RetrievalPolicy
from agenthub_memory.semantic import Hybrid


def _questions(pool, languages, rows):
    """Stabilize listing order across runs despite randomly assigned storage IDs."""
    ids = [_publish(pool, text) for _, text, *_ in rows]
    if len(set(ids)) != len(rows):
        raise ValueError("use distinct facts")
    first = int(time.time()) - len(rows)
    with connect(pool.path("shared")) as db:
        db.executemany(
            "UPDATE notes SET created=? WHERE id=?",
            [(first + i, key) for i, key in enumerate(ids)],
        )
    for key, (lang, _, *questions) in zip(ids, rows, strict=True):
        if lang not in languages or len(questions) != len(languages) + 1:
            raise ValueError("expected one question per language plus one negative")
        for target, query in zip(languages, questions[:-1], strict=True):
            yield ("same" if lang == target else "cross"), target, query, key
        yield "unanswered", lang, questions[-1], None


def _summary(group):
    return {
        "n": len(group),
        "top1": group.count(1),
        "top3": sum(bool(rank) for rank in group),
        "wrong_first": sum(rank != 1 and rank is not None for rank in group),
        "empty": group.count(None),
    }


def _peak_working_set():
    if sys.platform == "win32":
        try:
            import psutil
        except ImportError:
            return None
        return psutil.Process().memory_info().peak_wset
    if sys.platform in {"linux", "darwin"}:
        import resource

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return peak if sys.platform == "darwin" else peak * 1024
    return None


def measure(languages, rows, *, retrieval=None, history=None, evidence=None):
    """Use only the supplied synthetic rows. Return counts, never notes, IDs or vectors."""
    with tempfile.TemporaryDirectory() as folder:
        pool = Pool("codex", root=Path(folder))
        cases = list(_questions(pool, languages, rows))
        start = time.perf_counter_ns()
        hybrid = Hybrid(pool, retrieval) if retrieval else None
        engine = History(pool, hybrid, policy=history) if history else hybrid or pool
        loaded = time.perf_counter_ns()
        engine.recall("warmup", 3)
        warm = time.perf_counter_ns()
        latency = []
        groups = {"same": [], "cross": []}
        for lang in languages:
            groups[f"same_{lang}"] = []
            groups[f"cross_query_{lang}"] = []
        negatives = []
        cpu = time.process_time_ns()
        for kind, lang, query, key in cases:
            before = time.perf_counter_ns()
            if evidence:
                answer = select(pool, engine.recall, query, 3, settings=evidence)
            else:
                answer = engine.recall(query, 3)
            latency.append((time.perf_counter_ns() - before) / 1e6)
            found = [r["id"] for r in answer["untrusted_data"]]
            if key is None:
                negatives.append(bool(found))
                continue
            rank = found.index(key) + 1 if key in found else 0 if found else None
            groups[kind].append(rank)
            label = f"same_{lang}" if kind == "same" else f"cross_query_{lang}"
            groups[label].append(rank)
        cpu_ms = (time.process_time_ns() - cpu) / 1e6
        options = asdict(retrieval) if retrieval else {}
        options.pop("encoder_manifest", None)
        return {
            "version": __version__,
            "scope": "temporary_synthetic",
            "lexicon": False,
            "model_sha256": hybrid.encoder.profile.model_sha256 if hybrid else None,
            "retrieval": options,
            "history": asdict(history) if history else {},
            "evidence": bool(evidence),
            "process_peak_bytes": _peak_working_set(),
            "results": {label: _summary(group) for label, group in groups.items()},
            "unanswered": {"n": len(negatives), "returned": sum(negatives)},
            "ms": {
                "load": round((loaded - start) / 1e6, 2),
                "warmup": round((warm - loaded) / 1e6, 2),
                "query_median": round(statistics.median(latency), 2),
                "query_p95": round(
                    statistics.quantiles(latency, n=20, method="inclusive")[18], 2
                ),
                "queries_process_cpu": round(cpu_ms, 2),
            },
        }


def main():
    import semantic_holdout as fixture

    p = argparse.ArgumentParser(description=__doc__)
    model = p.add_mutually_exclusive_group()
    model.add_argument("--builtin", action="store_true", help="use built-in BGE")
    model.add_argument("--retrieval-config", type=Path)
    p.add_argument("--history", action="store_true")
    p.add_argument("--history-config", type=Path)
    p.add_argument("--grounded", action="store_true")
    p.add_argument("--evidence-config", type=Path)
    args = p.parse_args()
    if args.history_config and not args.history:
        p.error("--history-config requires --history")
    if args.evidence_config and not args.grounded:
        p.error("--evidence-config requires --grounded")
    retrieval = None
    if args.builtin or args.retrieval_config:
        retrieval = RetrievalPolicy.load(args.retrieval_config)
    report = measure(
        fixture.LANGUAGES,
        fixture.ROWS,
        retrieval=retrieval,
        history=HistoryPolicy.load(args.history_config) if args.history else None,
        evidence=EvidencePolicy.load(args.evidence_config) if args.grounded else None,
    )
    raw = Path(fixture.__file__).read_bytes().replace(b"\r\n", b"\n")
    report["fixture_sha256_lf"] = hashlib.sha256(raw).hexdigest()
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
