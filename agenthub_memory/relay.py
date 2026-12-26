"""Loopback transport for a separately authenticated connector. Never auto-started."""

import hmac
import os

from .server import make_server


def application(pool, token):
    if (
        not token
        or not token.isascii()
        or len(token) < 32
        or any(c.isspace() for c in token)
    ):
        raise ValueError(
            "AGENTHUB_RELAY_TOKEN must be a random token of at least 32 ASCII characters"
        )
    expected = ("Bearer " + token).encode("ascii")
    app = make_server(pool, readonly=True, cloud=True).streamable_http_app(
        stateless_http=True, json_response=True, max_request_body_size=16384
    )

    async def gate(scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope["headers"])
            if (
                b"origin" in headers
                or scope["method"] != "POST"
                or not hmac.compare_digest(headers.get(b"authorization", b""), expected)
            ):
                await send(
                    {"type": "http.response.start", "status": 403, "headers": []}
                )
                return await send({"type": "http.response.body", "body": b""})
        return await app(scope, receive, send)

    return gate


def run(pool, port):
    import uvicorn

    app = application(pool, os.environ.get("AGENTHUB_RELAY_TOKEN"))
    uvicorn.run(app, host="127.0.0.1", port=port, proxy_headers=False, access_log=False)
