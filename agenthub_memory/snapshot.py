"""Local owner snapshots. No credentials, overwrites, cloud grants on restore or hot swaps."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import tempfile
import time
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path

from . import __version__, evolution, policy
from .pool import terms
from .projects import Projects
from .storage import default_root, native_root, verify_path

FORMAT = "agenthub-memory/snapshot/1"
LIMIT = 512
MAX_TIMEOUT = 600
MAX_BYTES = 2 * 1024**3
KEY = r"[0-9a-f]{64}"
NOTES = re.compile(rf"(?:projects/{KEY}/)?(?:shared|private/{KEY})\.sqlite3")
VAULT = re.compile(rf"environments/({'|'.join(policy.LOCAL)})/projects/({KEY})/vault\.sqlite3")


def _require(ok, reason="invalid or incomplete snapshot"):
    if not ok:
        raise ValueError(reason)


def _path(p):
    p = Path(p).expanduser().absolute()
    _require(".." not in p.parts)
    verify_path(Path(p.anchor), p)
    return p


def _separate(a, b):
    _require(not (a.is_relative_to(b) or b.is_relative_to(a)), "use a separate location")


def _files(base, private, vaults, split=None):
    """Enumerate exactly the known database namespaces, never arbitrary profile content."""
    files = {}

    def add(path, rel):
        path = _path(path)
        if path.exists():
            _require(stat.S_ISREG(path.stat().st_mode))
            for suffix in ("-wal", "-shm", "-journal"):
                _path(str(path) + suffix)
            files[rel] = path
            _require(len(files) <= LIMIT, "too many databases for a single snapshot")

    def directories(parent):
        parent = _path(parent)
        if parent.exists():
            for child in parent.iterdir():
                if re.fullmatch(KEY, child.name):
                    yield _path(child)

    def sessions(parent, prefix):
        folder = _path(parent / "private")
        if private and folder.exists():
            for p in folder.glob("*.sqlite3"):
                _require(re.fullmatch(KEY, p.stem))
                add(p, prefix + "private/" + p.name)

    for name in ("shared.sqlite3", "projects.sqlite3"):
        add(base / name, name)
    for folder in directories(base / "projects"):
        prefix = f"projects/{folder.name}/"
        add(folder / "shared.sqlite3", prefix + "shared.sqlite3")
        if private:
            sessions(folder, prefix)
    if private:
        sessions(split or base, "")
    for client in vaults:
        _require(client in policy.LOCAL)
        for folder in directories(base / "environments" / client / "projects"):
            p = folder / "vault.sqlite3"
            add(p, p.relative_to(base).as_posix())
    _require(files, "no selected databases")
    return dict(sorted(files.items()))


def _identity(files):
    result = {}
    for k, p in files.items():
        s = p.stat()
        result[k] = (s.st_dev, s.st_ino)
    return result


def _hash(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _open(path, mode):
    return sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=1.5)


@contextmanager
def _output(dest):
    _require(not dest.exists(), "destination must be new")
    dest.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".ahm-") as temp:
        stage = Path(temp) / "bundle"
        stage.mkdir(mode=0o700)
        yield stage
        _require(not dest.exists(), "destination changed while working")
        stage.rename(dest)


def _schema(db, rel):
    _require(db.execute("PRAGMA quick_check").fetchone() == ("ok",), "SQLite integrity error")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if rel == "projects.sqlite3":
        db.execute("SELECT id,location,label,clients FROM projects LIMIT 0")
        _require(version == 0)
    elif match := VAULT.fullmatch(rel):
        db.execute("SELECT id,version,text,category,tags,source,fp,updated FROM entries LIMIT 0")
        _require(
            version == 0
            and db.execute("SELECT client,project FROM binding").fetchall() == [match.groups()],
            "vault binding mismatch",
        )
    else:
        _require(NOTES.fullmatch(rel) and version == 1, "unsupported note schema")
        db.execute("SELECT id,text,origin,state,created,expires,confidence,fingerprint FROM notes LIMIT 0")
        db.execute("SELECT tokens FROM words LIMIT 0")
        condition = (
            "state!='private'" if "private/" in rel else "state NOT IN ('shared','limited','pending')"
        )
        _require(
            not db.execute("SELECT 1 FROM notes WHERE " + condition + " LIMIT 1").fetchone(),
            "incorrect memory scope",
        )
        if db.execute("SELECT 1 FROM notes WHERE state='limited' LIMIT 1").fetchone():
            _require(policy.exists(db, "metadata"), "missing access list")
            for (key,) in db.execute("SELECT id FROM notes WHERE state='limited'"):
                audience = policy.details(db, key)[0]
                _require(
                    isinstance(audience, list) and all(c in policy.LOCAL for c in audience),
                    "invalid access list",
                )
    return version


def _bindings(base, names):
    ids = {i["id"] for i in Projects(base).items()}
    for name in names:
        if name.startswith("projects/"):
            _require(name.split("/")[1] in ids, "missing project binding")
        # A vault can be initialized before its project is shared. Its binding
        # is verified in _schema without requiring a shared registry entry.


def source_roots(root=None, *, private=False):
    """Resolve the actual shared and optional split private roots for a single operation."""
    base = _path(default_root() if root is None else root)
    split = _path(native_root()) if private and root is None else None
    return base, split


def create(dest, *, root=None, private=False, vaults=(), timeout=60, expected_sources=None):
    base, split = source_roots(root, private=private)
    _require(expected_sources is None or expected_sources == (base, split), "snapshot source changed")
    dest = _path(dest)
    _separate(base, dest)
    if split:
        _separate(split, dest)
    _require(0 < timeout <= MAX_TIMEOUT)
    vaults = sorted(set(vaults))
    deadline = time.monotonic() + timeout

    def progress(*_):
        if time.monotonic() >= deadline:
            raise TimeoutError("snapshot deadline exceeded")

    def discover():
        return _files(base, private, vaults, split)

    files = discover()
    original = _identity(files)
    rows = []
    total = 0
    with _output(dest) as stage:
        with ExitStack() as stack:
            # Lock in the same order as transfers (registry first). Pin read snapshots
            # while every writer is excluded, then release locks BEFORE bulk copying.
            with ExitStack() as locks:
                for path in files.values():
                    progress()
                    writer = locks.enter_context(closing(_open(path, "rw")))
                    writer.execute("BEGIN IMMEDIATE")
                readers = {}
                for name, path in files.items():
                    reader = stack.enter_context(closing(_open(path, "ro")))
                    reader.execute("BEGIN")
                    reader.execute("SELECT count(*) FROM sqlite_schema").fetchone()
                    readers[name] = reader
                _require(original == _identity(discover()), "store set changed; retry")
                stamp = int(time.time())
            for name, reader in readers.items():
                progress()
                total += (
                    reader.execute("PRAGMA page_size").fetchone()[0]
                    * reader.execute("PRAGMA page_count").fetchone()[0]
                )
                _require(total <= MAX_BYTES, "snapshot exceeds size limit")
                out = stage / name
                out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with closing(sqlite3.connect(out)) as copy:
                    reader.backup(copy, pages=128, progress=progress, sleep=0.02)
                    copy.execute("PRAGMA journal_mode=DELETE")
                    version = _schema(copy, name)
                rows.append(dict(path=name, size=out.stat().st_size, sha256=_hash(out), schema=version))
        _bindings(stage, files)
        info = dict(
            format=FORMAT, version=__version__, created=stamp, files=rows, private=private, vaults=vaults
        )
        manifest = stage / "manifest.json"
        manifest.write_text(json.dumps(info, indent=2), encoding="utf-8")
        digest = _hash(manifest)
        progress()
    return dict(
        status="created", databases=len(rows), manifest_sha256=digest, private=private, vaults=vaults
    )


def _unique(items):
    result = dict(items)
    _require(len(result) == len(items))
    return result


def _supported(version):
    """Keep earlier 1.x stores readable across upgrades, never assume forward compatibility."""
    if version == "0.5.0":
        return True
    pattern = r"1\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)"
    if not isinstance(version, str) or not re.fullmatch(pattern, version, re.ASCII):
        return False
    return tuple(map(int, version.split("."))) <= tuple(map(int, __version__.split(".")))


def _verify(src, expected=None):
    manifest = _path(src / "manifest.json")
    _require(manifest.is_file() and manifest.stat().st_size <= 1024**2)
    raw = manifest.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    _require(not expected or expected == digest, "manifest digest mismatch")
    info = json.loads(raw, object_pairs_hook=_unique)
    _require(
        isinstance(info, dict)
        and set(info) == {"format", "version", "created", "files", "private", "vaults"}
    )
    _require(
        info["format"] == FORMAT and _supported(info["version"]),
        "unsupported snapshot version",
    )
    _require(
        type(info["private"]) is bool
        and isinstance(info["vaults"], list)
        and all(v in policy.LOCAL for v in info["vaults"])
    )
    rows = info["files"]
    _require(isinstance(rows, list) and 0 < len(rows) <= LIMIT)
    seen = set()
    total = 0
    for row in rows:
        _require(isinstance(row, dict) and set(row) == {"path", "size", "sha256", "schema"})
        name = row["path"]
        _require(isinstance(name, str) and name not in seen)
        vault = VAULT.fullmatch(name)
        _require(
            name == "projects.sqlite3" or NOTES.fullmatch(name) or (vault and vault[1] in info["vaults"])
        )
        _require(info["private"] or "private/" not in name)
        seen.add(name)
        path = _path(src / name)
        _require(path.is_file() and path.stat().st_size == row["size"])
        total += row["size"]
        _require(total <= MAX_BYTES and _hash(path) == row["sha256"], "snapshot content mismatch")
        for suffix in ("-wal", "-shm", "-journal"):
            _require(not os.path.lexists(str(path) + suffix), "unexpected SQLite sidecar")
        with closing(_open(path, "ro")) as db:
            _require(_schema(db, name) == row["schema"])
    _require(seen == set(_files(src, info["private"], info["vaults"])), "snapshot inventory mismatch")
    _bindings(src, seen)
    return info, digest


def verify(source, *, expected=None):
    """Check all manifest members without running migration or returning raw project bindings."""
    info, digest = _verify(_path(source), expected)
    return dict(
        status="verified",
        databases=len(info["files"]),
        version=info["version"],
        manifest_sha256=digest,
        private=info["private"],
        vaults=info["vaults"],
    )


def _migrate(db, rel):
    """Operate only on the off-line recovery copy; rebuild derived search indexes."""
    if not NOTES.fullmatch(rel):
        return 0
    dropped = 0
    if policy.exists(db, "cloud_access"):
        dropped = db.execute("DELETE FROM cloud_access").rowcount
    if "private/" not in rel:
        # Keep the existing schema version: older stores use lazy extension tables.
        policy.schema(db)
        evolution._schema(db)
    db.execute("DELETE FROM words")
    db.executemany(
        "INSERT INTO words(rowid,tokens) VALUES(?,?)",
        (
            (i, " ".join(terms(text)))
            for i, text in db.execute(
                "SELECT rowid,text FROM notes WHERE state IN ('shared','limited','private')"
            )
        ),
    )
    return dropped


def recover(source, *, dest=None, expected=None):
    src = _path(source)
    if dest is not None:
        dest = _path(dest)
        _separate(src, dest)
        _require(expected, "supply the reviewed manifest digest")
    info, digest = _verify(src, expected)
    dropped = 0
    with ExitStack() as stack:
        if dest is None:
            stage = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="ahm-rehearsal-")))
        else:
            stage = stack.enter_context(_output(dest))
        for row in info["files"]:
            name = row["path"]
            out = stage / name
            out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with (src / name).open("rb") as original, out.open("xb") as target:
                for chunk in iter(lambda: original.read(1024 * 1024), b""):
                    target.write(chunk)
            _require(_hash(out) == row["sha256"], "source changed during restore")
            with closing(sqlite3.connect(out)) as db:
                db.execute("BEGIN IMMEDIATE")
                dropped += _migrate(db, name)
                db.commit()
                _schema(db, name)
        _bindings(stage, [r["path"] for r in info["files"]])
    return dict(
        status="restored" if dest else "rehearsed",
        databases=len(info["files"]),
        version=__version__,
        manifest_sha256=digest,
        cloud_grants_removed=dropped,
        private=info["private"],
        vaults=info["vaults"],
    )


def main(args):
    _require(not (args.client or args.bound or args.workspace or args.semantic), "local owner only")
    if args.action == "create":
        _require(not args.destination and not args.digest)
        return create(args.bundle, root=args.root, private=args.include_private, vaults=args.vault)
    _require(not (args.root or args.include_private or args.vault))
    _require((args.action == "restore") == bool(args.destination), "restore requires a new destination")
    return recover(args.bundle, dest=args.destination, expected=args.digest)
