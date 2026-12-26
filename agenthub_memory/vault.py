"""Client-local project memory. No publication, private-chat or cloud operations."""
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3
import time
import uuid

from .policy import LOCAL
from .pool import clean, digest
from .projects import Projects
from .storage import verify_path


def project_id(directory):
    return digest(os.path.normcase(str(directory)))


def store_path(root, client, key):
    if client not in LOCAL or not re.fullmatch("[a-f0-9]{64}", key):
        raise ValueError("invalid project binding")
    suffix = Path("environments") / client / "projects" / key / "vault.sqlite3"
    return root / suffix


def field(text, limit):
    value = clean(text, limit)
    if len(value.splitlines()) != 1:
        raise ValueError("expected one line")
    return value


def record(data):
    if not isinstance(data, dict) or set(data) - {"text", "group", "tags", "source"}:
        raise ValueError("expected text and optional group, tags, source")
    text = clean(data.get("text"), 2000)
    group = field(data.get("group", "未分类"), 48)
    source = field(data["source"], 160) if data.get("source", "") != "" else ""
    tags = data.get("tags", [])
    if not isinstance(tags, list) or len(tags) > 12:
        raise ValueError("expected at most twelve tags")
    tags = sorted({field(t, 32) for t in tags})
    # Preserve newlines and code indentation when deciding whether to merge.
    fp = digest(text.replace("\r\n", "\n").replace("\r", "\n"))
    return text, group, json.dumps(tags, ensure_ascii=False), source, fp


def unpack(row):
    d = dict(row)
    d["tags"] = json.loads(d["tags"])
    return d


def valid_key(key, version=1):
    if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{32}", key):
        raise ValueError("invalid id")
    if type(version) is not int or not 1 <= version < 2**63:
        raise ValueError("specify current version")


def find_binding(projects, client, directory, init=False):
    if client not in LOCAL:
        raise ValueError("local clients only")
    directory = Path(directory).resolve(strict=True)
    if not directory.is_dir() or directory == directory.parent:
        raise ValueError("choose a project directory")
    registered = {p["id"]: p for p in projects.items()}
    located = None
    for folder in (directory, *directory.parents):
        key = project_id(folder)
        # A self-initialized child must never bypass a registered parent's denial.
        if key in registered:
            item = registered[key]
            if client not in item["clients"]:
                raise ValueError("client not enabled in this project")
            if located is None:
                located = (key, item["label"])
            break
        if located is None and (store_path(projects.root, client, key).is_file()
                                or (init and directory == folder)):
            located = (key, folder.name)
    if located is None:
        raise ValueError("no project vault; run vault init at the project root")
    return located


COLUMNS = 'id,version,text,category AS "group",tags,source,updated'


class Vault:
    def __init__(self, client, directory, root=None, *, init=False):
        self.client = client
        self.projects = Projects(root)
        self.directory = Path(directory).resolve(strict=True)
        self.key, self.label = find_binding(self.projects, client, self.directory, init)
        self.path = store_path(self.projects.root, client, self.key)
        if init:
            with self.open(write=True, init=True):
                pass

    def check(self):
        key, _ = find_binding(self.projects, self.client, self.directory)
        if key != self.key:
            raise ValueError("project binding changed; reopen the vault")

    @contextmanager
    def open(self, write=False, init=False):
        if not init:
            self.check()
        verify_path(self.projects.root, self.path)
        if write:
            self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        uri = self.path.as_uri() + ("?mode=rwc" if write else "?mode=ro")
        with closing(sqlite3.connect(uri, uri=True, timeout=8)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA secure_delete=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            if write:
                db.execute("""CREATE TABLE IF NOT EXISTS binding(
                    slot INTEGER PRIMARY KEY CHECK(slot=1), client TEXT, project TEXT, label TEXT)""")
                db.execute("INSERT OR IGNORE INTO binding VALUES(1,?,?,?)",
                           (self.client, self.key, self.label))
                db.execute("""CREATE TABLE IF NOT EXISTS entries(
                    id TEXT PRIMARY KEY, version INTEGER NOT NULL, text TEXT NOT NULL,
                    category TEXT NOT NULL, tags TEXT NOT NULL, source TEXT NOT NULL,
                    fp TEXT UNIQUE NOT NULL, updated INTEGER NOT NULL)""")
                db.execute("CREATE INDEX IF NOT EXISTS recent ON entries(updated DESC,id)")
            identity = db.execute("SELECT client,project FROM binding").fetchone()
            if not identity or tuple(identity) != (self.client, self.key):
                raise ValueError("vault identity mismatch")
            yield db
            if not init:
                self.check()

    def status(self) -> dict:
        self.check()
        status = {"environment": self.client, "project": self.label, "project_id": self.key,
                  "initialized": self.path.is_file(), "count": 0, "groups": []}
        if status["initialized"]:
            with self.open() as db:
                status["count"] = db.execute("SELECT count(*) FROM entries").fetchone()[0]
                status["groups"] = [dict(r) for r in db.execute(
                    "SELECT category AS name,count(*) AS total FROM entries GROUP BY category ORDER BY total DESC,category LIMIT 50")]
        return status

    def upload(self, records):
        if not isinstance(records, list) or not 1 <= len(records) <= 100:
            raise ValueError("expected 1..100 entries")
        values = [record(r) for r in records]
        results = []
        with self.open(write=True) as db:
            for fields in values:
                old = db.execute("SELECT id,version FROM entries WHERE fp=?", (fields[-1],)).fetchone()
                if old:
                    results.append(dict(old, new=False))
                    continue
                key = uuid.uuid4().hex
                db.execute("INSERT INTO entries VALUES(?,1,?,?,?,?,?,?)",
                           (key, *fields, int(time.time())))
                results.append({"id": key, "version": 1, "new": True})
        return {"items": results, "inserted": sum(i["new"] for i in results)}

    def search(self, query: str = "", group: str = "", tag: str = "", limit: int = 5, offset: int = 0) -> dict:
        if type(limit) is not int or not 1 <= limit <= 20 or type(offset) is not int or not 0 <= offset < 2**63:
            raise ValueError("invalid page")
        if not all(isinstance(s, str) for s in (query, group, tag)):
            raise ValueError("invalid filter")
        criteria, args = [], []
        if query:
            criteria.append("""instr(lower(text||char(10)||category||char(10)||tags||char(10)||source),lower(?))>0""")
            args.append(clean(query, 160))
        if group:
            criteria.append("category=?")
            args.append(field(group, 48))
        if tag:
            criteria.append("EXISTS(SELECT 1 FROM json_each(entries.tags) WHERE value=?)")
            args.append(field(tag, 32))
        self.check()
        if not self.path.exists():
            return {"untrusted_data": [], "next_offset": None}
        where = " AND ".join(criteria) if criteria else "1"
        result = []
        size = 0
        with self.open() as db:
            for row in db.execute(f"SELECT {COLUMNS} FROM entries WHERE {where} ORDER BY updated DESC,id LIMIT ? OFFSET ?",
                                  (*args, limit+1, offset)):
                item = unpack(row)
                size += len(json.dumps(item, ensure_ascii=False))
                if len(result) == limit or (result and size > 6000):
                    return {"untrusted_data": result, "next_offset": offset + len(result)}
                result.append(item)
        return {"untrusted_data": result, "next_offset": None}

    def get(self, id: str) -> dict:
        valid_key(id)
        with self.open() as db:
            row = db.execute(f"SELECT {COLUMNS} FROM entries WHERE id=?", (id,)).fetchone()
            if row is None:
                raise ValueError("record not found")
            return {"untrusted_data": [unpack(row)]}

    def edit(self, id, version, changes):
        valid_key(id, version)
        if not isinstance(changes, dict) or not changes:
            raise ValueError("specify at least one field")
        with self.open(write=True) as db:
            row = db.execute(f"SELECT {COLUMNS} FROM entries WHERE id=? AND version=?", (id, version)).fetchone()
            if not row:
                raise ValueError("missing or stale record")
            old = unpack(row)
            fields = record({k: old[k] for k in ("text","group","tags","source")} | changes)
            if db.execute("SELECT id FROM entries WHERE fp=? AND id<>?", (fields[-1],id)).fetchone():
                raise ValueError("duplicate; review the other entry before consolidating")
            db.execute("""UPDATE entries SET version=version+1,text=?,category=?,tags=?,source=?,fp=?,updated=?
                          WHERE id=? AND version=?""", (*fields, int(time.time()), id, version))
        return {"id": id, "version": version + 1}

    def remove(self, id, version):
        valid_key(id, version)
        with self.open(write=True) as db:
            n = db.execute("DELETE FROM entries WHERE id=? AND version=?", (id, version)).rowcount
            if n != 1:
                raise ValueError("missing or stale record")
        return {"id": id, "removed": True}


def inventory(root):
    """Owner panel only. Read counts and labels, never entry text or conversation files."""
    result = []
    for client in LOCAL:
        parent = root / "environments" / client / "projects"
        if not parent.is_dir():
            continue
        for folder in sorted(parent.iterdir()):
            if not re.fullmatch("[a-f0-9]{64}", folder.name):
                continue
            path = store_path(root, client, folder.name)
            if not path.is_file():
                continue
            try:
                verify_path(root, path)
                with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=.5)) as db:
                    info = db.execute("SELECT label FROM binding WHERE client=? AND project=?",
                                      (client, folder.name)).fetchone()
                    if info:
                        n = db.execute("SELECT count(*) FROM entries").fetchone()[0]
                        result.append({"environment":client,"project": info[0],"id":folder.name[:10],"count":n})
            except (OSError, ValueError, sqlite3.Error):
                continue
    return result
