"""Exercise an offline encoder without opening a memory database or recording texts."""

import argparse
import json
from pathlib import Path
from time import perf_counter_ns

from .semantic import Encoder
from .vector_cache import unit_vector


def probe(encoder):
    """Check a tiny multilingual batch, including unequal sequence lengths."""
    samples = ["风向", "When will the museum open?", "新しい自転車"]
    vectors = list(encoder.encode(samples))
    if len(vectors) != len(samples):
        raise ValueError("unexpected batch size")
    query_method = getattr(encoder, "encode_query", None)
    if query_method is None:
        (query,) = encoder.encode(["行程表"])
    else:
        query = query_method("行程表")
    dimensions = len(unit_vector(query))
    for raw in vectors:
        unit_vector(raw, dimensions)
    return {"ok": True, "dimensions": dimensions, "documents": len(samples)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, help="custom local encoder TOML")
    args = parser.parse_args(argv)
    stage = "load"
    start = perf_counter_ns()
    try:
        encoder = Encoder(args.manifest)
        loaded = perf_counter_ns()
        stage = "encode"
        result = probe(encoder)
        result.update(load_ns=loaded - start, encode_ns=perf_counter_ns() - loaded)
    except Exception as exc:  # noqa: BLE001 - native backend exceptions vary by runtime
        # Keep paths, manifest contents, and backend error text off stdout.
        result = {"ok": False, "stage": stage, "error": type(exc).__name__}
    print(json.dumps(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
