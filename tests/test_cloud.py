import json
import secrets
import socket
import tempfile
import threading
import time
import unittest
from http.client import HTTPConnection
from pathlib import Path

import uvicorn

from agenthub_memory.pool import Pool
from agenthub_memory.projects import Projects
from agenthub_memory.relay import application
from agenthub_memory.review import change


class CloudTest(unittest.TestCase):
    def test_revoke_on_change(self):
        with tempfile.TemporaryDirectory() as root:
            local = Pool("agy", root=root)
            remote = Pool("chatgpt", root=root)
            key = local.save("local test", "pending")["id"]
            with self.assertRaises(ValueError):
                local.cloud_access(key, True)
            local.approve(key)
            self.assertFalse(remote.recall("local")["untrusted_data"])
            local.cloud_access(key, True)
            self.assertTrue(remote.recall("local")["untrusted_data"])
            local.cloud_access(key, False)
            self.assertFalse(remote.recall("local")["untrusted_data"])
            local.cloud_access(key, True)
            revised = change(local, "revise", key, "shared", "local revised")
            self.assertFalse(remote.recall("local")["untrusted_data"])
            local.cloud_access(revised["id"], True)
            local.forget(revised["id"], "shared")
            self.assertFalse(remote.recall("local")["untrusted_data"])
            pr = Projects(root)
            pr.configure(Path(root), "test", ["codex"])
            bound = pr.pool("codex", root)
            with self.assertRaises(ValueError):
                bound.cloud_access(key, True)

    def test_live_loopback(self):
        with tempfile.TemporaryDirectory() as root, socket.socket() as sock:
            p = Pool("codex", "thread-A", root)
            p.save("topic private")
            p.approve(p.save("topic local", "pending")["id"])
            key = p.approve(p.save("topic remote", "pending")["id"])["id"]
            p.cloud_access(key, True)
            secret = secrets.token_urlsafe(32)
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            app = application(p, secret)
            conf = uvicorn.Config(
                app,
                host="127.0.0.1",
                port=port,
                log_level="error",
                access_log=False,
                proxy_headers=False,
            )
            srv = uvicorn.Server(conf)
            worker = threading.Thread(
                target=srv.run, kwargs={"sockets": [sock]}, daemon=True
            )
            worker.start()
            try:
                for _ in range(100):
                    if srv.started:
                        break
                    time.sleep(0.04)
                self.assertTrue(srv.started)

                def call(token):
                    conn = HTTPConnection("127.0.0.1", port, timeout=5)
                    try:
                        conn.request(
                            "POST",
                            "/mcp",
                            json.dumps(
                                {
                                    "jsonrpc": "2.0",
                                    "id": 1,
                                    "method": "tools/call",
                                    "params": {
                                        "name": "pool_recall",
                                        "arguments": {"query": "topic"},
                                    },
                                }
                            ),
                            {
                                "Authorization": "Bearer " + token,
                                "Content-Type": "application/json",
                                "Accept": "application/json, text/event-stream",
                            },
                        )
                        res = conn.getresponse()
                        return res.status, res.read()
                    finally:
                        conn.close()

                self.assertEqual(call("invalid")[0], 403)
                status, raw = call(secret)
                self.assertEqual(status, 200)
                self.assertEqual(
                    [
                        v["id"]
                        for v in json.loads(raw)["result"]["structuredContent"][
                            "untrusted_data"
                        ]
                    ],
                    [key],
                )
                p.cloud_access(key, False)
                self.assertFalse(
                    json.loads(call(secret)[1])["result"]["structuredContent"][
                        "untrusted_data"
                    ]
                )
            finally:
                srv.should_exit = True
                worker.join(timeout=4)
                self.assertFalse(worker.is_alive())
