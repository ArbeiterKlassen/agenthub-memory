"""Offline retrieval comparison using only a supplied synthetic fixture."""

import argparse
import hashlib
import json
import tempfile
from dataclasses import asdict
from pathlib import Path
from statistics import median
from time import perf_counter

from .evaluate import CASES, NEGATIVES, _publish
from .grounding import select
from .pool import Pool
from .ranking import RetrievalPolicy
from .semantic import Hybrid


def measure(recall, questions):
    scores = {}
    for kind, pairs in questions.items():
        durations = []
        first = top3 = returned = 0
        for query, answer in pairs:
            start = perf_counter()
            ids = [r["id"] for r in recall(query, 3)["untrusted_data"]]
            durations.append((perf_counter() - start) * 1000)
            first += ids[:1] == [answer]
            top3 += answer in ids
            returned += bool(ids)
        scores[kind] = {"n": len(pairs), "median_ms": round(median(durations), 2)}
        if kind == "negative":
            scores[kind]["false_positive_queries"] = returned
        else:
            scores[kind].update(top1=first, top3=top3)
    return scores


def compare(fixture, policy, *, encoder=None):
    if fixture is None:
        entries = [{"text": t, "exact": e, "paraphrase": p} for _, t, e, p in CASES]
        negatives = [q for subset in NEGATIVES.values() for q in subset]
        source = "development"
    else:
        data = fixture.read_bytes()
        source = hashlib.sha256(data).hexdigest()
        entries = json.loads(data)
        negatives = [row["negative"] for row in entries]
    if not entries or len({row["text"] for row in entries}) != len(entries):
        raise ValueError("expected distinct synthetic facts")
    with tempfile.TemporaryDirectory() as folder:
        pool = Pool("codex", root=Path(folder))
        facts = [(_publish(pool, r["text"]), r) for r in entries]
        questions = {
            kind: [(r[kind], key) for key, r in facts]
            for kind in ("exact", "paraphrase")
        }
        questions["negative"] = [(s, None) for s in negatives]
        hybrid = Hybrid(pool, policy, encoder=encoder)
        start = perf_counter()
        hybrid.recall(entries[0]["exact"], 3)
        warmup = round((perf_counter() - start) * 1000, 2)
        settings = asdict(policy)
        # A manifest path names the operator's machine. The active encoder's
        # verified filenames and digests identify the actual artifacts.
        if settings["encoder_manifest"] is not None:
            settings["encoder_manifest"] = "configured"
        identity = "custom"
        if encoder is None:
            model = hybrid.encoder.profile
            identity = {
                model.model: model.model_sha256.lower(),
                model.tokenizer: model.tokenizer_sha256.lower(),
            }
        return {
            "fixture": source,
            "policy": settings,
            "encoder": identity,
            "hybrid_warmup_ms": warmup,
            "lexical": measure(pool.recall, questions),
            "hybrid": measure(hybrid.recall, questions),
            "grounded": measure(
                lambda q, k: select(pool, hybrid.recall, q, k), questions
            ),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--fixture", type=Path, help="omitting this runs the development set"
    )
    parser.add_argument("--retrieval-config", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            compare(args.fixture, RetrievalPolicy.load(args.retrieval_config)), indent=2
        )
    )


if __name__ == "__main__":
    main()
