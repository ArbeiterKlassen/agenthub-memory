import concurrent.futures
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from agenthub_memory.pool import Pool
from agenthub_memory.projects import Projects
from agenthub_memory.vault import Vault, inventory


class VaultTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        self.root = home / "library"
        self.path = home / "a" / "same"
        self.other = home / "b" / "same"
        self.sub = self.path / "sub"
        self.sub.mkdir(parents=True)
        self.other.mkdir(parents=True)
        self.projects = Projects(self.root)
        self.id = self.projects.configure(self.path, "样例项目", ["codex", "dsh"])
        self.a = Vault("codex", self.path, self.root, init=True)
        self.note = {"text": "调试步骤", "group": "实验", "tags": ["检查", "构建"], "source": "tests/example.py"}

    def test_isolation(self):
        result = self.a.upload([self.note])["items"][0]
        self.assertEqual(self.a.path.relative_to(self.root).parts[:3], ("environments","codex","projects"))
        nested = Vault("codex", self.sub, self.root)
        self.assertEqual(nested.get(result["id"])["untrusted_data"][0]["text"], self.note["text"])
        for env, path in [("dsh", self.path), ("codex", self.other)]:
            v = Vault(env, path, self.root, init=True)
            self.assertFalse(v.search()["untrusted_data"])
            with self.assertRaises(ValueError):
                v.remove(result["id"], 1)
        for p in (Pool("codex", root=self.root), Pool("chatgpt", root=self.root),
                  self.projects.pool("codex", self.path, "conversation")):
            self.assertFalse(p.recall("调试")["untrusted_data"])
        self.assertNotIn("调试", str(inventory(self.root)))
        self.assertNotIn("检查", str(inventory(self.root)))
        self.assertEqual(sum(r["count"] for r in inventory(self.root)), 1)
        self.assertEqual(len(inventory(self.root)), 3)

    def test_registration(self):
        with self.assertRaises(ValueError):
            Vault("codex", self.other, self.root)
        v = Vault("codex", self.other, self.root, init=True)
        self.assertEqual(v.status()["count"], 0)
        self.assertEqual(len(self.projects.items()), 1)
        for env in ["chatgpt","grok","../codex"]:
            with self.assertRaises(ValueError):
                Vault(env, self.sub, self.root, init=True)
        self.projects.configure(self.path, "样例项目", ["dsh"])
        with self.assertRaises(ValueError):
            self.a.search()
        with self.assertRaises(ValueError):
            self.a.upload([self.note])

    def test_rebind_subproject(self):
        v = Vault("codex", self.sub, self.root)
        self.assertEqual(v.key, self.id)
        child = Vault("codex", self.sub, self.root, init=True)
        self.assertNotEqual(child.key, self.id)
        with self.assertRaises(ValueError):
            v.upload([self.note])
        self.assertEqual(self.a.status()["count"], 0)
        self.projects.configure(self.sub, "child", ["dsh"])
        with self.assertRaises(ValueError):
            child.status()

    def test_crud(self):
        out = self.a.upload([self.note, self.note])
        self.assertEqual(out["inserted"], 1)
        key = out["items"][0]["id"]
        self.assertEqual(self.a.search(query="调试", tag="构建", group="实验")["untrusted_data"][0]["id"], key)
        self.assertEqual(self.a.edit(key, 1, {"group":"验证","tags":["回归"]})["version"], 2)
        self.assertFalse(self.a.search(group="实验")["untrusted_data"])
        self.assertTrue(self.a.search(tag="回归")["untrusted_data"])
        for version in [1, True, 0]:
            with self.assertRaises(ValueError):
                self.a.remove(key, version)
        with self.assertRaises(ValueError):
            self.a.edit(key, 1, {"text":"过期编辑"})
        self.a.remove(key, 2)
        self.assertEqual(self.a.status()["count"], 0)

    def test_import_atomic_and_paged(self):
        for bad in [{"group":"credentials","text":"password=1234"}, {"text":"bad","client":"dsh"},
                    {"text":"ok","tags":["token=abc"]}, {"text":"X"*2001}]:
            with self.assertRaises(ValueError):
                self.a.upload([self.note,bad])
            self.assertEqual(self.a.status()["count"], 0)
        self.a.upload([{"text":str(i)+"内容"*800} for i in range(10)])
        seen = set()
        offset = 0
        while offset is not None:
            result = self.a.search(offset=offset, limit=20)
            seen.update(i["id"] for i in result["untrusted_data"])
            offset = result["next_offset"]
        self.assertEqual(len(seen), 10)

    def test_concurrent(self):
        with concurrent.futures.ThreadPoolExecutor(4) as threads:
            results = list(threads.map(lambda _: self.a.upload([self.note]), range(12)))
        self.assertEqual(sum(x["inserted"] for x in results),1)

    def test_cli(self):
        base = [sys.executable, "-B", "-Xutf8", str(Path(__file__).resolve().parents[1]/"run.py"),
                "--root", str(self.root)]
        def run(*args, body=None):
            return subprocess.run(base+list(args), cwd=self.sub, capture_output=True,
                                  input=json.dumps(body).encode(), timeout=12)
        for args in (["--workspace"],["--client","codex"],["--client","chatgpt","--workspace"],
                     ["--client","codex","--workspace","--bound"]):
            self.assertNotEqual(run(*args,"vault","status").returncode,0)
        args = ["--client","codex","--workspace","vault"]
        self.assertEqual(json.loads(run(*args,"import",body=[self.note]).stdout)["inserted"],1)
        self.assertEqual(json.loads(run(*args,"list").stdout)["untrusted_data"][0]["text"],"调试步骤")
        self.assertNotEqual(run(*args,"remove",body={"id":"*","version":1}).returncode,0)

