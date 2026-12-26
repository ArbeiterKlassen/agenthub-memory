"""Rehydrate local candidates using current grants, content, attribution and expiry."""

import time

from . import policy
from .pool import connect


def refresh(pool, rows, *, shared_only=False, include_confidence=False):
    """Keep order and never upgrade a private or stale candidate to another scope."""
    pool.require_local()
    scopes = {"project" if pool.project_scope else "shared": "shared"}
    if not shared_only and pool.private:
        scopes["private"] = "private"
    current = {}
    for state, scope in scopes.items():
        ids = sorted({r["id"] for r in rows if r["state"] == state})
        if not ids:
            continue
        path = pool.path(scope)
        if not path.exists():
            continue
        with connect(path) as db:
            db.execute("BEGIN")
            where, params = pool._client_filter(db, scope)
            sources = policy.source_column(db, scope == "shared")
            confidence = "confidence," if include_confidence else ""
            for start in range(0, len(ids), 128):
                batch = ids[start : start + 128]
                marks = ",".join("?" for _ in batch)
                for row in db.execute(
                    f"""SELECT id,text,origin,created,expires,{confidence}{sources} AS contributors
                        FROM notes n WHERE ({where}) AND id IN ({marks})
                        AND (expires IS NULL OR expires>?)""",
                    (*params, *batch, int(time.time())),
                ):
                    current[state, row["id"], row["text"]] = policy.attributed(
                        row, state
                    )
    if pool.project_scope:
        pool.check()
    now = int(time.time())
    return [
        hit
        for r in rows
        if (hit := current.get((r["state"], r["id"], r["text"]))) is not None
        and (hit["expires"] is None or hit["expires"] > now)
    ]
