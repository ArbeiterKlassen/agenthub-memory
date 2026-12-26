"""Private, per-Hybrid storage of immutable vectors. No database or file writes."""

from array import array
from dataclasses import dataclass
from math import fsum, isclose, isfinite, sqrt


def unit_vector(raw, dimensions=None):
    """Detach from mutable encoder buffers and reject corrupt results before admission."""
    vector = array("d", raw)
    if not vector or (dimensions is not None and len(vector) != dimensions):
        raise ValueError("encoder returned incompatible dimensions")
    length = sqrt(fsum(v * v for v in vector))
    if not isfinite(length) or not isclose(length, 1.0, rel_tol=1e-3):
        raise ValueError("encoder must return finite unit vectors")
    return memoryview(vector.tobytes()).cast("d")


@dataclass(frozen=True)
class Batch:
    documents: dict
    query: memoryview
    hits: int


class VectorCache:
    """Call under the owning engine's lock. Only commit after checking visibility."""

    def __init__(self):
        self._data = {}
        self.nbytes = 0

    def __len__(self):
        return len(self._data)

    def ids(self):
        return frozenset(key[1] for key in self._data)

    def clear(self):
        self._data.clear()
        self.nbytes = 0

    def encode(self, encoder, rows, query):
        vectors = {k: self._data[k] for k in rows if k in self._data}
        hits = len(vectors)
        if hits < len(rows):
            missing = [k for k in rows if k not in vectors]
            encoded = encoder.encode([rows[k]["text"] for k in missing])
            for key, raw in zip(missing, encoded, strict=True):
                vectors[key] = unit_vector(raw)
        # Query vectors never enter the cache. Some multilingual encoders
        # require a distinct instruction prefix for queries and passages.
        query_method = getattr(encoder, "encode_query", None)
        if query_method is None:
            (raw,) = encoder.encode([query])
        else:
            raw = query_method(query)
        vector = unit_vector(raw)
        if any(len(v) != len(vector) for v in vectors.values()):
            raise ValueError("encoder returned incompatible dimensions")
        return Batch(vectors, vector, hits)

    def commit(self, rows, vectors, live, policy):
        # Preserve FTS-first ordering, then newest visible records. Inserting a
        # complete scan into an LRU would repeatedly evict the same hot prefix.
        admitted = {}
        size = 0
        for key in rows:
            if len(admitted) >= policy.cache_entries:
                break
            if key not in live:
                continue
            vector = vectors[key]
            if size + vector.nbytes > policy.cache_bytes:
                break
            admitted[key] = vector
            size += vector.nbytes
        self._data = admitted
        self.nbytes = size
