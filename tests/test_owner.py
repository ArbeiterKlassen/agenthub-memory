"""Only the explicit operator console can approve records or enable cloud access."""
import http.client
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from agenthub_memory.doctor import diagnose
from agenthub_memory.owner import dispatch
from agenthub_memory.panel import server
from agenthub_memory.pool import Pool
from agenthub_memory.projects import Projects


class Operator(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.projects = Projects(self.root)
        self.pool = Pool("codex", root=self.root)
        self.key = self.pool.save("测试记录：仅本地", "pending")["id"]
        self.query = dict(op="list", space="global", state="pending")
        self.token = dispatch(self.projects, self.query)["items"][0]["token"]

    def cli(self, body, *args):
        path = Path(__file__).resolve().parents[1] / "run.py"
        return subprocess.run([sys.executable, "-B", "-X", "utf8", str(path),
                               "--root", str(self.root), *args, "owner"],
                              input=body, capture_output=True, timeout=10)

    def test_owner_cli_rejects_client_and_mutation(self):
        body = json.dumps(self.query).encode()
        self.assertEqual(json.loads(self.cli(body).stdout)["items"][0]["id"], self.key)
        mutation = dict(self.query, id=self.key, token=self.token, op="approve")
        for raw, flags in ((body, ["--client", "codex"]), (body, ["--workspace"]),
                           (body, ["--client", "chatgpt"]), (b" " * 8193, []),
                           (json.dumps(mutation).encode(), []), (b"[]", [])):
            with self.subTest(flags=flags, size=len(raw)):
                result = self.cli(raw, *flags)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn(self.key.encode(), result.stdout + result.stderr)
        self.assertFalse(self.pool.listing("shared"))

    def test_owner_cli_cannot_grant(self):
        self.pool.approve(self.key)
        item = dispatch(self.projects, dict(self.query, state="shared"))["items"][0]
        grant = dict(op="allow-cloud", state="shared", space="global", id=self.key, token=item["token"])
        self.assertNotEqual(self.cli(json.dumps(grant).encode()).returncode, 0)
        self.assertFalse(Pool("chatgpt", root=self.root).recall("测试记录")["untrusted_data"])

    def test_http_origin_token_size_and_concurrent_edit(self):
        srv, link = server(self.root)
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        origin, secret = link.split("/#")
        headers = {"Authorization": "Bearer " + secret, "Origin": origin, "Content-Type": "application/json"}
        payload = json.dumps(dict(self.query, op="approve", token=self.token, id=self.key)).encode()

        def status(data, **updates):
            conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=4)
            try:
                conn.request("POST", "/api", body=data, headers={**headers, **updates})
                response = conn.getresponse()
                self.assertNotIn(secret.encode(), response.read())
                return response.status
            finally:
                conn.close()

        self.assertEqual(status(payload, Origin="https://invalid.example"), 403)
        self.assertEqual(status(payload, Authorization="Bearer invalid"), 403)
        self.assertEqual(status(b"x" * 8193), 413)
        self.assertEqual(status(b"[]"), 409)
        self.assertEqual(status(json.dumps(self.query).encode()), 200)
        dispatch(self.projects, dict(self.query, op="expiry", days=2, token=self.token,
                                     id=self.key), console=True)
        self.assertEqual(status(payload), 409)
        self.assertFalse(self.pool.listing("shared"))

    def test_missing_dependency_message_is_actionable(self):
        with patch("agenthub_memory.doctor._probe", side_effect=ModuleNotFoundError(name="mcp")):
            report = diagnose(stdio=True)
        self.assertFalse(report["ok"])
        self.assertIn("mcp==2.2.0", report["hint"])
