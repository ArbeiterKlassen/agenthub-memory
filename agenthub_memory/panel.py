"""Local owner console. No project paths, private data or bearer secrets in URLs sent to the server."""

import hmac
import json
import secrets
import sqlite3
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .projects import Projects
from .owner import dispatch

ASSETS = {
    "/": ("index.html", "text/html"),
    "/ui.js": ("ui.js", "text/javascript"),
    "/ui.css": ("ui.css", "text/css"),
}


def server(root=None):
    projects = Projects(root)
    token = secrets.token_urlsafe(32)

    class Handler(BaseHTTPRequestHandler):
        timeout = 8
        def log_message(self, *args):
            pass

        def respond(self, status, obj, kind="application/json"):
            data = (
                obj
                if isinstance(obj, bytes)
                else json.dumps(obj, ensure_ascii=False).encode()
            )
            self.send_response(status)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; connect-src 'self'; style-src 'self'; script-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
            )
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.headers.get("Host") != host or self.path not in ASSETS:
                return self.respond(404, {})
            name, kind = ASSETS[self.path]
            return self.respond(
                200, (Path(__file__).parent / "web" / name).read_bytes(), kind
            )

        def do_POST(self):
            if not (
                self.path == "/api"
                and self.headers.get("Host") == host
                and self.headers.get("Origin") == "http://" + host
                and self.headers.get_content_type() == "application/json"
                and hmac.compare_digest(
                    self.headers.get("Authorization", "").encode(),
                    ("Bearer " + token).encode(),
                )
            ):
                return self.respond(403, {})
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 1 <= length <= 8192:
                    return self.respond(413, {})
                raw = self.rfile.read(length)
                if len(raw) != length:
                    return self.respond(400, {})
                data = json.loads(raw.decode("utf-8"))
                result = dispatch(projects, data, console=True)
                if data["op"] in ("list", "events"):
                    result = dict(result, tunnel=tunnel_status(projects.root))
                return self.respond(200, result)
            except (KeyError, ValueError, TypeError, sqlite3.Error, RecursionError, OverflowError):
                return self.respond(
                    409, {"error": "记录可能已更新、重复或含有敏感字段，请刷新核对。"}
                )

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    host = f"127.0.0.1:{srv.server_port}"
    return srv, "http://" + host + "/#" + token


def tunnel_status(root):
    import time
    try:
        with (root / "tunnel-status.json").open(encoding="utf-8") as src:
            item = json.loads(src.read(1024))
        if 0 <= time.time() - item["at"] < max(90, item.get("retry", 0) + 10):
            return item["status"]
        return "stale"
    except (OSError, KeyError, ValueError, TypeError):
        return "unknown"


def run_panel(root):
    with _panel_context(root) as srv:
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass


def _panel_context(root):
    srv, link = server(root)
    if not webbrowser.open(link, new=2):
        srv.server_close()
        raise ValueError("cannot open local browser")
    return srv
