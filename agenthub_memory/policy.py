"""Additional metadata lives only in the same SQLite database as its owner."""
import json

LOCAL = ("codex", "dsh", "agy", "gemini", "grok", "claude")


def exists(db, name):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def schema(db):
    # Avoid executescript: it would commit an active editor transaction.
    db.execute("""CREATE TABLE IF NOT EXISTS metadata (
        id TEXT PRIMARY KEY, audience TEXT, sources TEXT NOT NULL, versions TEXT NOT NULL)""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS clean_metadata AFTER DELETE ON notes
               BEGIN DELETE FROM metadata WHERE id=old.id; END;""")
    db.execute("""CREATE TABLE IF NOT EXISTS revisions(id TEXT PRIMARY KEY,previous TEXT)""")


def details(db, key):
    if exists(db, "metadata"):
        row = db.execute("SELECT audience,sources,versions FROM metadata WHERE id=?", (key,)).fetchone()
        if row:
            return tuple(json.loads(v) if v else None for v in row)
    return None, [], []


def put(db, key, audience, sources, versions):
    schema(db)
    if audience is not None and (not isinstance(audience, list) or set(audience) - set(LOCAL)):
        raise ValueError("invalid audience")
    db.execute("INSERT OR REPLACE INTO metadata VALUES(?,?,?,?)", (
        key, None if audience is None else json.dumps(sorted(set(audience))),
        json.dumps(sorted(set(sources))), json.dumps(versions[:20], ensure_ascii=False)))


def source_column(db, enabled=True):
    """Fetch attribution only. Never return access lists or edit history."""
    if enabled and exists(db, "metadata"):
        return "(SELECT sources FROM metadata WHERE id=n.id)"
    return "NULL"


def attributed(row, scope, *, cloud=False):
    hit = dict(row, state=scope)
    encoded = hit.pop("contributors", None)
    if not cloud:
        tags = json.loads(encoded) if encoded else []
        if not isinstance(tags, list):
            raise ValueError("invalid sources")
        hit["sources"] = sorted({c for c in tags + [hit["origin"]] if c in LOCAL})
    return hit


def visible(db, client, cloud=False):
    """SQL for notes aliased n. Older clients only understand state=shared."""
    if cloud or client == "chatgpt":
        if not exists(db, "cloud_access"):
            return "0", ()
        return "n.state IN ('shared','limited') AND n.id IN (SELECT id FROM cloud_access)", ()
    if not exists(db, "metadata"):
        return "n.state='shared'", ()
    return """(n.state='shared' OR (n.state='limited' AND n.id IN
            (SELECT m.id FROM metadata m, json_each(m.audience) a
             WHERE json_type(m.audience)='array' AND a.value=?)))""", (client,)

