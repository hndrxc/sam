"""Single-owner test subscriptions for OpenAI MCP Events."""
import base64
import hashlib
import hmac
import ipaddress
import json
import secrets
import socket
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime
from urllib.parse import urlsplit

import urllib3

EMPTY = {"type": "object", "properties": {}, "additionalProperties": False}
EVENT = {
    "name": "pr_ready_for_review",
    "description": "Sam PR ready after signed commit and CI checks. Simulations have test=true.",
    "delivery": ["webhook"],
    "inputSchema": EMPTY,
    "payloadSchema": {
        **EMPTY,
        "properties": {"test": {"type": "boolean"}, "message": {"type": "string"}},
        "required": ["test", "message"],
    },
}


CLAIM = {
    **EVENT, "name": "issue_claimed",
    "description": "Sam reserved an eligible issue. Includes the current claim on subscription.",
    "payloadSchema": {**EMPTY, "required": ["repository", "number", "url"],
                      "properties": {"repository": {"type": "string"},
                                     "number": {"type": "integer"}, "url": {"type": "string"}}},
}


class CallbackError(Exception):
    pass


def post(url, body, headers):
    target = urlsplit(url)
    host = target.hostname
    if (target.scheme != "https" or not host or target.port not in (None, 443)
            or target.username is not None or target.fragment or "%" in host):
        raise ValueError
    # Resolve once and pin the connection to a checked address, keeping TLS SNI.
    addresses = [ipaddress.ip_address(row[4][0]) for row in
                 socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]
    if not addresses or any(not ip.is_global or ip.is_multicast or ip.is_reserved
                            for ip in addresses):
        raise CallbackError
    path = (target.path or "/") + ("?" + target.query if target.query else "")
    with urllib3.HTTPSConnectionPool(str(addresses[0]), 443, server_hostname=host,
                                     assert_hostname=host, timeout=8) as pool:
        response = pool.urlopen("POST", path, body=body, headers={**headers, "Host": host},
                                retries=False, redirect=False, preload_content=False)
        with response:
            if not 200 <= response.status < 300:
                raise CallbackError
            return response.read(8192)


def deliver(sub_id, url, key, message):
    body = json.dumps(message, separators=(",", ":")).encode()
    ident = message.get("eventId") or "msg_" + secrets.token_hex(16)
    now = str(int(time.time()))
    signature = hmac.digest(key, f"{ident}.{now}.".encode() + body, "sha256")
    headers = {
        "Content-Type": "application/json",
        "webhook-id": ident,
        "webhook-timestamp": now,
        "webhook-signature": "v1," + base64.b64encode(signature).decode(),
        "X-MCP-Subscription-Id": sub_id,
    }
    try:
        return post(url, body, headers)
    except (OSError, urllib3.exceptions.HTTPError) as exc:
        raise CallbackError from exc


def subscription(db, params, remove=False):
    delivery = params["delivery"]
    url = delivery["url"]
    if (params["name"] not in (EVENT["name"], CLAIM["name"]) or params.get("arguments", {}) != {}
            or delivery["mode"] != "webhook" or not isinstance(url, str)):
        raise ValueError
    # Preserve the IDs of existing PR subscriptions.
    ident = "sub_" + hashlib.sha256(url.encode()).hexdigest()
    if params["name"] == CLAIM["name"]:
        ident = "issue:" + ident
    if remove:
        db.execute("DELETE FROM subscriptions WHERE id=?", (ident,))
        return {}
    secret = delivery["secret"]
    if not isinstance(secret, str) or not secret.startswith("whsec_"):
        raise ValueError
    key = base64.b64decode(secret[6:], validate=True)
    if not 24 <= len(key) <= 64:
        raise ValueError
    now = int(time.time())
    row = db.execute("SELECT verified FROM subscriptions WHERE id=? AND key=?",
                     (ident, key)).fetchone()
    verified = row[0] if row else 0
    if verified < now - 300:
        challenge = secrets.token_urlsafe(32)
        reply = deliver(ident, url, key, {"type": "verification", "challenge": challenge})
        try:
            echo = json.loads(reply)["challenge"]
            if not hmac.compare_digest(challenge, echo):
                raise CallbackError
        except (KeyError, ValueError, TypeError) as exc:
            raise CallbackError from exc
        verified = now
    expires = now + 86400
    db.execute("INSERT OR REPLACE INTO subscriptions VALUES (?,?,?,?,?)",
               (ident, url, key, verified, expires))
    return {"id": ident, "refreshBefore": datetime.fromtimestamp(expires, UTC).isoformat(),
            "cursor": None, "truncated": False}


def connect(path):
    db = sqlite3.connect(path)
    db.execute("""CREATE TABLE IF NOT EXISTS subscriptions (
        id TEXT PRIMARY KEY, url TEXT, key BLOB, verified INTEGER, expires INTEGER)""")
    return db


def send_test(path):
    event = {"eventId": "evt_" + secrets.token_hex(16), "name": EVENT["name"],
             "timestamp": datetime.now(UTC).isoformat(), "cursor": None,
             "data": {"test": True, "message": "Sam test only. Simulated PR #42 is ready for review."}}
    with closing(connect(path)) as db:
        rows = db.execute("SELECT id,url,key FROM subscriptions WHERE expires>? AND id NOT LIKE 'issue:%'",
                          (time.time(),)).fetchall()
    for row in rows:
        deliver(*row, event)
    return len(rows)
