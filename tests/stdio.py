"""Real stdio handshakes in separate subprocesses. No network or real memories."""

import asyncio
import sys
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agenthub_memory.pool import CLIENTS, Pool

BASE = Path(__file__).resolve().parents[1]


@asynccontextmanager
async def client(root, host, thread=None, *, grounded=False, config=None):
    args = ["-B", "-X", "utf8", str(BASE / "run.py"), "--root", root, "--client", host]
    if thread:
        args.append("--bound")
    if grounded:
        args.append("--grounded")
    if config:
        args.extend(["--evidence-config", str(config)])
    args.append("serve")
    if host == "chatgpt":
        args.append("--readonly")
    cfg = StdioServerParameters(
        command=sys.executable,
        args=args,
        env={"CODEX_THREAD_ID": thread} if thread else {},
    )
    async with stdio_client(cfg) as (r, w), ClientSession(r, w) as c:
        await c.initialize()
        yield c


async def rpc(c, name, **kw):
    r = await c.call_tool("pool_" + name, kw)
    assert not r.is_error, "tool call failed"
    return r.structured_content


async def main(root):
    async with client(root, "codex", "thread-A") as c:
        await rpc(c, "remember", text="汉宁 private")
        key = (await rpc(c, "propose", text="汉宁 public"))["id"]
        assert len((await rpc(c, "recall", query="汉宁"))["untrusted_data"]) == 1
    owner = Pool("codex", root=root)
    assert not owner.recall("汉宁")["untrusted_data"]
    owner.approve(key)
    async with client(root, "chatgpt") as c:
        assert not (await rpc(c, "recall", query="汉宁"))["untrusted_data"]
    owner.cloud_access(key, True)

    async def check(host):
        async with client(root, host) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            assert names == (
                {"pool_recall"}
                if host == "chatgpt"
                else {"pool_recall", "pool_propose"}
            )
            assert [
                x["id"]
                for x in (await rpc(c, "recall", query="汉宁"))["untrusted_data"]
            ] == [key]
            assert (await c.call_tool("pool_remember", {"text": "no"})).is_error
            forged = await c.call_tool(
                "pool_recall", {"query": "汉宁", "session": "thread-A"}
            )
            assert forged.is_error or not forged.structured_content["private_bound"]
            print(host, "OK")

    for i in range(0, len(CLIENTS), 3):
        await asyncio.gather(*(check(h) for h in CLIENTS[i : i + 3]))
    for session, n in [("thread-A", 2), ("thread-B", 1)]:
        async with client(root, "codex", session) as c:
            assert len((await rpc(c, "recall", query="汉宁"))["untrusted_data"]) == n
    async with client(root, "codex", "thread-C", grounded=True) as c:
        await rpc(c, "remember", text="导游须持证上岗。")
        hit = await rpc(c, "recall", query="导游")
        assert hit["evidence_status"] == "candidate" and hit["private_bound"]
        missing = await rpc(c, "recall", query="导游有多少人")
        assert (
            missing["evidence_status"] == "insufficient"
            and not missing["untrusted_data"]
        )
    async with client(root, "codex", "thread-D", grounded=True) as c:
        hidden = await rpc(c, "recall", query="导游")
        assert hidden["evidence_status"] == "empty" and not hidden["untrusted_data"]
    config = Path(root) / "test-evidence.toml"
    config.write_text("[evidence]\nexplain=true\n", encoding="utf-8")
    async with client(root, "codex", "thread-E", grounded=True, config=config) as c:
        await rpc(c, "remember", text="预算暂定 75 元，待确认")
        hit = await rpc(c, "recall", query="预算是多少")
        assert hit["evidence_reasons"] == ["unconfirmed"] and not hit["untrusted_data"]
        await rpc(c, "remember", text="腕表功耗=5mW")
        await rpc(c, "remember", text="腕表功耗=5MW")
        pair = await rpc(c, "recall", query="腕表功耗", limit=1)
        assert pair["evidence_status"] == "conflict" and not pair["untrusted_data"]
    print(
        "stdio cross-client, private isolation, grounded recall, restart and tool boundaries OK"
    )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root:
        asyncio.run(main(root))
