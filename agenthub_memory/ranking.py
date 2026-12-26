"""Local ranking policy. Limits on permissions and response sizes stay in Pool."""

import math
import tomllib
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Protocol

from .pool import terms


class TextEncoder(Protocol):
    def encode(self, texts: list[str]) -> Sequence[Sequence[float]]:
        """Return one unit-length vector per input, in order."""


@dataclass(frozen=True)
class RetrievalPolicy:
    candidates_per_scope: int = 256
    minimum_score: float = 0.56
    lexical_weight: float = 0.10
    score_window: float = 0.14
    cache_entries: int = 512
    cache_bytes: int = 16 * 1024 * 1024
    encoder_manifest: str | None = None

    def __post_init__(self):
        if (
            type(self.candidates_per_scope) is not int
            or not 1 <= self.candidates_per_scope <= 4096
        ):
            raise ValueError("candidates_per_scope must be an integer in 1..4096")
        for name in ("minimum_score", "lexical_weight", "score_window"):
            value = getattr(self, name)
            if type(value) not in (int, float) or not 0 <= value <= 1:
                raise ValueError(f"{name} must be a number in 0..1")
        for name in ("cache_entries", "cache_bytes"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a nonnegative integer")
        name = self.encoder_manifest
        if name is not None and (
            not isinstance(name, str) or not name.strip() or "\0" in name
        ):
            raise ValueError("encoder_manifest must be a local TOML filename")

    @classmethod
    def load(cls, path: Path | None):
        if path is None:
            return cls()
        with path.open("rb") as stream:
            data = tomllib.load(stream)
        if set(data) != {"retrieval"} or not isinstance(data["retrieval"], dict):
            raise ValueError("expected one [retrieval] section")
        options = data["retrieval"]
        if options.keys() - {f.name for f in fields(cls)}:
            raise ValueError("unknown retrieval option")
        policy = cls(**options)
        if policy.encoder_manifest is not None:
            policy = replace(
                policy,
                encoder_manifest=str(path.absolute().parent / policy.encoder_manifest),
            )
        return policy


def normalize(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def keywords(text):
    words = set(terms(text))
    if any(len(w) > 1 and "\u3400" <= w[0] <= "\u9fff" for w in words):
        words = {w for w in words if len(w) > 1 or not "\u3400" <= w[0] <= "\u9fff"}
    return words


def rank(query, rows, vectors, query_vector, policy):
    """Exact phrases lead. Other results need absolute and relative support."""
    phrase = normalize(query)
    words = keywords(query)
    matches = []
    for key, row in rows.items():
        similarity = math.fsum(
            float(a) * float(b) for a, b in zip(vectors[key], query_vector, strict=True)
        )
        if not math.isfinite(similarity):
            raise ValueError("encoder returned non-finite score")
        exact = phrase in normalize(row["text"])
        coverage = len(words.intersection(terms(row["text"]))) / max(1, len(words))
        score = similarity + policy.lexical_weight * coverage
        if exact or score >= policy.minimum_score:
            matches.append((exact, score, row["created"], key))
    best = max((item[1] for item in matches), default=0)
    return [
        key
        for exact, score, _, key in sorted(matches, reverse=True)
        if exact or score >= best - policy.score_window
    ]
