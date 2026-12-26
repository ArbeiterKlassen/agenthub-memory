"""Project namespaces keyed by the canonical directory, never selected by MCP input."""

import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from .pool import CLIENTS, Pool, default_root, digest
from .storage import verify_path


class Projects:
    def __init__(self, root=None):
        self.root = Path(root) if root else default_root()
        self.path = self.root / "projects.sqlite3"

    def configure(self, directory, label, clients):
        directory = Path(directory).resolve(strict=True)
        if not directory.is_dir() or directory.parent == directory:
            raise ValueError("choose an existing project directory")
        if not re.fullmatch(r"[\w .-]{1,60}", label) or not label.strip():
            raise ValueError("invalid display name")
        if set(clients) - set(CLIENTS) or "chatgpt" in clients:
            raise ValueError("invalid local client")
        location = os.path.normcase(str(directory))
        key = digest(location)
        verify_path(self.root, self.path)
        self.root.mkdir(exist_ok=True, parents=True, mode=0o700)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS projects (
                       id TEXT PRIMARY KEY, location TEXT UNIQUE,label TEXT, clients TEXT)""")
            db.execute(
                "INSERT OR REPLACE INTO projects VALUES(?,?,?,?)",
                (key, location, label, json.dumps(sorted(set(clients)))),
            )
        return key

    def items(self):
        verify_path(self.root, self.path)
        if not self.path.is_file():
            return []
        with closing(sqlite3.connect(self.path)) as db:
            items = []
            for key, location, label, raw in db.execute(
                "SELECT id,location,label,clients FROM projects ORDER BY label,id"
            ):
                clients = json.loads(raw) if isinstance(raw, str) else None
                # Skipping a corrupt child could grant access via a parent project.
                if (not isinstance(location, str) or not Path(location).is_absolute()
                        or os.path.normcase(os.path.normpath(location)) != location
                        or key != digest(location) or not isinstance(clients, list)
                        or any(c not in CLIENTS or c == "chatgpt" for c in clients)):
                    raise ValueError("invalid project registry; verify its bindings")
                items.append(dict(id=key, location=location, label=label, clients=clients))
            return items

    def find(self, directory):
        locations = {p["location"]: p for p in self.items()}
        directory = Path(directory).resolve(strict=True)
        for folder in [directory, *directory.parents]:
            entry = locations.get(os.path.normcase(str(folder)))
            if entry:
                return entry
        raise ValueError("no registered project for this location")

    def pool(self, client, directory, session=None):
        item = self.find(directory)
        if client not in item["clients"]:
            raise ValueError("client not enabled in this project")
        return ProjectPool(client, self, item["id"], directory, session)

    def owner_pool(self, key):
        if key == "global":
            return Pool("codex", root=self.root)
        record = next((p for p in self.items() if p["id"] == key), None)
        if not record:
            raise ValueError("unknown project")
        p = Pool("codex", root=self.root / "projects" / key)
        p.storage_base = self.root
        p.project_scope = True
        p.enabled_clients = record["clients"]
        p.owner_registry = (self, key)
        return p


class ProjectPool(Pool):
    def __init__(self, client, projects, key, directory, session):
        self.projects = projects
        self.directory = Path(directory).resolve(strict=True)
        self.key = key
        super().__init__(client, session, projects.root / "projects" / key)
        self.storage_base = projects.root
        self.project_scope = True

    def check(self):
        item = self.projects.find(self.directory)
        if self.client not in item["clients"] or item["id"] != self.key:
            raise ValueError("project access has changed")

    def path(self, scope):
        self.check()
        return super().path(scope)

    def recall(self, *args, **kwargs):
        result = super().recall(*args, **kwargs)
        for hit in result["untrusted_data"]:
            if hit["state"] == "shared":
                hit["state"] = "project"
        return result

    @property
    def enabled_clients(self):
        self.check()
        return self.projects.find(self.directory)["clients"]

    def approve(self, key, audience=None, *, expected_token=None):
        self.check()
        return super().approve(key, audience, expected_token=expected_token)

    def export_lesson(self, key):
        self.check()
        return super().export_lesson(key)
