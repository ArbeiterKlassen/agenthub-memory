"""Owner-side conflict decisions. Shared data only; no private DB or cloud adapter."""
import json
import re
import sqlite3
import time
import unicodedata
import uuid
from contextlib import closing

from . import lessons, policy
from .pool import connect, digest
from .storage import verify_path


def _schema(db):
    # Never use executescript here. Every decision is part of the caller's transaction.
    db.execute("""CREATE TABLE IF NOT EXISTS decisions (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, action TEXT NOT NULL, created INTEGER NOT NULL,
        id TEXT NOT NULL, other TEXT)""")
    db.execute("CREATE INDEX IF NOT EXISTS decision_ids ON decisions(id,seq)")
    db.execute("""CREATE TABLE IF NOT EXISTS replacements (
        candidate TEXT PRIMARY KEY, current TEXT NOT NULL, token TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS transfer_limits (
        id TEXT PRIMARY KEY, audience TEXT NOT NULL, expires INTEGER)""")
    # Keep pending replacements stale if *current* disappears. Never silently turn
    # a failed replacement into a conventional approval.
    db.execute("""CREATE TRIGGER IF NOT EXISTS clean_evolution AFTER DELETE ON notes BEGIN
        DELETE FROM replacements WHERE candidate=old.id;
        DELETE FROM transfer_limits WHERE id=old.id;
        END""")


def log(db, action, key, other=None):
    if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{32}", key):
        raise ValueError("invalid record")
    _schema(db)
    db.execute("INSERT INTO decisions(action,created,id,other) VALUES(?,?,?,?)",
               (action, int(time.time()), key, other))


def events(pool, offset=0):
    from .review import _counts
    pool.require_local()
    if type(offset) is not int or not 0 <= offset <= 1000000:
        raise ValueError("invalid offset")
    with connect(pool.path("shared")) as db:
        db.execute("BEGIN")
        counts = _counts(db, int(time.time()))
        if not policy.exists(db, "decisions"):
            return {"items": [], "more": False, "counts": counts}
        rows = list(db.execute("""SELECT action,created,id,other FROM decisions
                               ORDER BY seq DESC LIMIT 21 OFFSET ?""", (offset,)))
        return {"items": [dict(row) for row in rows[:20]], "more": len(rows) > 20, "counts": counts}


def note(db, key, state):
    if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{32}", key):
        raise ValueError("invalid record")
    row = db.execute("SELECT * FROM notes WHERE id=? AND (expires IS NULL OR expires>?)",
                     (key, int(time.time()))).fetchone()
    if not row or state != ("shared" if row["state"] == "limited" else row["state"]):
        raise ValueError("record changed; refresh")
    return row


def pair(db, key):
    if policy.exists(db, "replacements"):
        return db.execute("SELECT current, token FROM replacements WHERE candidate=?", (key,)).fetchone()


def _limit(db, key):
    if policy.exists(db, "transfer_limits"):
        return db.execute("SELECT audience,expires FROM transfer_limits WHERE id=?", (key,)).fetchone()


def ceiling(db, key):
    row = _limit(db, key)
    if row:
        clients = json.loads(row["audience"])
        if not isinstance(clients, list) or not clients or any(c not in policy.LOCAL for c in clients):
            raise ValueError("invalid transfer limits")
        return clients


def check_expiry(db, key, expires):
    limit = _limit(db, key)
    if limit and limit["expires"] and (expires is None or expires > limit["expires"]):
        raise ValueError("cannot extend the transferred lesson's expiry")


def _enabled(pool):
    return set(getattr(pool, "enabled_clients", policy.LOCAL))


def check_audience(pool, db, key, clients):
    cap = ceiling(db, key)
    allowed = _enabled(pool)
    if cap is not None:
        allowed.intersection_update(cap)
    if clients is not None and (not isinstance(clients, list) or any(
            not isinstance(c, str) or c not in allowed for c in clients)):
        raise ValueError("requested audience exceeds allowed scope")
    return sorted(allowed)


def _visible(pool, db, row):
    audience = check_audience(pool, db, row["id"], None)
    if row["state"] == "limited":
        local = policy.details(db, row["id"])[0]
        if not isinstance(local, list) or any(c not in policy.LOCAL for c in local):
            raise ValueError("invalid restricted audience")
        audience = sorted(set(audience).intersection(local))
    return audience


def token(pool, db, row):
    """Opaque compare-and-swap value, not an authorization credential."""
    key = row["id"]
    actual = db.execute("SELECT * FROM notes WHERE id=?", (key,)).fetchone()
    grant = policy.exists(db, "cloud_access") and bool(db.execute(
        "SELECT 1 FROM cloud_access WHERE id=?", (key,)).fetchone())
    revision = None
    if policy.exists(db, "decisions"):
        revision = db.execute("SELECT MAX(seq) FROM decisions WHERE id=?", (key,)).fetchone()[0]
    return digest(json.dumps([list(actual), policy.details(db, key), grant, revision,
                              sorted(_enabled(pool)), list(pair(db, key) or ()),
                              list(_limit(db, key) or ())], ensure_ascii=False))


def verify(pool, db, row, expected):
    if expected is not None and token(pool, db, row) != expected:
        raise ValueError("record changed; refresh")


def summary(pool, db, row):
    pending = row["state"] == "pending"
    return dict(id=row["id"], text=row["text"], token=token(pool, db, row),
                state="pending" if pending else "shared",
                audience=None if pending else _visible(pool, db, row))


def replacement(pool, db, key):
    planned = pair(db, key)
    if not planned:
        return None
    current, previous = planned
    try:
        row = note(db, current, "shared")
    except ValueError:
        return dict(id=current, text="", token=None, audience=[], stale=True)
    view = summary(pool, db, row)
    view["stale"] = view["token"] != previous
    view["audience"] = sorted(set(view["audience"]) & set(check_audience(pool, db, key, None)))
    return view


def resolve(pool, candidate, candidate_token, current, current_token, action):
    """Keep is final; replace is only a plan. The owner must approve separately."""
    from .review import compare
    pool.require_local()
    if action not in ("replace", "keep", "cancel") or not candidate_token:
        raise ValueError("invalid decision")
    with connect(pool.path("shared")) as db:
        db.execute("BEGIN IMMEDIATE")
        row = note(db, candidate, "pending")
        verify(pool, db, row, candidate_token)
        planned = pair(db, candidate)
        if action == "cancel":
            if not planned or planned["current"] != current:
                raise ValueError("no matching replacement")
            db.execute("DELETE FROM replacements WHERE candidate=?", (candidate,))
        else:
            old = note(db, current, "shared")
            if planned or not current_token or not compare(row["text"], old["text"]):
                raise ValueError("choose a current conflict first")
            verify(pool, db, old, current_token)
            if action == "keep":
                db.execute("DELETE FROM notes WHERE id=?", (candidate,))
                log(db, action, current, candidate)
                return dict(id=current, state="shared", action=action)
            _schema(db)
            db.execute("INSERT INTO replacements VALUES(?,?,?)", (candidate, current, current_token))
        log(db, action, candidate, current)
        return dict(id=candidate, state="pending", action=action)


def revise(db, old, new):
    log(db, "revise", new, old)
    db.execute("UPDATE transfer_limits SET id=? WHERE id=?", (new, old))


def approval(pool, db, candidate, clients):
    """Called under Pool.approve's write lock before publication or deduplication."""
    key = candidate["id"]
    allowed = check_audience(pool, db, key, clients)
    cap = ceiling(db, key)
    planned = pair(db, key)
    if not planned:
        return allowed if cap is not None and clients is None else clients
    old_key, old_token = planned
    old = note(db, old_key, "shared")
    verify(pool, db, old, old_token)
    allowed = sorted(set(allowed).intersection(_visible(pool, db, old)))
    if clients is not None and set(clients) - set(allowed):
        raise ValueError("replacement cannot expand audience")
    if db.execute("""SELECT 1 FROM notes WHERE fingerprint=? AND state IN ('shared','limited')
                  AND id!=?""", (candidate["fingerprint"], old_key)).fetchone():
        raise ValueError("duplicate shared record")
    # Preserve the shorter active lifetime. A previously transferred memory
    # also keeps its hard cap through replacements and subsequent revisions.
    dates = [d for d in (old["expires"], candidate["expires"]) if d is not None]
    expires = min(dates) if dates else None
    if cap is not None or ceiling(db, old_key) is not None:
        check_transfer_text(candidate["text"])
        if not allowed:
            raise ValueError("transfer has no eligible recipients")
        db.execute("INSERT OR REPLACE INTO transfer_limits VALUES(?,?,?)",
                   (key, json.dumps(allowed), expires))
    _, sources, versions = policy.details(db, key)
    prior = policy.details(db, old_key)[2]
    versions.insert(0, {"text": old["text"], "created": old["created"],
                        "id": old_key, "changed": int(time.time())})
    policy.put(db, key, clients if clients is not None else allowed, sources, versions + prior)
    db.execute("INSERT OR REPLACE INTO revisions VALUES(?,?)", (key, old_key))
    db.execute("UPDATE notes SET expires=? WHERE id=?", (expires, key))
    db.execute("DELETE FROM replacements WHERE candidate=?", (key,))
    db.execute("DELETE FROM notes WHERE id=?", (old_key,))
    log(db, "replace-approved", key, old_key)
    return allowed if clients is None else clients


_PRIVATE = re.compile(
    r"(?i)(?:[a-z]:[/\\]|file:|https?:|ssh:|~/|~\\|[/\\]{2}|(?:^|[\s：:])[/\\])"
    r"|(?:[\w.-]+[/\\])+(?:[\w.-]+)"
    r"|[\w.%+-]+@[\w.-]+|\b(?:\d{1,3}\.){3}\d{1,3}\b|(?<!\d)\+?\d[\d() -]{6,}\d"
    r"|[a-f0-9]{16,}|(?:[a-f0-9]{4,}-){3}[a-f0-9-]{4,}"
    r"|(?:qq号?|手机号|身份证|学号|微信号|住址|邮箱)\s*[:=]"
)


def check_transfer_text(text):
    if _PRIVATE.search(unicodedata.normalize("NFKC", text)):
        raise ValueError("remove identifiers, addresses and paths from transferred lessons")


def _redacted(text, original, source_label):
    def compact(value):
        return "".join(c for c in unicodedata.normalize("NFKC", value).casefold() if c.isalnum())

    check_transfer_text(text)
    if compact(text) == compact(original):
        raise ValueError("provide a rewritten lesson without identifiers, addresses or paths")
    if len(compact(source_label)) >= 3 and compact(source_label) in compact(text):
        raise ValueError("remove the source project name")


def transfer(projects, source, target, key, token, fields, *, commit=False):
    """Preview and recheck a single sanitized lesson. No destination writes on preview."""
    if source == target or "global" in (source, target) or not token:
        raise ValueError("choose two different registered projects")
    text = lessons.render(fields)
    verify_path(projects.root, projects.path)
    if not projects.path.is_file():
        raise ValueError("project registry unavailable")
    # Serialize registry changes and opposite-direction transfers. Only the target
    # database changes, so no multi-DB commit is required, even in WAL mode.
    with closing(sqlite3.connect(projects.path, timeout=8)) as registry, registry:
        registry.execute("BEGIN IMMEDIATE")
        src, dst = projects.owner_pool(source), projects.owner_pool(target)
        if not src.path("shared").is_file():
            raise ValueError("missing source")
        with connect(src.path("shared")) as db:
            db.execute("BEGIN IMMEDIATE")
            row = note(db, key, "shared")
            verify(src, db, row, token)
            if not lessons.structured(row["text"]):
                raise ValueError("only approved structured lessons can be transferred")
            label = next(p["label"] for p in projects.items() if p["id"] == source)
            _redacted(text, row["text"], label)
            cap = sorted(set(_visible(src, db, row)) & _enabled(dst))
            if not cap:
                raise ValueError("no overlapping local audience")
            expires = row["expires"]
            preview = digest(json.dumps([source, target, token, text, cap, sorted(_enabled(dst))]))
            if commit is False:
                return dict(text=text, preview=preview, ceiling=cap, expires=expires)
            if commit != preview:
                raise ValueError("review the exact lesson and recipients again")
            fp = digest(" ".join(text.split()))
            with connect(dst.path("shared")) as target_db:
                target_db.execute("BEGIN IMMEDIATE")
                now = int(time.time())
                if expires is not None and expires <= now:
                    raise ValueError("source expired")
                duplicate = target_db.execute(
                    "SELECT id,expires FROM notes WHERE fingerprint=?", (fp,)
                ).fetchall()
                if any(r["expires"] is None or r["expires"] > now for r in duplicate):
                    raise ValueError("the destination already contains this lesson")
                target_db.execute("DELETE FROM notes WHERE fingerprint=? AND expires<=?", (fp, now))
                new = uuid.uuid4().hex
                target_db.execute("INSERT INTO notes VALUES(?,?,?,?,?,?,?,?)", (
                    new, text, "owner", "pending", now, expires, row["confidence"], fp))
                log(target_db, "transfer", new)
                target_db.execute("INSERT INTO transfer_limits VALUES(?,?,?)",
                                  (new, json.dumps(cap), expires))
                return dict(id=new, state="pending", new=True, ceiling=cap, expires=expires)
