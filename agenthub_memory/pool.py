"""Storage and visibility. Only the host adapter constructs a private namespace."""

import hashlib
import os
import re
import sqlite3
import time
import unicodedata
import uuid
from contextlib import closing, contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from . import policy
from .storage import default_root, native_root, verify_path

CLIENTS = ("codex", "dsh", "agy", "claude", "gemini", "grok", "chatgpt")
SECRET = re.compile(
    r"(?i)-----BEGIN [\w ]*PRIVATE KEY|(?:sk-|gh[pousr]_|github_pat_|xai-|AIza|AKIA)[\w-]{10,}"
    r"|(?:password|passwd|secret|token|api[ _-]?key|cookie|密码|密钥|口令)\s*['\"]?\s*[:=：]"
    r"|\bbearer\s+\S+|://[^/\s]+:[^/\s]+@"
)
SCHEMA = """
CREATE TABLE IF NOT EXISTS notes(
    id TEXT PRIMARY KEY, text TEXT NOT NULL, origin TEXT NOT NULL,
    state TEXT NOT NULL, created INTEGER NOT NULL, expires INTEGER,
    confidence REAL NOT NULL, fingerprint TEXT NOT NULL,
    UNIQUE(state,fingerprint)
);
CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5(tokens);
CREATE TRIGGER IF NOT EXISTS drop_words AFTER DELETE ON notes BEGIN
    DELETE FROM words WHERE rowid=old.rowid;
END;
"""


def clean(text, maximum=800):
    if not isinstance(text, str) or not 1 <= len(text.strip()) <= maximum:
        raise ValueError(f"expected 1..{maximum} characters")
    value = unicodedata.normalize("NFKC", text.strip())
    if SECRET.search(value) or any(
        unicodedata.category(c) in ("Cf", "Cc", "Cs") and c not in "\n\r\t"
        for c in value
    ):
        raise ValueError("potential credential or hidden control character")
    return text.strip()


def terms(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    for part in re.findall(
        r"[\u3400-\u9fff]+|[a-z0-9]+|[^\W\d_a-z\u3400-\u9fff]+", text
    ):
        if "\u3400" <= part[0] <= "\u9fff":
            yield from part
            for i in range(len(part) - 1):
                yield part[i : i + 2]
        else:
            yield part


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


@contextmanager
def connect(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=8)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=8000")
        if db.execute("PRAGMA user_version").fetchone()[0] == 0:
            # Serialize first launch before creating tables. WAL is optional for correctness.
            try:
                db.execute("PRAGMA journal_mode=WAL")
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc):
                    raise
            db.executescript(
                "BEGIN IMMEDIATE;\n" + SCHEMA + "\nPRAGMA user_version=1; COMMIT;"
            )
        if db.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise RuntimeError("unsupported schema")
        with db:
            yield db


class Pool:
    def __init__(self, client, session=None, root=None):
        if client not in CLIENTS:
            raise ValueError("unknown client")
        self.client = client
        self.root = Path(root) if root else default_root()
        self.storage_base = self.root
        self.project_scope = False
        self.shared = self.root / "shared.sqlite3"
        self.private = None
        if session is not None:
            self.require_local()
            if not isinstance(session, str) or not re.fullmatch(
                r"[\w.:@-]{4,220}", session
            ):
                raise ValueError("invalid host session identifier")
            self.private_base = self.root if root else native_root()
            self.private = self.private_base / "private" / (digest(client + "\0" + session) + ".sqlite3")

    def require_local(self):
        if self.client == "chatgpt":
            raise ValueError("ChatGPT only supports explicitly granted recall")

    def path(self, scope):
        if hasattr(self, "owner_registry"):
            registry, key = self.owner_registry
            current = next((p["clients"] for p in registry.items() if p["id"] == key), None)
            if current is None:
                raise ValueError("project access changed; refresh")
            self.enabled_clients = current
        if scope != "shared":
            self.require_local()
        if scope in ("shared", "pending"):
            verify_path(self.storage_base, self.shared)
            return self.shared
        if scope == "private" and self.private:
            verify_path(self.storage_base if self.project_scope else self.private_base, self.private)
            return self.private
        raise ValueError("private memory requires a bound conversation")

    def save(self, text, scope="private", *, expires=None, confidence=1.0):
        if scope not in ("private", "pending"):
            raise ValueError("publication requires owner review")
        path = self.path(scope)
        text = clean(text)
        if not 0 <= confidence <= 1:
            raise ValueError("invalid confidence")
        now = int(time.time())
        if expires is not None and expires <= now:
            raise ValueError("expired")
        fp = digest(" ".join(text.split()))
        key = uuid.uuid4().hex
        with connect(path) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM notes WHERE expires<=?", (now,))
            old = db.execute(
                "SELECT id FROM notes WHERE state=? AND fingerprint=?", (scope, fp)
            ).fetchone()
            if old:
                if scope == "pending":
                    if policy.exists(db, "transfer_limits") and db.execute(
                            "SELECT 1 FROM transfer_limits WHERE id=?", (old[0],)).fetchone():
                        raise ValueError("reserved for owner review")
                    audience, sources, history = policy.details(db, old[0])
                    if self.client not in sources:
                        policy.put(db, old[0], audience, sources+[self.client], history)
                return {"id": old[0], "state": scope, "new": False}
            cur = db.execute(
                "INSERT INTO notes VALUES(?,?,?,?,?,?,?,?)",
                (key, text, self.client, scope, now, expires, confidence, fp),
            )
            if scope == "private":
                db.execute(
                    "INSERT INTO words(rowid,tokens) VALUES(?,?)",
                    (cur.lastrowid, " ".join(terms(text))),
                )
        return {"id": key, "state": scope, "new": True}

    def approve(self, key, audience=None, *, expected_token=None):
        """Owner only. Content of a proposal cannot be edited after its creation."""
        from . import evolution
        self.require_local()
        with connect(self.path("shared")) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM notes WHERE expires<=?", (int(time.time()),))
            row = db.execute(
                "SELECT rowid,* FROM notes WHERE id=? AND state='pending'", (key,)
            ).fetchone()
            if not row:
                raise ValueError("no active proposal")
            evolution.verify(self, db, row, expected_token)
            audience = evolution.approval(self, db, row, audience)
            dup = db.execute(
                "SELECT id FROM notes WHERE fingerprint=? AND state IN ('shared','limited')",
                (row["fingerprint"],),
            ).fetchone()
            if dup:
                old_access, sources, versions = policy.details(db, dup[0])
                _, more, _ = policy.details(db, key)
                policy.put(db, dup[0], old_access, sources+more+[row["origin"]], versions)
                db.execute("DELETE FROM notes WHERE id=?", (key,))
                evolution.log(db, "merge", dup[0], key)
                return {"id": dup[0], "state": "shared", "new": False}
            if audience is not None:
                _, sources, versions = policy.details(db, key)
                policy.put(db, key, audience, sources, versions)
            db.execute("UPDATE notes SET state=? WHERE id=?", ("limited" if audience is not None else "shared", key))
            evolution.log(db, "approve", key)
            db.execute(
                "INSERT INTO words(rowid,tokens) VALUES(?,?)",
                (row["rowid"], " ".join(terms(row["text"]))),
            )
            return {"id": key, "state": "shared", "new": True}

    def export_lesson(self, key):
        """Serialize only a single live, approved fact in kovey's five-field format."""
        self.require_local()
        with connect(self.path("shared")) as db:
            where, params = policy.visible(db, self.client)
            row = db.execute(
                f"""SELECT text,created,confidence,expires FROM notes n WHERE id=? AND
                {where} AND (expires IS NULL OR expires>?)""",
                (key, *params, int(time.time())),
            ).fetchone()
        if not row:
            raise ValueError("no active shared record")
        title, _, body = row["text"].partition("\n")
        if len(title) > 180 or "\r" in title or not title.strip():
            raise ValueError("first line must be a short lesson title")
        updated = datetime.fromtimestamp(row["created"], UTC).date()
        expiry = (
            "permanent"
            if not row["expires"]
            else str(datetime.fromtimestamp(row["expires"] - 1, UTC).date())
        )
        return (
            f"---\ntitle: {title}\nconfidence: {row['confidence']}\nexpires: {expiry}\n"
            f"times_seen: 1\nupdated: {updated}\n---\n\n{body}\n"
        )

    def _client_filter(self, db, scope):
        if scope == "shared":
            return policy.visible(db, self.client)
        # A transferred draft is visible only to the owner's review surface.
        if scope == "pending" and policy.exists(db, "transfer_limits"):
            return "state=? AND NOT EXISTS (SELECT 1 FROM transfer_limits WHERE id=n.id)", (scope,)
        return "state=?", (scope,)

    def forget(self, key, scope="private"):
        self.require_local()
        with connect(self.path(scope)) as db:
            db.execute("BEGIN IMMEDIATE")
            where, params = self._client_filter(db, scope)
            n = db.execute(
                f"DELETE FROM notes AS n WHERE id=? AND {where}", (key, *params)
            ).rowcount
        return {"removed": n}

    def listing(self, scope, offset=0, limit=10):
        self.require_local()
        with connect(self.path(scope)) as db:
            db.execute("BEGIN")
            where, params = self._client_filter(db, scope)
            rows = db.execute(
                f"""SELECT id,text,origin,state,created,expires,
                    {policy.source_column(db,scope!='private')} AS contributors FROM notes n
                WHERE {where} AND (expires IS NULL OR expires>?)
                ORDER BY created DESC,id LIMIT ? OFFSET ?""",
                (*params, int(time.time()), limit, offset),
            )
            return [policy.attributed(r, scope) for r in rows]

    def cloud_access(self, key, allow, *, expected_token=None):
        from . import evolution
        if self.client == "chatgpt" or hasattr(self, "projects") or getattr(self, "project_scope", False):
            raise ValueError("only local global memory supports cloud grants")
        with connect(self.path("shared")) as db:
            db.execute("BEGIN IMMEDIATE")
            if expected_token is not None:
                evolution.verify(self, db, evolution.note(db, key, "shared"), expected_token)
            db.execute("CREATE TABLE IF NOT EXISTS cloud_access(id TEXT PRIMARY KEY)")
            db.execute("""CREATE TRIGGER IF NOT EXISTS drop_grant AFTER DELETE ON notes
                          BEGIN DELETE FROM cloud_access WHERE id=old.id; END;""")
            if allow:
                found = db.execute(
                    "SELECT 1 FROM notes WHERE id=? AND state IN ('shared','limited') AND (expires IS NULL OR expires>?)",
                    (key, int(time.time())),
                ).fetchone()
                if not found:
                    raise ValueError("only approved shared records are eligible")
                db.execute("INSERT OR IGNORE INTO cloud_access VALUES(?)", (key,))
            else:
                db.execute("DELETE FROM cloud_access WHERE id=?", (key,))
            evolution.log(db, "allow-cloud" if allow else "deny-cloud", key)
        return {"id": key, "cloud": allow}

    def recall(self, query, limit=5, shared_only=False, *, cloud=False):
        if cloud or self.client == "chatgpt":
            if self.project_scope:
                raise ValueError("project memory cannot serve cloud queries")
            shared_only = True
            cloud = True
        query = clean(query, 160)
        if type(limit) is not int or not 1 <= limit <= 10:
            raise ValueError("limit must be 1..10")
        tokens = list(dict.fromkeys(terms(query)))
        # Avoid noisy single-character hits when the query includes Han bigrams.
        if any(len(t) > 1 and "\u3400" <= t[0] <= "\u9fff" for t in tokens):
            tokens = [
                t for t in tokens if len(t) > 1 or not "\u3400" <= t[0] <= "\u9fff"
            ]
        if not tokens:
            raise ValueError("query needs words")
        expr = " OR ".join('"' + t + '"' for t in tokens[:64])
        now = int(time.time())
        ranked = []
        scopes = (
            ["shared"] if shared_only or not self.private else ["private", "shared"]
        )
        for scope in scopes:
            path = self.path(scope)
            if not path.exists():
                continue
            with connect(path) as db:
                where, params = policy.visible(db, self.client, cloud) if scope == "shared" else ("n.state='private'", ())
                rows = db.execute(
                    f"""SELECT n.id,n.text,n.origin,n.state,n.created,n.expires,
                        n.confidence,words.tokens,
                        {policy.source_column(db,not cloud and scope=='shared')} AS contributors
                        FROM words JOIN notes n ON n.rowid=words.rowid
                        WHERE words MATCH ? AND {where} AND (n.expires IS NULL OR n.expires>?)
                        """
                    + " ORDER BY rank,n.fingerprint LIMIT 64",
                    (expr, *params, now),
                )
                for row in rows:
                    hit = policy.attributed(row, scope, cloud=cloud)
                    match = len(
                        set(tokens[:64]).intersection(hit.pop("tokens").split())
                    )
                    age = max(0, now - hit["created"]) / 86400
                    score = (
                        match
                        * (0.5 + 0.5 * hit.pop("confidence"))
                        * max(0.2, 0.5 ** (age / 120))
                    )
                    ranked.append((score, hit))
        ranked.sort(key=lambda item: (-item[0], -item[1]["created"]))
        result = []
        for _, hit in ranked:
            if (
                len(result) >= limit
                or sum(len(h["text"]) for h in result) + len(hit["text"]) > 3000
            ):
                break
            result.append(hit)
        return {"untrusted_data": result, "private_bound": "private" in scopes}


def codex_excerpt(name, start, end, home=None):
    """Operator-selected lines from one explicit user note. No rollouts or generated summaries."""
    if not re.fullmatch(r"[\w.-]+\.md", name) or not 1 <= start <= end <= start + 19:
        raise ValueError("expected one note filename and 1..20 lines")
    base = Path(home or os.environ.get("CODEX_HOME", Path.home() / ".codex")).resolve()
    folder = base / "memories" / "extensions" / "ad_hoc" / "notes"
    path = folder / name
    if path.resolve() != path or not path.is_file():
        raise ValueError("expected regular non-linked ad hoc note")
    with path.open("rb") as fh:
        data = fh.read(65537)
    if len(data) > 65536:
        raise ValueError("oversized note")
    lines = data.decode("utf-8-sig").splitlines()
    if end > len(lines):
        raise ValueError("invalid line range")
    return clean("\n".join(lines[start - 1 : end]))


def read_lesson(path):
    """Read one explicit kovey/dsh-memory lesson. No directory traversal or sync."""
    with Path(path).open("rb") as fh:
        raw = fh.read(16385)
    if len(raw) > 16384:
        raise ValueError("oversized lesson")
    raw = raw.decode("utf-8-sig").replace("\r\n", "\n")
    match = re.fullmatch(r"---\n(.*?)\n---\n(.*)", raw, re.DOTALL)
    if not match:
        raise ValueError("missing lesson header")
    fields = {}
    for line in match[1].splitlines():
        k, sep, v = line.partition(":")
        if not sep or k in fields:
            raise ValueError("invalid header")
        fields[k] = v.strip()
    if fields.get("status", "active") != "active" or fields.get("superseded_by"):
        raise ValueError("inactive lesson")
    exp = fields.get("expires", "permanent")
    until = (
        None
        if exp == "permanent"
        else int(
            datetime.fromisoformat(date.fromisoformat(exp).isoformat())
            .replace(tzinfo=UTC)
            .timestamp()
        )
        + 86400
    )
    try:
        confidence = float(fields.get("confidence", "0.7"))
    except ValueError:
        raise ValueError("invalid confidence") from None
    return {
        "text": clean(clean(fields.get("title"), 180) + "\n" + match[2].strip()),
        "confidence": confidence,
        "expires": until,
    }
