"""Opt-in, age-neutral retrieval over the local FTS index. No persistent side index."""

from __future__ import annotations

import math
import re
import time
import tomllib
from collections import Counter
from dataclasses import dataclass

from .pool import clean, connect, terms
from .ranking import keywords, normalize
from .visibility import refresh


@dataclass(frozen=True)
class HistoryPolicy:
    candidates_per_scope: int = 384
    semantic_candidates: int = 32
    minimum_coverage: float = 0.30
    relative_floor: float = 0.65
    statement_weight: float = 0.32
    version_weight: float = 0.45
    semantic_weight: float = 0.60
    require_identifiers: bool = True

    def __post_init__(self):
        for size in (self.candidates_per_scope, self.semantic_candidates):
            if type(size) is not int or not 1 <= size <= 4096:
                raise ValueError("history budgets must be integers in 1..4096")
        for weight in (
            self.minimum_coverage,
            self.relative_floor,
            self.statement_weight,
            self.version_weight,
            self.semantic_weight,
        ):
            if type(weight) not in (int, float) or not 0 <= weight <= 1:
                raise ValueError("history coverage and floor must be in 0..1")
        if type(self.require_identifiers) is not bool:
            raise ValueError("require_identifiers must be boolean")

    @classmethod
    def load(cls, path=None):
        if path is None:
            return cls()
        with path.open("rb") as stream:
            config = tomllib.load(stream)
        if set(config) != {"history"} or not isinstance(config["history"], dict):
            raise ValueError("expected one [history] table")
        try:
            return cls(**config["history"])
        except TypeError as exc:
            raise ValueError("unknown history setting") from exc


# Preserve numbers inside product codes, dates and versions as one discriminator.
_CODE = re.compile(r"[a-z0-9]+(?:[._/-][a-z0-9]+)*")
_FILLER = re.compile(
    r"请问|之前|以前|当时|原来|记得|我们|那个|哪个|多少|什么|如何|怎么|是哪|是啥|用的|规定的|"
    r"\b(?:what|which|when|where|how|does|did|was|were|the|and|for|is|are)\b"
)


_FIRST = re.compile(r"(?:最早|起初|最初|原始|第一)(?:的|那)?(?:一|个)?版|初版|首版")
_VERSION = re.compile(
    r"初版|第[一二三四五六七八九十\d]+版|修订版|终版|最终版|\b(?:first|original|second|third|final|revised) (?:release|edition|version)\b"
)
_ASSERTION = re.compile(
    r"(?:[:=]|定为|为|是|采用|选择|使用|设成|设置成|须|应当|\b(?:is|are|was|were|set to|uses?|chose|must)\b)\s*[^，。,.?!\s]"
)
_UNCERTAIN = re.compile(
    r"待定|尚未|未确定|计划中|正在|待确认|暂未|未知|\b(?:tbd|pending|unknown|undecided)\b"
)
_ASKS_STATUS = re.compile(r"进度|状态|进展|是否|待办|\b(?:status|progress|pending)\b")


def _canonical(text):
    return re.sub(
        r"\b(?:first|original) (edition|release|version)\b",
        r"first \1",
        _FIRST.sub("初版", text),
    )


def _codes(text):
    return {c for c in _CODE.findall(text) if any(ch.isdigit() for ch in c)}


def _key(row):
    return row["state"], row["id"], row["text"]


def _lookup(pool, scope, words, budget):
    path = pool.path(scope)
    if not path.exists():
        return
    # FTS shortlists across the full date range. Text never becomes raw MATCH syntax.
    expr = " OR ".join(
        '"' + w + '"' for w in sorted(words, key=lambda w: (-len(w), w))[:64]
    )
    state = "project" if scope == "shared" and pool.project_scope else scope
    with connect(path) as db:
        db.execute("BEGIN")
        where, params = pool._client_filter(db, scope)
        for row in db.execute(
            f"""SELECT n.id,n.text,n.created,n.confidence FROM words
                JOIN notes n ON n.rowid=words.rowid
                WHERE words MATCH ? AND ({where}) AND (n.expires IS NULL OR n.expires>?)
                ORDER BY rank,n.fingerprint LIMIT ?""",
            (expr, *params, int(time.time()), budget),
        ):
            yield dict(row, state=state)


def _order(rows, words, phrase, codes, policy):
    """Reward rare matches in this visible shortlist. Age only breaks ties."""
    freq = Counter()
    matches = []
    versions = set(_VERSION.findall(phrase))
    prefer_statements = not _ASKS_STATUS.search(phrase)
    for row in rows:
        fact = normalize(row["text"])
        if codes and not codes <= _codes(fact):
            continue
        fact = _canonical(fact)
        overlap = words.intersection(terms(fact))
        freq.update(overlap)
        matches.append((row, fact, overlap))
    weights = {w: 1 + math.log((1 + len(matches)) / (1 + n)) for w, n in freq.items()}
    # Unmatched question words are often grammatical, not rare topical matches.
    total = math.fsum(weights.get(w, 1) for w in words)
    scored = []
    for row, fact, overlap in matches:
        coverage = math.fsum(weights[w] for w in overlap) / total
        boost = 1.0
        if versions and versions <= set(_VERSION.findall(fact)):
            boost += policy.version_weight
        if (
            prefer_statements
            and _ASSERTION.search(fact)
            and not _UNCERTAIN.search(fact)
        ):
            boost += policy.statement_weight
        score = coverage * boost * (1 + row["confidence"]) / 2
        scored.append((phrase in fact, score, row["created"], _key(row), row))
    return sorted(scored, reverse=True, key=lambda t: t[:4])


class History:
    def __init__(self, pool, engine=None, *, policy=None):
        pool.require_local()
        if engine is not None and engine.pool is not pool:
            raise ValueError("inconsistent local pool")
        self.pool = pool
        self.engine = engine
        self.policy = policy or HistoryPolicy()
        self._binding = self._identity()

    def _identity(self):
        p = self.pool
        return p.client, p.shared, p.private, p.project_scope

    def _check(self):
        if self._identity() != self._binding:
            raise ValueError("history binding changed")
        if self.pool.project_scope:
            self.pool.check()

    def recall(self, query, limit=5, shared_only=False):
        self._check()
        if (
            type(limit) is not int
            or not 1 <= limit <= 10
            or type(shared_only) is not bool
        ):
            raise ValueError("expected limit 1..10 and boolean shared_only")
        query = clean(query, 160)
        phrase = _canonical(normalize(query))
        words = keywords(_FILLER.sub(" ", phrase)) or keywords(phrase)
        if not words:
            raise ValueError("query needs words")
        codes = _codes(phrase) if self.policy.require_identifiers else set()
        private = bool(self.pool.private and not shared_only)
        scopes = ("private", "shared") if private else ("shared",)
        rows = (
            r
            for scope in scopes
            for r in _lookup(self.pool, scope, words, self.policy.candidates_per_scope)
        )
        ranked = _order(rows, words, phrase, codes, self.policy)
        strongest = ranked[0][1] if ranked else 0
        floor = max(
            self.policy.minimum_coverage, self.policy.relative_floor * strongest
        )
        selected = [r for exact, score, _, _, r in ranked if exact or score >= floor]
        if self.engine is not None:
            # Expose older records to the encoder even when their initial lexical score is low.
            seeds = [item[-1] for item in ranked[: self.policy.semantic_candidates]]
            semantic = self.engine.recall_seeded(
                query, 10, shared_only=shared_only, seeds=seeds
            )
            hits = [
                r
                for r in semantic["untrusted_data"]
                if codes <= _codes(normalize(r["text"]))
            ]
            # Exact matches win. Fuse support from the two rankings, keeping semantic-only hits.
            bonus = {_key(r): 1 / i for i, r in enumerate(hits, 1)}
            lexical = {_key(r): 1 / i for i, r in enumerate(selected, 1)}
            combined = {_key(r): r for r in selected + hits}
            selected = sorted(
                combined.values(),
                key=lambda r: (
                    phrase in _canonical(normalize(r["text"])),
                    lexical.get(_key(r), 0)
                    + self.policy.semantic_weight * bonus.get(_key(r), 0),
                    lexical.get(_key(r), 0),
                ),
                reverse=True,
            )
        self._check()
        live = refresh(self.pool, selected[: max(limit, 10)], shared_only=shared_only)
        self._check()
        out, remaining = [], 3000
        for row in live:
            if len(out) >= limit:
                break
            if len(row["text"]) <= remaining:
                out.append(row)
                remaining -= len(row["text"])
        return {"private_bound": private, "untrusted_data": out}
