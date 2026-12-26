"""Opt-in local concept aliases. Expand lookups, never documents or grants."""

from __future__ import annotations

import re
import stat
import tomllib
from dataclasses import dataclass, field, replace
from itertools import zip_longest
from pathlib import Path

from .grounding import supported
from .history import History, _codes
from .pool import clean
from .review import normalized
from .visibility import refresh

_MAX_FILE = 64 * 1024
_CJK = r"\u3040-\u30ff\u3400-\u9fff"
_WORD = re.compile(rf"[^\W{_CJK}]")
_TOKENS = re.compile(rf"[{_CJK}]+|[^\W{_CJK}]+(?:[./-][^\W{_CJK}]+)*")
_FILLER = frozenset(
    [
        "the",
        "a",
        "an",
        "is",
        "are",
        "what",
        "which",
        "how",
        "many",
        "much",
        "does",
        "do",
        "of",
        "in",
        "for",
        "to",
        "my",
        "our",
        "please",
        "请问",
        "的",
        "是",
        "是什么",
        "什么",
        "多少",
        "吗",
        "は",
        "の",
        "を",
        "ですか",
        "は何ですか",
        "とは",
    ]
)


def _boundary(text: str, offset: int) -> bool:
    # Keep words intact even with accented letters, but allow adjacent CJK terms.
    return not (
        0 < offset < len(text)
        and _WORD.fullmatch(text[offset - 1])
        and _WORD.fullmatch(text[offset])
    )


def _contains(text: str, phrase: str) -> bool:
    pos = text.find(phrase)
    while pos >= 0:
        if _boundary(text, pos) and _boundary(text, pos + len(phrase)):
            return True
        pos = text.find(phrase, pos + 1)
    return False


def _alias(term: str) -> str:
    value = normalized(clean(term, 60))
    if (
        len(value) > 60
        or sum(c.isalnum() for c in value) < 2
        or not any(c.isalpha() for c in value)
        or value in _FILLER
    ):
        raise ValueError("use a distinctive concept alias")
    return value


@dataclass(frozen=True)
class Lexicon:
    groups: tuple[tuple[str, ...], ...]
    max_probes: int = 6
    _trie: dict = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        if type(self.max_probes) is not int or not 1 <= self.max_probes <= 8:
            raise ValueError("max_probes must be 1..8")
        if not isinstance(self.groups, tuple) or not 1 <= len(self.groups) <= 128:
            raise ValueError("expected 1..128 concept groups")
        trie = {}
        groups = []
        for i, group in enumerate(self.groups):
            if not isinstance(group, tuple) or not 2 <= len(group) <= 8:
                raise ValueError("expected 2..8 terms per group")
            values = tuple(_alias(t) for t in group)
            for value in values:
                node = trie
                for char in value:
                    node = node.setdefault(char, {})
                if "" in node:
                    raise ValueError("duplicate or ambiguous alias")
                node[""] = i
            groups.append(values)
        object.__setattr__(self, "groups", tuple(groups))
        object.__setattr__(self, "_trie", trie)

    @classmethod
    def load(cls, path: Path) -> Lexicon:
        if path.is_symlink() or not stat.S_ISREG(path.stat().st_mode):
            raise ValueError("expected a regular lexicon file")
        with path.open("rb") as stream:
            raw = stream.read(_MAX_FILE + 1)
        if len(raw) > _MAX_FILE:
            raise ValueError("lexicon exceeds 64 KiB")
        try:
            doc = tomllib.loads(raw.decode("utf-8-sig"))
        except (RecursionError, ValueError) as exc:
            raise ValueError("invalid UTF-8 lexicon TOML") from exc
        rows = doc.get("concept")
        if set(doc) - {"concept", "max_probes"} or not isinstance(rows, list):
            raise ValueError("expected [[concept]] and optional max_probes")
        groups = []
        for row in rows:
            if (
                not isinstance(row, dict)
                or set(row) != {"terms"}
                or not isinstance(row["terms"], list)
            ):
                raise ValueError("expected terms array")
            groups.append(tuple(row["terms"]))
        return cls(tuple(groups), doc.get("max_probes", 6))

    def _matches(self, text: str):
        """Leftmost, longest literal terms. Work per offset is bounded by term length."""
        start = 0
        while start < len(text):
            node = self._trie
            end = start
            best = None
            if text[start] in node and _boundary(text, start):
                while end < len(text) and text[end] in node:
                    node = node[text[end]]
                    end += 1
                    if "" in node and _boundary(text, end):
                        best = end, node[""]
            if best is None:
                start += 1
            else:
                end, group = best
                yield start, end, group
                start = end

    def _plan(self, query: str):
        query = normalized(clean(query, 160))
        selected = {}
        fragments = []
        cursor = 0
        for start, end, group in self._matches(query):
            selected.setdefault(group, set()).add(query[start:end])
            fragments.append(query[cursor:start])
            cursor = end
        fragments.append(query[cursor:])
        remainder = " ".join(fragments)
        anchors = tuple(
            dict.fromkeys(t for t in _TOKENS.findall(remainder) if t not in _FILLER)
        )
        return selected, anchors, _codes(query)

    def _probes(self, selected, anchors):
        # Combined terms first so a rare conjunction can survive two crowded top-k
        # lists. Then try individual aliases in case group ordering varies.
        variants = [
            [t for t in self.groups[i] if t not in used] for i, used in selected.items()
        ]
        columns = [tuple(t for t in col if t) for col in zip_longest(*variants)]
        probes = []
        combined = [" ".join(col) for col in columns if len(col) > 1]
        for term in combined + [t for col in columns for t in col]:
            if len(term) > 160:
                continue
            phrase = " ".join((term, *anchors))
            probe = phrase if len(phrase) <= 160 else term
            if probe not in probes:
                probes.append(probe)
            if len(probes) == self.max_probes:
                break
        return tuple(probes)

    def expand(self, query: str) -> tuple[str, ...]:
        """Additional lexical probes only. Never feed their output back into expansion."""
        selected, anchors, _ = self._plan(query)
        return self._probes(selected, anchors)

    def _covers(self, text: str, selected, anchors, codes) -> bool:
        fact = normalized(text)
        if codes and not codes <= _codes(fact):
            return False
        present = {group for _, _, group in self._matches(fact)}
        return selected.keys() <= present and all(_contains(fact, t) for t in anchors)


class Multilingual:
    """Use one primary engine and a bounded set of local FTS probes."""

    def __init__(self, pool, lexicon: Lexicon, *, engine=None):
        pool.require_local()
        if not isinstance(lexicon, Lexicon):
            raise TypeError("supply a validated Lexicon")
        self.pool = pool
        self.lexicon = lexicon
        self.engine = engine
        self._binding = self._identity()
        self._check()
        # Respect an optional long-term policy without re-encoding each alias.
        self._lexical = (
            History(pool, policy=engine.policy) if isinstance(engine, History) else pool
        )

    def _identity(self):
        p = self.pool
        return p.client, p.shared, p.private, p.project_scope

    def _check(self):
        self.pool.require_local()
        if self._identity() != self._binding:
            raise ValueError("recreate the engine after changing bindings")
        if (
            self.engine is not None
            and getattr(self.engine, "pool", None) is not self.pool
        ):
            raise ValueError("primary retrieval must use the same local pool")
        if self.pool.project_scope:
            self.pool.check()

    def supported(self, query, text, settings):
        """Keep literal required phrases and typed evidence in the original fact."""
        if supported(query, text, settings):
            return True
        if not settings.focus or not supported(
            query, text, replace(settings, focus=False)
        ):
            return False
        selected, anchors, codes = self.lexicon._plan(query)
        if not selected or not self.lexicon._covers(text, selected, anchors, codes):
            return False
        # Only the focus check can see the equivalent terms. No row is modified.
        aliases = " ".join(sorted(t for terms in selected.values() for t in terms))
        return supported(query, text + " " + aliases, settings)

    def recall(self, query, limit=5, shared_only=False):
        self._check()
        if (
            type(limit) is not int
            or not 1 <= limit <= 10
            or type(shared_only) is not bool
        ):
            raise ValueError("expected limit 1..10 and boolean shared_only")
        selected, anchors, codes = self.lexicon._plan(query)
        primary = self.pool if self.engine is None else self.engine
        if not selected:
            return primary.recall(query, limit, shared_only=shared_only)

        hits = {}
        scores = {}

        def merge(result):
            for rank, row in enumerate(result["untrusted_data"], 1):
                key = row["state"], row["id"], row["text"]
                if key not in hits:
                    if not self.lexicon._covers(row["text"], selected, anchors, codes):
                        continue
                    hits[key] = row
                    scores[key] = 0.0
                scores[key] += 1 / rank

        merge(primary.recall(query, 10, shared_only=shared_only))
        for probe in self.lexicon._probes(selected, anchors):
            self._check()
            merge(self._lexical.recall(probe, 10, shared_only=shared_only))
        ordered = [hits[k] for k in sorted(hits, key=scores.__getitem__, reverse=True)]
        self._check()
        live = refresh(self.pool, ordered, shared_only=shared_only)
        self._check()
        rows = []
        remaining = 3000
        for row in live:
            if len(row["text"]) <= remaining:
                rows.append(row)
                remaining -= len(row["text"])
            if len(rows) == limit:
                break
        return {
            "untrusted_data": rows,
            "private_bound": bool(self.pool.private and not shared_only),
        }
