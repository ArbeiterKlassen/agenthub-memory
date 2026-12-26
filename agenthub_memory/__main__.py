import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

from .pool import CLIENTS, Pool, read_lesson

BINDINGS = {"codex": "CODEX_THREAD_ID", "claude": "CLAUDE_CODE_SESSION_ID"}


def dsh_request(root, request):
    """Trusted adapter passes the envelope on stdin. Never dispatch owner commands."""
    if set(request) != {"session", "op", "args"}:
        raise ValueError("invalid request")
    op, args = request["op"], request["args"]
    pool = Pool("dsh", request["session"], root)
    if op == "recall" and set(args) in ({"query"}, {"query", "limit"}):
        return pool.recall(**args)
    if op == "propose" and set(args) == {"text"}:
        return pool.save(args["text"], "pending")
    if op == "remember" and set(args) == {"text"}:
        return pool.save(args["text"])
    if op == "forget" and set(args) == {"key"}:
        return pool.forget(args["key"])
    raise ValueError("invalid request")


def main():
    p = argparse.ArgumentParser(description="AgentHub Memory local operator")
    from . import __version__
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--root", type=Path, help="override storage directory for testing")
    p.add_argument("--client", choices=CLIENTS)
    p.add_argument(
        "--semantic", action="store_true", help="use local hybrid retrieval for recall or serve"
    )
    p.add_argument("--retrieval-config", type=Path, help="ranking policy TOML for --semantic")
    p.add_argument("--grounded", action="store_true", help="withhold conflicting or insufficient local recall")
    p.add_argument("--evidence-config", type=Path, help="evidence selection TOML, requires --grounded")
    p.add_argument("--history", action="store_true", help="age-neutral lookup over the local archive")
    p.add_argument("--history-config", type=Path, help="history TOML, requires --history")
    p.add_argument("--lexicon", type=Path, help="local multilingual concept TOML")
    p.add_argument(
        "--workspace",
        action="store_true",
        help="use the current registered project only",
    )
    p.add_argument(
        "--bound",
        action="store_true",
        help="only for one-conversation processes with a host ID",
    )
    sub = p.add_subparsers(dest="op", required=True)
    doctor = sub.add_parser("doctor", help="test all seven client labels using only synthetic stores")
    doctor.add_argument("--stdio", action="store_true", help="also check unbound MCP tools in subprocesses")
    sub.add_parser("serve").add_argument("--readonly", action="store_true")
    sub.add_parser("relay").add_argument("--port", type=int, default=8764)
    sub.add_parser("dsh-bridge")
    grant = sub.add_parser("configure-project")
    grant.add_argument("location", type=Path)
    grant.add_argument("label")
    grant.add_argument(
        "clients", nargs="*", help="allowed local clients; omit to revoke all"
    )
    sub.add_parser("panel")
    snapshot = sub.add_parser("snapshot", help="owner-only backup, offline rehearsal or restore to a new directory")
    snapshot.add_argument("action", choices=("create", "rehearse", "restore"))
    snapshot.add_argument("bundle", type=Path)
    snapshot.add_argument("--include-private", action="store_true", help="include local conversation stores")
    snapshot.add_argument("--vault", action="append", default=[], help="include one local environment's project vaults")
    snapshot.add_argument("--destination", type=Path, help="restore only, new offline directory")
    snapshot.add_argument("--digest", help="verified SHA-256 of manifest, required for restore")
    sub.add_parser("owner", help="local review via UTF-8 JSON on stdin",
                   description="Owner only. op: spaces, list, events, history, resolve, adjudicate, preview or transfer. "
                   "No automatic publication or cloud permissions.")
    vault = sub.add_parser("vault", help="environment-local project memory, JSON via stdin",
        description="Local environment / current project only. Run init from the project root once.",
        epilog="""Provide UTF-8 JSON on stdin. put: {text,group?,tags?,source?};
        import: array of up to 100 such records; search: {query?,group?,tag?,offset?,limit?};
        get: {id}; edit: {id,version,changes}; remove: {id,version}.
        init, status, list and serve require no payload. --readonly applies only to serve.""")
    vault.add_argument("action", choices=["init", "status", "list", "put", "import", "search",
                                           "get", "edit", "remove", "serve"])
    vault.add_argument("--readonly", action="store_true")
    sub.add_parser("propose-lesson", help="read project lesson JSON from stdin, owner review required")
    for op in ("allow-cloud", "deny-cloud"):
        sub.add_parser(op).add_argument("key")
    for name in ("recall", "export"):
        q = sub.add_parser(name)
        q.add_argument("query")
        q.add_argument("--limit", type=int, default=5)
    for name in ("remember", "propose"):
        sub.add_parser(name).add_argument("text", help="use - for stdin")
    sub.add_parser("lesson").add_argument("path", type=Path)
    sub.add_parser("export-lesson").add_argument("key")
    excerpt = sub.add_parser("codex-note")
    excerpt.add_argument("name")
    excerpt.add_argument("start", type=int)
    excerpt.add_argument("end", type=int)
    sub.add_parser("approve").add_argument("key")
    for name in ("list", "forget"):
        q = sub.add_parser(name)
        q.add_argument("scope", choices=("shared", "pending", "private"))
        if name == "forget":
            q.add_argument("key")
        else:
            q.add_argument("--offset", type=int, default=0)
    a = p.parse_args()
    if a.history_config and not a.history:
        p.error("--history-config requires --history")
    if (a.history or a.lexicon) and (a.op not in ("recall", "serve") or a.client == "chatgpt"):
        p.error("--history and --lexicon support local recall and serve only")
    evidence = None
    if a.evidence_config and not a.grounded:
        p.error("--evidence-config requires --grounded")
    if a.grounded:
        if a.op not in ("recall", "serve") or a.client == "chatgpt":
            p.error("--grounded supports local recall and serve only")
        from .grounding import EvidencePolicy
        evidence = EvidencePolicy.load(a.evidence_config)
    if a.retrieval_config is not None and not a.semantic:
        p.error("--retrieval-config requires --semantic")
    if a.op == "snapshot":
        from .snapshot import main as snapshot_main
        try:
            return snapshot_main(a)
        except (KeyError, TypeError, RecursionError, OverflowError) as exc:
            raise ValueError("invalid snapshot metadata") from exc
    if a.op == "owner":
        if a.client or a.workspace or a.bound or a.semantic:
            p.error("owner cannot run in a client or conversation context")
        from .owner import dispatch
        from .projects import Projects
        payload = sys.stdin.buffer.read(8193)
        if not 1 <= len(payload) <= 8192:
            p.error("expected a UTF-8 JSON object up to 8192 bytes")
        try:
            return dispatch(Projects(a.root), json.loads(payload.decode("utf-8")))
        except (ValueError, KeyError, TypeError, RecursionError, OverflowError) as exc:
            raise ValueError("review request rejected; check scope, revision and fields") from exc
    if a.op == "doctor":
        if a.client or a.root or a.workspace or a.bound or a.semantic:
            p.error("doctor only accepts --stdio; stores and client labels are isolated")
        from .doctor import diagnose
        report = diagnose(stdio=a.stdio)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if not report["ok"]:
            sys.exit(1)
        return
    if a.client == "chatgpt" and (
        a.op not in ("recall", "serve", "export", "relay")
        or a.bound
        or a.semantic
        or a.workspace
    ):
        p.error("ChatGPT only has access to explicitly allowed global records")
    if a.semantic and a.op not in ("recall", "serve"):
        p.error("--semantic is only supported with recall or serve")
    if a.op == "vault":
        from .vault_api import main as vault_main
        return vault_main(a)
    a.client = a.client or "codex"
    if a.workspace and a.op in ("relay", "dsh-bridge", "configure-project", "panel"):
        p.error("this command does not accept a project binding")
    if a.op == "configure-project":
        from .projects import Projects

        return {"project": Projects(a.root).configure(a.location, a.label, a.clients)}
    if a.op == "panel":
        from .panel import run_panel

        return run_panel(a.root)
    if a.op == "dsh-bridge":
        return dsh_request(a.root, json.loads(sys.stdin.buffer.read(16385)))
    session = None
    if a.bound:
        session = os.environ.get(BINDINGS.get(a.client, "AHM_HOST_SESSION"))
        if not session:
            p.error("missing host binding, no fallback allowed")
    if a.workspace:
        from .projects import Projects

        pool = Projects(a.root).pool(a.client, Path.cwd(), session)
    else:
        pool = Pool(a.client, session, a.root)
    if a.op == "propose-lesson":
        from .lessons import propose
        if not a.workspace:
            p.error("propose-lesson requires --workspace")
        return propose(pool, json.loads(sys.stdin.buffer.read(8193)))
    if a.op in ("allow-cloud", "deny-cloud"):
        return pool.cloud_access(a.key, a.op == "allow-cloud")
    hybrid = None
    if a.semantic:
        from .ranking import RetrievalPolicy
        from .semantic import Hybrid

        hybrid = Hybrid(pool, RetrievalPolicy.load(a.retrieval_config))
    if a.history:
        from .history import History, HistoryPolicy
        hybrid = History(pool, hybrid, policy=HistoryPolicy.load(a.history_config))
    if a.lexicon:
        from .multilingual import Lexicon, Multilingual
        hybrid = Multilingual(pool, Lexicon.load(a.lexicon), engine=hybrid)
    if a.op == "recall" and evidence is not None:
        from .grounding import select
        return select(pool, (hybrid or pool).recall, a.query, a.limit, settings=evidence,
                      matcher=getattr(hybrid, "supported", None))
    if a.op == "recall" and hybrid is not None:
        return hybrid.recall(a.query, a.limit)
    if a.op == "codex-note":
        from .pool import codex_excerpt

        if not a.bound or a.client != "codex":
            p.error("requires a bound local Codex conversation")
        return pool.save(codex_excerpt(a.name, a.start, a.end))
    if a.op == "export-lesson":
        print(pool.export_lesson(a.key), end="")
        return None
    if a.op == "relay":
        from .relay import run

        return run(pool, a.port)
    if a.op == "serve":
        from .server import make_server

        make_server(pool, a.readonly, hybrid=hybrid, evidence=evidence).run(transport="stdio")
    elif a.op == "list":
        return pool.listing(a.scope, a.offset)
    elif a.op == "approve":
        return pool.approve(a.key)
    elif a.op == "forget":
        return pool.forget(a.key, a.scope)
    elif a.op in ("recall", "export"):
        return pool.recall(a.query, a.limit, shared_only=a.op == "export")
    elif a.op == "lesson":
        if not a.bound:
            p.error("import requires a bound conversation")
        return pool.save(**read_lesson(a.path))
    else:
        body = sys.stdin.read(4096) if a.text == "-" else a.text
        return pool.save(body, "private" if a.op == "remember" else "pending")


if __name__ == "__main__":
    try:
        result = main()
        if result is not None:
            print(json.dumps(result, ensure_ascii=False, indent=2))
    except (ValueError, OSError, TypeError, KeyError, sqlite3.Error) as exc:
        sys.exit(
            str(exc)
            if type(exc) is ValueError
            else "Request failed: " + type(exc).__name__
        )
