"""Conservative evidence selection over locally visible notes, never answer generation."""

from __future__ import annotations

import re
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path

from . import evolution, policy
from .pool import clean, connect
from .review import conflict_key, conflict_value
from .sufficiency import rejection
from .visibility import refresh


@dataclass(frozen=True)
class EvidencePolicy:
    required: tuple[str, ...] = ()
    typed: bool = True
    focus: bool = True
    assertions: bool = True
    identifiers: bool = True
    minimum_confidence: float = 0.0
    explain: bool = False
    scorer: object | None = None

    def __post_init__(self):
        if not all(
            type(v) is bool
            for v in (
                self.typed,
                self.focus,
                self.assertions,
                self.identifiers,
                self.explain,
            )
        ):
            raise ValueError("evidence switches must be boolean")
        if (
            type(self.minimum_confidence) not in (int, float)
            or not 0 <= self.minimum_confidence <= 1
        ):
            raise ValueError("minimum_confidence must be in 0..1")
        if not isinstance(self.required, tuple) or len(self.required) > 16:
            raise ValueError("expected at most 16 required phrases")
        for phrase in self.required:
            clean(phrase, 80)

    @classmethod
    def load(cls, path: Path | None):
        if path is None:
            return cls()
        with path.open("rb") as stream:
            doc = tomllib.load(stream)
        data = doc.get("evidence")
        if not isinstance(data, dict) or set(doc) - {"evidence", "pair"}:
            raise ValueError("expected [evidence] and optional [pair]")
        # All malformed configuration values use ValueError at the CLI boundary.
        if not isinstance(data.get("required", []), list):
            raise ValueError("required must be an array")  # noqa: TRY004
        if "scorer" in data:
            raise ValueError("use [pair] for local scores")
        data["required"] = tuple(data.get("required", []))
        try:
            policy = cls(**data)
        except TypeError as exc:
            raise ValueError("unknown evidence option") from exc
        if "pair" not in doc:
            return policy
        from dataclasses import replace

        from .pairwise import PairScorer

        if not isinstance(doc["pair"], dict):
            raise ValueError("expected one [pair] table")  # noqa: TRY004
        try:
            scorer = PairScorer(path.absolute().parent, **doc["pair"])
        except TypeError as exc:
            raise ValueError("incomplete or unknown pair option") from exc
        return replace(policy, scorer=scorer)


def supported(query, text, settings):
    return rejection(query, text, settings) is None


def _prefix_filter(keys):
    """Prune only rows whose raw key prefix cannot normalize to any target.

    Compare plain Han / ASCII runs. One stable lookahead excludes a combining
    mark at the boundary. All other text, including fullwidth or decomposed
    spellings, falls through to the exact Python key comparison.
    """
    prefixes = [re.match(r"[a-z0-9一-鿿]*", key)[0] for key in keys]
    width = min(map(len, prefixes))
    if not width:
        return "1", ()
    heads = sorted({p[:width] for p in prefixes})
    placeholders = ",".join("?" for _ in heads)
    pattern = "[A-Za-z0-9一-鿿]" * width + "[A-Za-z0-9一-鿿 :=：＝]*"
    clause = f"(n.text NOT GLOB ? OR lower(substr(n.text,1,?)) IN ({placeholders}))"
    return clause, (pattern, width, *heads)


def _conflict(pool, result):
    """Check all visible same-key notes, including unindexed and older rows."""
    keys = {
        key for row in result["untrusted_data"] if (key := conflict_key(row["text"]))
    }
    if not keys:
        return False
    condition, filters = _prefix_filter(keys)
    seen = {}
    for scope in ("shared", "private") if result["private_bound"] else ("shared",):
        path = pool.path(scope)
        if not path.exists():
            continue
        with connect(path) as db:
            db.execute("BEGIN")
            where, params = pool._client_filter(db, scope)
            # A sequential pass avoids a lookup by random fingerprint per row.
            for row in db.execute(
                f"""SELECT n.text FROM notes n NOT INDEXED
                    WHERE ({where}) AND (expires IS NULL OR expires>?) AND {condition}""",
                (*params, int(time.time()), *filters),
            ):
                key = conflict_key(row["text"])
                if key in keys:
                    item = conflict_value(row["text"])
                    if seen.setdefault(key, item) != item:
                        return True
    return False


def inspect_candidates(pool, result):
    """Revalidate scope and text independently of the search index."""
    conflict = _conflict(pool, result)
    rows = result["untrusted_data"]
    current = refresh(pool, rows, shared_only=not result["private_bound"])
    if len(current) != len(rows):
        return "changed"
    return "conflict" if conflict else "candidate"


def _binding(pool):
    return pool.client, pool.shared, pool.private, pool.project_scope


def _result(settings, private, status, rows=(), reasons=()):
    result = {
        "private_bound": private,
        "untrusted_data": list(rows),
        "evidence_status": status,
    }
    if settings.explain:
        result["evidence_reasons"] = sorted(set(reasons)) or [status]
    return result


def _rank(scorer, query, candidates, reasons):
    if not candidates or scorer is None:
        return candidates
    scores = scorer.score(query, [row["text"] for row in candidates])
    order = scorer.policy.order(scores, len(candidates))
    if len(order) < len(candidates):
        reasons.add("weak_pair")
    return [candidates[i] for i in order]


def select(
    pool, recall, query, limit=5, *, shared_only=False, settings=None, matcher=None
):
    """Filter candidates, optionally rescore them, then re-check authority and content."""
    pool.require_local()
    if type(limit) is not int or not 1 <= limit <= 10 or type(shared_only) is not bool:
        raise ValueError("expected limit 1..10 and boolean shared_only")
    query = clean(query, 160)
    settings = settings or EvidencePolicy()
    binding = _binding(pool)
    private = bool(pool.private and not shared_only)
    budget = max(limit, settings.scorer.policy.candidates) if settings.scorer else limit
    result = recall(query, budget, shared_only=shared_only)
    rows = result["untrusted_data"]
    if result["private_bound"] is not private or _binding(pool) != binding:
        raise ValueError("evidence binding changed")
    if not rows:
        return _result(settings, private, "empty")
    if len(rows) > budget or len({(r["state"], r["id"]) for r in rows}) != len(rows):
        raise ValueError("invalid candidate set")

    # Never pass a caller-supplied row to a local model. Reload the exact visible
    # ID, scope and text and keep the confidence field out of public results.
    original = refresh(pool, rows, shared_only=shared_only, include_confidence=True)
    if len(original) != len(rows):
        return _result(settings, private, "changed")
    reasons, selected = set(), []
    for row in original:
        if not settings.minimum_confidence <= row["confidence"] <= 1:
            reasons.add("low_confidence")
            continue
        issue = rejection(query, row["text"], settings)
        if matcher and not matcher(query, row["text"], settings):
            reasons.add(issue or "unsupported")
        elif issue and not (matcher and issue == "missing_focus"):
            # A local lexicon may supply aliases for focus words only.
            reasons.add(issue)
        else:
            selected.append(row)
    if settings.scorer:
        selected = selected[: settings.scorer.policy.candidates]
        # A matcher (or a concurrent owner) may revoke a note while evaluating
        # it. Check again before handing a batch to the local scoring backend.
        if _binding(pool) != binding:
            raise ValueError("evidence binding changed")
        if (
            selected
            and refresh(
                pool, selected, shared_only=shared_only, include_confidence=True
            )
            != selected
        ):
            return _result(settings, private, "changed")
    selected = _rank(settings.scorer, query, selected, reasons)[:limit]
    if _binding(pool) != binding:
        raise ValueError("evidence binding changed")
    conflict = _conflict(pool, result)
    current = refresh(pool, original, shared_only=shared_only, include_confidence=True)
    if current != original or _binding(pool) != binding:
        return _result(settings, private, "changed")
    if conflict:
        return _result(settings, private, "conflict")
    status = "candidate" if selected else "insufficient"
    for row in selected:
        row.pop("confidence")
    return _result(settings, private, status, selected, reasons)


def adjudicate(pool, keep, keep_token, retire, retire_token):
    """Explicit local owner action. Preserve losing text offline and never broaden access."""
    pool.require_local()
    from .lifecycle import _planned

    if keep == retire or not all(
        isinstance(t, str) and t for t in (keep_token, retire_token)
    ):
        raise ValueError("two different current records and versions required")
    with connect(pool.path("shared")) as db:
        db.execute("BEGIN IMMEDIATE")
        a, b = (evolution.note(db, k, "shared") for k in (keep, retire))
        evolution.verify(pool, db, a, keep_token)
        evolution.verify(pool, db, b, retire_token)
        key = conflict_key(a["text"])
        if (
            not key
            or key != conflict_key(b["text"])
            or conflict_value(a["text"]) == conflict_value(b["text"])
        ):
            raise ValueError("not a same-key conflict")
        if set(evolution._visible(pool, db, a)) != set(evolution._visible(pool, db, b)):
            raise ValueError("audiences differ; review visibility separately")
        now = int(time.time())
        if _planned(db, now).intersection((keep, retire)):
            raise ValueError("cancel the pending replacement before deciding")
        if (
            policy.exists(db, "cloud_access")
            and db.execute(
                "SELECT 1 FROM cloud_access WHERE id IN (?,?)", (keep, retire)
            ).fetchone()
        ):
            raise ValueError("review cloud grants separately before adjudicating")
        db.execute("UPDATE notes SET expires=? WHERE id=?", (now, retire))
        evolution.log(db, "retire", retire, keep)
        evolution.log(db, "retain", keep, retire)
        return {"kept": keep, "expired": retire}
