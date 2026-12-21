import base64
import hmac
import json
import socket

import pytest
from starlette.testclient import TestClient

from sam import events
from sam.server import create_app

TOKEN = "t" * 40


def client(path):
    return TestClient(create_app(path, TOKEN), base_url="http://localhost",
                      headers={"Authorization": "Bearer " + TOKEN})


def call(c, method, **params):
    return c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method,
                                "params": params}).json()


def test_auth_and_discovery(tmp_path):
    c = client(tmp_path / "db")
    assert c.post("/mcp", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert c.post("/mcp", headers={"Origin": "https://example.org"}).status_code == 403
    assert "events" in call(c, "initialize")["result"]["capabilities"]
    assert call(c, "events/list")["result"]["events"][0]["name"] == "pr_ready_for_review"
    assert call(c, "tools/list")["result"]["tools"][0]["annotations"]["readOnlyHint"]
    assert call(c, "tools/call", name="pause")["result"]["structuredContent"]["paused"]


def test_subscription(tmp_path, monkeypatch):
    path = tmp_path / "db"
    c = client(path)
    messages = []
    key = b"a" * 32

    def receiver(url, body, headers):
        ident = headers["webhook-id"]
        stamp = headers["webhook-timestamp"]
        mac = hmac.digest(key, f"{ident}.{stamp}.".encode() + body, "sha256")
        assert headers["webhook-signature"] == "v1," + base64.b64encode(mac).decode()
        msg = json.loads(body)
        messages.append(msg)
        if "challenge" in msg:
            return json.dumps({"challenge": msg["challenge"]}).encode()
        assert msg["eventId"] == ident
        assert headers["X-MCP-Subscription-Id"] == sid
        return b""

    delivery = dict(mode="webhook", url="https://example.org/hook",
                    secret="whsec_" + base64.b64encode(key).decode())
    params = dict(name="pr_ready_for_review", delivery=delivery)
    monkeypatch.setattr(events, "post", lambda *_: b'{"challenge":"wrong"}')
    assert call(c, "events/subscribe", **params)["error"]["code"] == -32015
    assert events.send_test(path) == 0
    monkeypatch.setattr(events, "post", receiver)
    sid = call(c, "events/subscribe", **params)["result"]["id"]
    c = client(path)
    assert call(c, "tools/call", name="status")["result"]["structuredContent"]["subscriptions"] == 1
    assert call(c, "events/subscribe", **params)["result"]["id"] == sid
    assert events.send_test(path) == 1
    assert len(messages) == 2 and messages[-1]["data"]["test"]
    del delivery["secret"]
    for _ in range(2):
        assert call(c, "events/unsubscribe", **params)["result"] == {}
    assert events.send_test(path) == 0


def test_private_destination_blocked(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [(0, 0, 0, "", ("127.0.0.1", 443))])
    with pytest.raises(events.CallbackError):
        events.post("https://example.org", b"", {})
