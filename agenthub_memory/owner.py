"""Local owner actions shared by the console and explicit operator CLI."""
from .lessons import propose
from .review import change, review


def dispatch(projects, data, *, console=False):
    from .evolution import events, resolve, transfer

    if not isinstance(data, dict):
        raise ValueError("expected an object")
    op = data["op"]
    if op == "spaces":
        return [{"id": "global", "label": "全局共享"}] + [
            {"id": v["id"], "label": v["label"] + " · " + v["id"][:6]}
            for v in projects.items()
        ]
    if op == "vault_inventory" and console:
        from .vault import inventory
        return inventory(projects.root)
    space = data["space"]
    pool = projects.owner_pool(space)
    if op == "adjudicate" and not console:
        from .grounding import adjudicate
        return adjudicate(pool, data["keep"], data["keep_token"], data["retire"], data["retire_token"])
    if op == "list" and data["state"] == "lifecycle":
        from .lifecycle import inspect
        return inspect(pool, data.get("offset", 0), data.get("query", ""), data.get("category", "all"))
    if console and op == "recheck" and data["state"] == "shared":
        from .lifecycle import recheck
        return recheck(pool, data["id"], data["token"], data.get("confirmed"))
    if op == "list":
        return review(pool, data["state"], data.get("offset", 0), data.get("query", ""))
    if op == "events":
        return events(pool, data.get("offset", 0))
    if op == "lesson" and space != "global" and console:
        return propose(pool, data["fields"])
    if op in ("resolve", "preview", "transfer", "approve", "access", "expiry",
              "remove", "revise", "history", "allow-cloud", "deny-cloud"):
        token = data["token"]
        if not isinstance(token, str) or len(token) != 64:
            raise ValueError("refresh the record before continuing")
        if op == "resolve":
            return resolve(pool, data["id"], token, data["current"],
                           data["current_token"], data["action"])
        if op in ("preview", "transfer"):
            commit = data["preview"] if op == "transfer" else False
            if op == "transfer" and (not isinstance(commit, str) or not commit):
                raise ValueError("preview required")
            return transfer(projects, space, data["target"], data["id"], token,
                            data["fields"], commit=commit)
        if console or op == "history":
            return change(pool, op, data["id"], data["state"], data.get("text"),
                          clients=data.get("clients"), days=data.get("days"),
                          expected_token=token)
    raise ValueError("unknown owner action")
