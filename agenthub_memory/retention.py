"""Local recovery points. Rotation archives verified snapshots and never deletes them."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import policy, snapshot
from .storage import verify_path

MARKER = ".agenthub-retention"
FORMAT = "agenthub-memory/retention/1"
POINT = re.compile(r"([0-9]{20})-([a-f0-9]{64})")
AREAS = ("active", "archive")
NS = 1_000_000_000


@dataclass(frozen=True)
class Schedule:
    """Operational choices, independent of the snapshot's authorization scope."""

    interval: int = 86400
    keep: int = 7
    timeout: int = 60
    min_free_mib: int = 0

    def __post_init__(self):
        if any(type(n) is not int or n <= 0 for n in (self.interval, self.keep, self.timeout)):
            raise ValueError("interval, keep and timeout must be positive integers")
        if self.timeout > snapshot.MAX_TIMEOUT:
            raise ValueError(f"timeout exceeds {snapshot.MAX_TIMEOUT} seconds")
        if type(self.min_free_mib) is not int or self.min_free_mib < 0:
            raise ValueError("free space threshold must be a non-negative integer")


def _safe(p: Path) -> Path:
    p = Path(p).expanduser().absolute()
    if ".." in p.parts:
        raise ValueError("choose a direct path")
    verify_path(Path(p.anchor), p)
    return p


def _check(condition, reason="invalid retention store"):
    if not condition:
        raise ValueError(reason)


@contextmanager
def _exclusive(marker: Path):
    """Reuse the permanent marker inode. OS locks release even on abnormal exit."""
    _check(_safe(marker).is_file() and 0 < marker.stat().st_size <= 4096)
    with marker.open("r+b") as handle:
        _check(os.path.samestat(marker.stat(), os.fstat(handle.fileno())))
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("retention store busy or lock unavailable") from exc
        yield handle.read(4097)


@dataclass(frozen=True)
class Point:
    directory: Path
    created_ns: int
    digest: str

    @classmethod
    def parse(cls, path):
        match = POINT.fullmatch(path.name)
        _check(match and _safe(path).is_dir(), "unexpected recovery point")
        return cls(path, int(match[1]), match[2])

    def summary(self):
        return dict(
            id=self.directory.name,
            area=self.directory.parent.name,
            created_unix=self.created_ns // NS,
            manifest_sha256=self.digest,
        )

    def verify(self, *, rehearse=False):
        _safe(self.directory)
        method = snapshot.recover if rehearse else snapshot.verify
        return {**self.summary(), **method(self.directory, expected=self.digest)}

    def archive(self, target: Path):
        """Refuse extra entries, even if they are irrelevant to SQLite recovery."""
        self.verify()
        manifest = self.directory / "manifest.json"
        data = json.loads(manifest.read_bytes())
        allowed = {manifest}
        for row in data["files"]:
            entry = self.directory / row["path"]
            allowed.add(entry)
            allowed.update(p for p in entry.parents if p.is_relative_to(self.directory))
        todo = [self.directory]
        while todo:
            for child in todo.pop().iterdir():
                _check(_safe(child) in allowed, "unexpected file inside recovery point")
                if child.is_dir():
                    todo.append(child)
        dest = _safe(target / self.directory.name)
        _check(not dest.exists(), "archive destination already exists")
        self.directory.rename(dest)


class Repository:
    def __init__(self, store):
        self.store = _safe(Path(store))

    def _init(self, scope):
        if self.store.exists():
            return
        self.store.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self.store.parent, prefix=".ahm-init-") as temp:
            path = Path(temp) / "new"
            path.mkdir(mode=0o700)
            for area in AREAS:
                (path / area).mkdir(mode=0o700)
            (path / MARKER).write_text(json.dumps(scope), encoding="utf-8")
            _check(not self.store.exists(), "concurrent initialization")
            path.rename(self.store)

    @contextmanager
    def _locked(self, scope=None):
        with _exclusive(self.store / MARKER) as raw:
            marker = json.loads(raw, object_pairs_hook=snapshot._unique)
            _check(isinstance(marker, dict) and marker.get("format") == FORMAT)
            _check(scope is None or marker == scope, "source or selection changed; choose another store")
            for area in AREAS:
                _check(_safe(self.store / area).is_dir())
            yield

    def _points(self, area):
        return sorted(
            (Point.parse(p) for p in (self.store / area).iterdir()),
            key=lambda p: p.created_ns,
            reverse=True,
        )

    def inventory(self):
        """Return names and time only. Explicit verify/rehearse checks the content."""
        with self._locked():
            return [point.summary() for area in AREAS for point in self._points(area)]

    def check(self, point_id, *, rehearse=False):
        _check(POINT.fullmatch(point_id), "invalid point id")
        with self._locked():
            paths = [self.store / area / point_id for area in AREAS]
            matches = [p for p in paths if _safe(p).exists()]
            _check(len(matches) == 1, "unknown or ambiguous point id")
            return Point.parse(matches[0]).verify(rehearse=rehearse)

    def run(self, schedule=Schedule(), *, root=None, private=False, vaults=(), force=False, dry_run=False):
        _check(all(type(flag) is bool for flag in (force, dry_run, private)), "invalid option")
        sources = snapshot.source_roots(root, private=private)
        roots = [path for path in sources if path is not None]
        for source in roots:
            _check(
                not (source.is_relative_to(self.store) or self.store.is_relative_to(source)),
                "choose a store separate from the memory root",
            )
        _check(sources[0].is_dir(), "missing memory root")
        selected = sorted(set(vaults))
        _check(all(v in policy.LOCAL for v in selected), "invalid selection")
        identity = json.dumps([os.path.normcase(str(p)) for p in roots]).encode()
        scope = dict(
            format=FORMAT, source=hashlib.sha256(identity).hexdigest(), private=private, vaults=selected
        )
        if dry_run and not self.store.exists():
            return dict(status="planned", archive=[], new_store=True)
        self._init(scope)
        with self._locked(scope):
            current = self._points("active")
            now = time.time_ns()
            if current:
                elapsed = now - current[0].created_ns
                _check(elapsed >= 0, "system time precedes latest recovery point")
                if not force and elapsed < schedule.interval * NS:
                    return dict(status="not_due", next_in=schedule.interval - elapsed // NS)
            retiring = current[schedule.keep - 1 :]
            if dry_run:
                return dict(status="planned", archive=[p.directory.name for p in retiring], new_store=False)

            info = self._publish(schedule, root, private, selected, now, sources)
            # A failed archive must never roll back a validated new point.
            try:
                for old in retiring:
                    old.archive(self.store / "archive")
            except (OSError, sqlite3.Error, ValueError, RecursionError, OverflowError) as exc:
                raise RuntimeError(
                    f"created {info['id']}; archive incomplete, inspect active points"
                ) from exc
            return dict(archived=len(retiring), **info)

    def _publish(self, schedule, root, private, selected, now, sources):
        _check(
            shutil.disk_usage(self.store).free >= schedule.min_free_mib * 1024**2,
            "below configured minimum free space",
        )
        with tempfile.TemporaryDirectory(dir=self.store, prefix=".ahm-stage-") as temp:
            stage = Path(temp) / "snapshot"
            info = snapshot.create(
                stage,
                root=root,
                private=private,
                vaults=selected,
                timeout=schedule.timeout,
                expected_sources=sources,
            )
            digest = info["manifest_sha256"]
            snapshot.recover(stage, expected=digest)
            stamp = time.time_ns()
            _check(stamp >= now, "system time moved backwards")
            point_id = f"{stamp:020d}-{digest}"
            dest = _safe(self.store / "active" / point_id)
            _check(not dest.exists(), "recovery point collision")
            stage.rename(dest)
        return dict(id=point_id, **info)


def _parser():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--store", type=Path, required=True, help="dedicated local backup directory")
    parser.add_argument("--root", type=Path, help="override source root for run/watch")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("list", help="list points without hash verification")
    for action in ("verify", "rehearse"):
        actions.add_parser(action).add_argument("point")
    defaults = Schedule()
    for action in ("run", "watch"):
        cmd = actions.add_parser(action, allow_abbrev=False)
        cmd.add_argument("--interval", type=int, default=defaults.interval, help="seconds between runs")
        cmd.add_argument("--keep", type=int, default=defaults.keep, help="points to keep active")
        cmd.add_argument("--timeout", type=int, default=defaults.timeout, help="seconds per snapshot")
        cmd.add_argument("--min-free-mib", type=int, default=defaults.min_free_mib)
        cmd.add_argument("--include-private", action="store_true")
        cmd.add_argument("--vault", action="append", default=[], choices=policy.LOCAL)
        if action == "run":
            cmd.add_argument("--force", action="store_true")
            cmd.add_argument("--dry-run", action="store_true")
    return parser


def main(argv=None):
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        repo = Repository(args.store)
        if args.action in ("run", "watch"):
            schedule = Schedule(args.interval, args.keep, args.timeout, args.min_free_mib)
            while True:
                result = repo.run(
                    schedule,
                    root=args.root,
                    private=args.include_private,
                    vaults=args.vault,
                    force=getattr(args, "force", False),
                    dry_run=getattr(args, "dry_run", False),
                )
                print(json.dumps(result), flush=True)
                if args.action != "watch":
                    return 0
                time.sleep(result.get("next_in", schedule.interval))
        if args.root is not None:
            parser.error("--root applies only to run/watch")
        if args.action == "list":
            print(json.dumps(repo.inventory()))
        else:
            print(json.dumps(repo.check(args.point, rehearse=args.action == "rehearse")))
        return 0
    except KeyboardInterrupt:
        return 130
    except (ValueError, OSError, sqlite3.Error, RecursionError, RuntimeError, OverflowError) as exc:
        # Never echo storage paths or parse errors containing memory text.
        message = str(exc) if type(exc) in (ValueError, RuntimeError) else type(exc).__name__
        print(json.dumps(dict(status="failed", error=message)), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
