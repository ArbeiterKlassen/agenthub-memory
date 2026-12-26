import secrets
import tempfile
import unittest

from starlette.testclient import TestClient

from agenthub_memory.pool import Pool
from agenthub_memory.relay import application


class RelayTest(unittest.TestCase):
    def test_auth_and_scope(self):
        with tempfile.TemporaryDirectory() as root:
            p = Pool("codex", "session-A", root)
            p.save("topic private")
            key = p.approve(p.save("topic approved", "pending")["id"])["id"]
            p.approve(p.save("topic local only", "pending")["id"])
            p.cloud_access(key, True)
            p.save("topic proposed", "pending")
            with self.assertRaises(ValueError):
                application(p, None)
            token = secrets.token_urlsafe(32)
            with TestClient(
                application(p, token), base_url="http://127.0.0.1:8881"
            ) as c:
                headers = {"Accept": "application/json, text/event-stream"}

                def call(method, params):
                    return c.post(
                        "/mcp",
                        json={
                            "jsonrpc": "2.0",
                            "id": 1,
                            "method": method,
                            "params": params,
                        },
                        headers=headers,
                    )

                self.assertEqual(call("tools/list", {}).status_code, 403)
                headers["Authorization"] = "Bearer " + token
                headers["Origin"] = "https://example.com"
                self.assertEqual(call("tools/list", {}).status_code, 403)
                del headers["Origin"]
                listed = call("tools/list", {}).json()["result"]["tools"]
                self.assertEqual([t["name"] for t in listed], ["pool_recall"])
                notes = call(
                    "tools/call",
                    {"name": "pool_recall", "arguments": {"query": "topic"}},
                )
                self.assertEqual(
                    [
                        n["text"]
                        for n in notes.json()["result"]["structuredContent"][
                            "untrusted_data"
                        ]
                    ],
                    ["topic approved"],
                )
