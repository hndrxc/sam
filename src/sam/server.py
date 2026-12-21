"""Stateless Streamable HTTP subset with OpenAI's MCP Events extension."""
import hmac
import json
import time
from contextlib import closing

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .events import EMPTY, EVENT, CallbackError, connect, subscription

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
STATUS = {"name": "status", "description": "Read Sam's local connectivity test status.",
          "inputSchema": EMPTY, "annotations": {"readOnlyHint": True, "openWorldHint": False}}


def dispatch(path, method, params):
    if method == "initialize":
        version = params.get("protocolVersion")
        return {"protocolVersion": version if version in VERSIONS else VERSIONS[0],
                "capabilities": {"tools": {}, "events": {}},
                "serverInfo": {"name": "sam", "version": "0.1.0"}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [STATUS]}
    if method == "events/list":
        return {"events": [EVENT]}
    if method in ("events/subscribe", "events/unsubscribe"):
        with closing(connect(path)) as db, db:
            return subscription(db, params, remove=method == "events/unsubscribe")
    if method == "tools/call":
        if params["name"] != "status" or params.get("arguments", {}) != {}:
            raise ValueError
        with closing(connect(path)) as db:
            count, = db.execute("SELECT COUNT(*) FROM subscriptions WHERE expires>?",
                                (time.time(),)).fetchone()
        state = {"online": True, "mode": "local-test", "dispatch_enabled": False,
                 "active_issue": None, "subscriptions": count}
        return {"content": [{"type": "text", "text": json.dumps(state)}],
                "structuredContent": state}
    raise NotImplementedError


def create_app(path, token):
    if len(token) < 32:
        raise ValueError("Local token too short")

    async def rpc(request):
        if "origin" in request.headers:
            return Response(status_code=403)
        if not hmac.compare_digest(request.headers.get("authorization", "").encode(),
                                   f"Bearer {token}".encode()):
            return Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})
        envelope = {"jsonrpc": "2.0", "id": None}

        def error(code, message, **extra):
            return JSONResponse({**envelope, "error": {"code": code, "message": message, **extra}})

        try:
            msg = await request.json()
        except ValueError:
            return error(-32700, "Parse error")
        if (not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0"
                or not isinstance(msg.get("method"), str)):
            return error(-32600, "Invalid request")
        if "id" not in msg:
            return Response(status_code=202)
        envelope["id"] = msg["id"]
        params = msg.get("params", {})
        if not isinstance(params, dict):
            return error(-32602, "Invalid params")
        try:
            result = await run_in_threadpool(dispatch, path, msg["method"], params)
        except NotImplementedError:
            return error(-32601, "Method not found")
        except (KeyError, TypeError, ValueError):
            return error(-32602, "Invalid params")
        except CallbackError:
            return error(-32015, "CallbackEndpointError", data={"reason": "challenge_failed"})
        return JSONResponse({**envelope, "result": result})

    app = Starlette(routes=[Route("/mcp", rpc, methods=["POST"])])
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    return app
