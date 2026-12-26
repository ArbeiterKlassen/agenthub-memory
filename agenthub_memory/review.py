"""Local owner console. Never expose a private conversation or grant by similarity."""
import re
import time
import unicodedata
import uuid

from . import evolution, lessons, policy
from .pool import clean, connect, digest, terms


def conflict_key(text):
    parts = re.split(r"[:：=]", unicodedata.normalize("NFKC", text), maxsplit=1)
    if len(parts) == 2 and 1 < len(parts[0].strip()) <= 60:
        return " ".join(parts[0].casefold().split())
    return None


def normalized(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def conflict_value(text):
    """Keep content after the separator case-sensitive, e.g. mW, MW, paths or IDs."""
    assignment = unicodedata.normalize("NFKC", text)
    return re.split(r"[:=]", assignment, maxsplit=1)[-1].strip()


def _features(text):
    key = conflict_key(text)
    identity = (key, conflict_value(text) if key else normalized(text))
    return identity, key, {t for t in terms(text) if len(t) > 1}


def _compare(left, right):
    text, key, a = left
    other_text, other_key, b = right
    if text == other_text:
        return "重复候选"
    if key and key == other_key:
        return "同名不同内容"
    if min(len(a), len(b)) >= 5:
        common = len(a & b)
        if common / (len(a) + len(b) - common) >= .72:
            return "内容相近"
    return None


def compare(left, right):
    return _compare(_features(left), _features(right))


def _counts(db, now):
    counts = dict(db.execute("""SELECT state,count(*) FROM notes WHERE expires IS NULL OR expires>? GROUP BY state""", (now,)))
    counts["shared"] = counts.get("shared", 0) + counts.pop("limited", 0)
    counts["expiring"] = db.execute("SELECT count(*) FROM notes WHERE expires>? AND expires<=?",
                                    (now, now + 7 * 86400)).fetchone()[0]
    return counts


def review(pool, state, offset=0, query=""):
    pool.require_local()
    if state not in ("pending", "shared", "expiring") or type(offset) is not int or not 0 <= offset <= 1000000:
        raise ValueError("invalid view")
    if not isinstance(query, str) or len(query) > 160:
        raise ValueError("invalid filter")
    now = int(time.time())
    cutoff = now + 7 * 86400
    with connect(pool.path("shared")) as db:
        db.execute("BEGIN")
        counts = _counts(db, now)
        where = {"pending": "state='pending'", "shared": "state IN ('shared','limited')",
                 "expiring": "expires<=?"}[state]
        order = "expires,id" if state == "expiring" else "created DESC,id"
        params = (cutoff,) if state == "expiring" else ()
        rows = list(db.execute(f"""SELECT id,text,origin,state,created,expires FROM notes
          WHERE {where} AND (expires IS NULL OR expires>?) AND instr(lower(text),lower(?))>0
          ORDER BY {order} LIMIT 21 OFFSET ?""", (*params, now, query.strip(), offset)))
        items = [dict(r) for r in rows[:20]]
        peers = list(db.execute("""SELECT id,text,state FROM notes WHERE expires IS NULL OR expires>?
                                ORDER BY (state='pending'), created DESC,id LIMIT 512""", (now,))) if items else []
        has_cloud = policy.exists(db, "cloud_access") and not getattr(pool, "project_scope", False)
        # Scope the token sets to this snapshot. Never cache note text across
        # requests, clients or projects, or re-tokenize every pair on a page.
        features = {}

        def features_of(row):
            if row["id"] not in features:
                features[row["id"]] = _features(row["text"])
            return features[row["id"]]

        for i in items:
            key = i["id"]
            audience, sources, versions = policy.details(db, key)
            if i["state"] == "limited":
                i["state"] = "shared"
                audience = audience or []
            i["audience"] = audience
            i["sources"] = sorted(set(sources + [i["origin"]]))
            i["versions"] = len(versions)
            i["cloud"] = bool(has_cloud and db.execute("SELECT 1 FROM cloud_access WHERE id=?", (key,)).fetchone())
            i["lesson"] = lessons.structured(i["text"])
            i["token"] = evolution.token(pool, db, i)
            i["ceiling"] = evolution.ceiling(db, key)
            i["replacement"] = evolution.replacement(pool, db, key)
            if policy.exists(db, "revisions"):
                old = db.execute("SELECT previous FROM revisions WHERE id=?", (key,)).fetchone()
                if old:
                    i["previous"] = old[0]
            i["similar"] = []
            left = features_of(i)
            for other in peers:
                if other["id"] == key or (i["state"] == "shared" and other["state"] == "pending"):
                    continue
                reason = _compare(left, features_of(other))
                if reason:
                    i["similar"].append(dict(evolution.summary(pool, db, other), reason=reason))
                if len(i["similar"]) == 3:
                    break
        return {"counts": counts, "items": items, "more": len(rows) > 20,
                "clients": sorted(getattr(pool, "enabled_clients", policy.LOCAL))}


def change(pool, op, key, state, text=None, *, clients=None, days=None, expected_token=None):
    pool.require_local()
    if state not in ("pending", "shared") or not isinstance(key, str) or not re.fullmatch("[a-f0-9]{32}", key):
        raise ValueError("invalid record")
    enabled = set(getattr(pool, "enabled_clients", policy.LOCAL))
    if clients is not None and (not isinstance(clients, list) or any(
            not isinstance(c, str) or c not in enabled for c in clients)):
        raise ValueError("unknown client")
    if op == "approve" and state == "pending":
        return pool.approve(key, clients, expected_token=expected_token)
    if op in ("allow-cloud", "deny-cloud") and state == "shared":
        return pool.cloud_access(key, op == "allow-cloud", expected_token=expected_token)
    if op not in ("remove", "revise", "history", "access", "expiry"):
        raise ValueError("invalid action")
    now = int(time.time())
    with connect(pool.path("shared")) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("""SELECT * FROM notes WHERE id=? AND
                      (state=? OR (state='limited' AND ?='shared'))
                      AND (expires IS NULL OR expires>?)""", (key, state, state, now)).fetchone()
        if not row:
            raise ValueError("record changed; refresh")
        evolution.verify(pool, db, row, expected_token)
        audience, sources, versions = policy.details(db, key)
        if op == "history":
            return {"versions": versions}
        if op == "remove":
            db.execute("DELETE FROM notes WHERE id=?", (key,))
            evolution.log(db, op, key)
            return {"removed": 1}
        if evolution.pair(db, key):
            raise ValueError("cancel the pending replacement before editing")
        if op == "access":
            if state != "shared" or clients is None:
                raise ValueError("select local clients explicitly")
            evolution.check_audience(pool, db, key, clients)
            policy.put(db, key, clients, sources, versions)
            db.execute("UPDATE notes SET state='limited' WHERE id=?", (key,))
            evolution.log(db, op, key)
            return {"clients": clients}
        if op == "expiry":
            if type(days) is not int or not 0 <= days <= 3650:
                raise ValueError("invalid expiry")
            expires = now + 86400 * days if days else None
            evolution.check_expiry(db, key, expires)
            db.execute("UPDATE notes SET expires=? WHERE id=?", (expires, key))
            if policy.exists(db, "cloud_access"):
                db.execute("DELETE FROM cloud_access WHERE id=?", (key,))
            evolution.log(db, op, key)
            return {"expires": expires}
        text = clean(text)
        if evolution.ceiling(db, key) is not None:
            evolution.check_transfer_text(text)
        fp = digest(" ".join(text.split()))
        if db.execute("SELECT 1 FROM notes WHERE fingerprint=? AND (expires IS NULL OR expires>?)",
                      (fp, now)).fetchone():
            raise ValueError("unchanged or duplicate")
        versions.insert(0, {"text": row["text"], "created": row["created"], "id": key, "changed": now})
        new = uuid.uuid4().hex
        evolution.revise(db, key, new)
        db.execute("DELETE FROM notes WHERE id=?", (key,))
        cur = db.execute("INSERT INTO notes VALUES(?,?,?,?,?,?,?,?)", (
            new, text, row["origin"], row["state"], now, row["expires"], row["confidence"], fp))
        policy.put(db, new, audience, sources, versions)
        db.execute("INSERT INTO revisions VALUES(?,?)", (new, key))
        if state == "shared":
            db.execute("INSERT INTO words(rowid,tokens) VALUES(?,?)", (cur.lastrowid, " ".join(terms(text))))
        return {"id": new, "state": state, "previous": key}
