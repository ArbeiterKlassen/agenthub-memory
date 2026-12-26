"""Operator-only lifecycle review. Visiting never renews, edits or approves a note."""

import sqlite3
import time
from collections import Counter
from contextlib import closing

from . import evolution, policy
from .pool import connect, digest
from .review import _counts, conflict_key, conflict_value, normalized

DAY = 86400
DUE_DAYS = 90
STALE_DAYS = 180
PAGE = 20
_FILTERS = ("all", "conflict", "due", "expiring")


def _last_checks(db):
    if not policy.exists(db, "decisions"):
        return {}
    # Scope and expiry changes are not a content review.
    return dict(
        db.execute("""SELECT id,max(created) FROM decisions
        WHERE action IN ('approve','revise','rechecked') GROUP BY id""")
    )


def _planned(db, now):
    if not policy.exists(db, "replacements"):
        return set()
    return {
        r[0]
        for r in db.execute(
            """SELECT current FROM replacements JOIN notes
        ON notes.id = replacements.candidate
        WHERE notes.state='pending' AND (expires IS NULL OR expires>?)""",
            (now,),
        )
    }


def _candidates(db, now, query):
    """One linear scan per request. Group ids by prefix, never compare all pairs."""
    checks = _last_checks(db)
    planned = _planned(db, now)
    grouped = {}
    candidates = []
    for row in db.execute(
        """SELECT id,text,state,created,expires FROM notes
            WHERE state IN ('pending','shared','limited') AND (expires IS NULL OR expires>?)
            ORDER BY state='pending' DESC,created DESC,id""",
        (now,),
    ):
        key, text = row["id"], row["text"]
        prefix = conflict_key(text)
        normal = normalized(text)
        variant = digest(conflict_value(text)) if prefix else None
        if prefix:
            versions = grouped.setdefault(prefix, {})
            versions.setdefault(variant, []).append(key)
        if row["state"] == "pending" or query not in normal:
            continue
        checked = checks.get(key)
        since = max(row["created"], checked or 0)
        age = max(0, (now - since) // DAY)
        expires = row["expires"]
        candidates.append(
            dict(
                id=key,
                prefix=prefix,
                variant=variant,
                checked=checked,
                age=age,
                created=row["created"],
                expires=expires,
                planned=key in planned,
            )
        )

    for item in candidates:
        variants = grouped.get(item.pop("prefix"), {})
        own = item.pop("variant")
        reasons = []
        if len(variants) > 1:
            reasons.append("conflict")
        if item["expires"] is not None and item["expires"] <= now + 7 * DAY:
            reasons.append("expiring")
        if item["age"] >= DUE_DAYS:
            reasons.append("due")
        if reasons:
            # At most three links, even for thousands of same-prefix items.
            peers = []
            if len(variants) > 1:
                for variant, ids in variants.items():
                    if variant != own:
                        peers.extend(ids[: 3 - len(peers)])
                    if len(peers) == 3:
                        break
            yield dict(
                item,
                reasons=reasons,
                peers=peers,
                stale=item["age"] >= STALE_DAYS,
                can_recheck="due" in reasons and not item["planned"],
            )


def _details(pool, db, item):
    key = item["id"]
    row = db.execute("SELECT text FROM notes WHERE id=?", (key,)).fetchone()
    item.update(text=row["text"], state="shared", token=evolution.token(pool, db, item))
    peers = []
    for peer in item["peers"]:
        p = db.execute("SELECT state,text FROM notes WHERE id=?", (peer,)).fetchone()
        peers.append(dict(state="pending" if p["state"] == "pending" else "shared", text=p["text"]))
    item["peers"] = peers


def inspect(pool, offset=0, query="", category="all"):
    """Read the selected shared space only, without creating an absent database."""
    pool.require_local()
    if type(offset) is not int or not 0 <= offset <= 1000000 or category not in _FILTERS:
        raise ValueError("invalid view")
    if not isinstance(query, str) or len(query) > 160:
        raise ValueError("invalid filter")
    path = pool.path("shared")
    totals = Counter(dict.fromkeys(_FILTERS, 0))
    data = dict(
        counts={},
        items=[],
        more=False,
        totals=totals,
        clients=sorted(getattr(pool, "enabled_clients", policy.LOCAL)),
    )
    if not path.exists():
        return data
    now = int(time.time())
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=8)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        if db.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise ValueError("unknown schema")
        data["counts"] = _counts(db, now)
        selected = []
        for item in _candidates(db, now, normalized(query)):
            totals.update(["all", *item["reasons"]])
            if category == "all" or category in item["reasons"]:
                selected.append(item)
        selected.sort(
            key=lambda i: (
                "conflict" not in i["reasons"],
                "expiring" not in i["reasons"],
                i["expires"] or float("inf"),
                -i["age"],
                i["id"],
            )
        )
        data.update(items=selected[offset : offset + PAGE], more=len(selected) > offset + PAGE)
        for item in data["items"]:
            _details(pool, db, item)
    return data


def recheck(pool, key, token, confirmed):
    """Append an explicit owner acknowledgement, never touching TTL, ACL or ranking."""
    pool.require_local()
    if confirmed is not True or not isinstance(token, str) or len(token) != 64:
        raise ValueError("explicit confirmation required")
    path = pool.path("shared")
    if not path.is_file():
        raise ValueError("missing space")
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        row = evolution.note(db, key, "shared")
        evolution.verify(pool, db, row, token)
        now = int(time.time())
        if key in _planned(db, now):
            raise ValueError("resolve the pending replacement first")
        since = max(row["created"], _last_checks(db).get(key, 0))
        if now - since < DUE_DAYS * DAY:
            raise ValueError("not due")
        evolution.log(db, "rechecked", key)
    return dict(id=key, rechecked=True)
