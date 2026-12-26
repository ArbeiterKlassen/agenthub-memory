"""Disposable capability checks. No home lookup, account, network or actual host required."""

import asyncio
from pathlib import Path
import sys
import tempfile

from . import __version__
from .policy import LOCAL
from .pool import CLIENTS, Pool
from .projects import Projects
from .vault import Vault


def _require(condition):
    if not condition:
        raise RuntimeError("unexpected result")


def _denied(action):
    try:
        action()
    except ValueError:
        return
    raise RuntimeError("expected denial")


def _ids(result):
    return sorted(item["id"] for item in result["untrusted_data"])


def _probe(root, report):
    # Each scope holds the same search term. Exact returned IDs catch extra hits
    # as well as a lost binding accidentally falling back to an empty store.
    owner = Pool("codex", root=root)
    shared = owner.save("canary global", "pending")["id"]
    Pool("dsh", root=root).save("canary global", "pending")
    owner.approve(shared)
    owner.save("canary pending", "pending")
    restricted = owner.approve(owner.save("canary limited", "pending")["id"], ["dsh"])["id"]
    receiver = Pool("chatgpt", root=root)
    _require(not _ids(receiver.recall("canary")))
    owner.cloud_access(shared, True)
    projects = Projects(root)
    paper = root / "paper"
    other = paper / "nested"
    other.mkdir(parents=True)
    projects.configure(paper, "paper", LOCAL)
    projects.configure(other, "nested", LOCAL)
    publisher = projects.pool("codex", paper)
    project = publisher.approve(publisher.save("canary project", "pending")["id"])["id"]
    project_thread = projects.pool("codex", paper, "same-thread")
    project_thread.save("canary nested session")
    _denied(lambda: publisher.cloud_access(project, True))
    _denied(lambda: publisher.recall("canary", cloud=True))
    for client in LOCAL:
        row = report[client]
        try:
            row["step"] = "global"
            local = Pool(client, root=root)
            expected = sorted([shared, restricted] if client == "dsh" else [shared])
            records = local.recall("canary")
            _require(_ids(records) == expected)
            item = next(hit for hit in records["untrusted_data"] if hit["id"] == shared)
            _require(item["origin"] == "codex" and item["sources"] == ["codex", "dsh"])
            _denied(lambda local=local: local.save("canary unbound"))
            row["step"] = "conversation"
            conversation = Pool(client, "same-thread", root)
            private = conversation.save("canary session")["id"]
            _require(_ids(conversation.recall("canary")) == sorted(expected + [private]))
            _require(_ids(conversation.recall("canary", shared_only=True)) == expected)
            _require(_ids(Pool(client, "other-thread", root).recall("canary")) == expected)
            row["step"] = "project"
            scoped = projects.pool(client, paper)
            hits = scoped.recall("canary")
            _require(_ids(hits) == [project] and hits["untrusted_data"][0]["state"] == "project")
            _require(not _ids(projects.pool(client, other).recall("canary")))
            row["step"] = "vault"
            vault = Vault(client, paper, root, init=True)
            _require(not _ids(vault.search()))
            note = vault.upload([{"text": "canary vault", "source": "synthetic"}])["items"][0]
            _require(_ids(vault.search("canary")) == [note["id"]])
            _require(not _ids(Vault(client, other, root).search("canary")))
            _require(_ids(scoped.recall("canary")) == [project])
            _require(_ids(local.recall("canary")) == expected)
            row["step"] = "project_revocation"
            try:
                projects.configure(paper, "paper", [])
                _denied(lambda scoped=scoped: scoped.recall("canary"))
                _denied(lambda vault=vault: vault.search())
            finally:
                projects.configure(paper, "paper", LOCAL)
            row.update(engine="pass", step="complete", checks=[
                "global_visibility", "local_sources", "bound_session", "shared_export",
                "project_scope", "vault_isolation", "live_project_revocation"])
        except Exception as exc:
            row.update(engine="fail", error=type(exc).__name__)

    cloud = report["chatgpt"]
    cloud["step"] = "cloud_scope"
    _require(_ids(receiver.recall("canary")) == [shared])
    _denied(lambda: receiver.save("canary cloud", "pending"))
    _denied(lambda: receiver.listing("pending"))
    _denied(lambda: projects.pool("chatgpt", paper))
    _denied(lambda: Vault("chatgpt", paper, root))
    owner.cloud_access(shared, False)
    _require(not _ids(receiver.recall("canary")))
    cloud.update(engine="pass", step="complete", checks=[
        "explicit_grant", "no_pending", "no_write", "no_project", "no_vault", "revocation"])
    owner.cloud_access(shared, True)
    return shared, restricted


async def _handshakes(root, report, shared, restricted):
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    async def probe(name):
        row = report[name]
        params = StdioServerParameters(
            command=sys.executable, cwd=Path(__file__).resolve().parents[1],
            args=["-B", "-X", "utf8", "-m", "agenthub_memory", "--root", str(root),
                  "--client", name, "serve"], env={})
        try:
            async with asyncio.timeout(30):
                async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
                    await session.initialize()
                    tools = sorted(t.name for t in (await session.list_tools()).tools)
                    expected = ["pool_recall"] if name == "chatgpt" else ["pool_propose", "pool_recall"]
                    _require(tools == expected)
                    data = await session.call_tool("pool_recall", {"query": "canary"})
                    ids = sorted([shared, restricted] if name == "dsh" else [shared])
                    _require(not data.is_error and not data.structured_content["private_bound"])
                    _require(_ids(data.structured_content) == ids)
                    row.update(stdio="pass", tools=tools)
        except Exception as exc:
            row.update(stdio="fail", stdio_error=type(exc).__name__)

    for start in range(0, len(CLIENTS), 3):
        await asyncio.gather(*(probe(name) for name in CLIENTS[start:start + 3]))


def diagnose(*, stdio=False):
    rows = {name: {"engine": "not_run", "stdio": "not_run", "host": "unverified",
                   "policy": "global_grants_only" if name == "chatgpt" else "local_scoped"}
            for name in CLIENTS}
    output = {"schema": "agenthub-memory/doctor/1", "version": __version__, "scope": "temporary_synthetic",
              "ok": False, "clients": rows}
    try:
        with tempfile.TemporaryDirectory(prefix="ahm-doctor-") as work:
            root = Path(work)
            keys = _probe(root, rows)
            if stdio:
                asyncio.run(_handshakes(root, rows, *keys))
        output["ok"] = all(r["engine"] == "pass" and (not stdio or r["stdio"] == "pass")
                           for r in rows.values())
    except Exception as exc:
        # Exceptions can contain absolute file names, row contents or subprocess arguments.
        output["error"] = type(exc).__name__
        if isinstance(exc, ModuleNotFoundError) and (exc.name or "").split(".")[0] == "mcp":
            output["hint"] = "Run doctor --stdio with the MCP server interpreter (mcp==2.2.0)."
    return output
