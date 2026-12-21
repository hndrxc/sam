"""Transactional single-slot queue. Polling never executes issue content."""
import asyncio
import json
import time
import sqlite3
from contextlib import closing
from datetime import UTC, datetime

import httpx

from .events import CallbackError, connect, deliver
from .github import app_client, read_config, snapshot


def database(path):
    db = connect(path)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS queue (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1), repo TEXT,
            paused INTEGER DEFAULT 0, override INTEGER, issues TEXT DEFAULT '[]',
            checked INTEGER, error TEXT);
        INSERT OR IGNORE INTO queue(singleton) VALUES (1);
        CREATE TABLE IF NOT EXISTS claims (
            id INTEGER PRIMARY KEY, repo TEXT, number INTEGER,
            created INTEGER, released INTEGER);
        CREATE UNIQUE INDEX IF NOT EXISTS one_active ON claims((1)) WHERE released IS NULL;
        CREATE TABLE IF NOT EXISTS runs (
            claim_id INTEGER PRIMARY KEY, branch TEXT, state TEXT, issue TEXT,
            thread TEXT, base TEXT, head TEXT, expected BLOB, pr TEXT);
        CREATE TABLE IF NOT EXISTS receipts (
            claim_id INTEGER, subscriber TEXT, PRIMARY KEY(claim_id, subscriber));
        CREATE TABLE IF NOT EXISTS decisions (
            id INTEGER PRIMARY KEY, claim_id INTEGER, head TEXT, action TEXT, body TEXT);
        CREATE TABLE IF NOT EXISTS alerts (
            id TEXT PRIMARY KEY, claim_id INTEGER, head TEXT, payload TEXT);
        CREATE TABLE IF NOT EXISTS deliveries (
            event TEXT, subscriber TEXT, PRIMARY KEY(event,subscriber));
        CREATE TABLE IF NOT EXISTS automation (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1), enabled INTEGER DEFAULT 0,
            reason TEXT, retry INTEGER);
        INSERT OR IGNORE INTO automation(singleton) VALUES (1);
        CREATE TABLE IF NOT EXISTS turns (claim_id INTEGER, started INTEGER);
    """)
    return db


def active(db):
    return db.execute("SELECT * FROM claims WHERE released IS NULL").fetchone()


def control(path, name, args):
    with closing(database(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM queue").fetchone()
        issues = json.loads(row["issues"])
        claim = active(db)
        number = claim["number"] if claim else None
        run = db.execute("SELECT state, branch, head, pr FROM runs WHERE claim_id=?",
                         (claim["id"],)).fetchone() if claim else None
        if name == "set_next_issue":
            if set(args) != {"number"} or type(args["number"]) is not int:
                raise ValueError
            if not any(i["eligible"] and i["number"] == args["number"] != number for i in issues):
                raise ValueError
            db.execute("UPDATE queue SET override=?", (args["number"],))
        elif args:
            raise ValueError
        elif name in ("pause", "resume"):
            db.execute("UPDATE queue SET paused=?", (name == "pause",))
        elif name != "status":
            raise ValueError
        row = db.execute("SELECT * FROM queue").fetchone()
        count, = db.execute("SELECT COUNT(*) FROM subscriptions WHERE expires>?", (time.time(),)).fetchone()
        from .automation import policy
        settings = policy(db)
        return {"online": True, "mode": "github-review" if row["repo"] else "local-test",
                "dispatch_enabled": settings["enabled"] and not row["paused"] and not settings["hold"]
                                    and not row["error"] and bool(row["repo"]),
                "automation": settings, "worker": dict(run) if run else None,
                "paused": bool(row["paused"]), "repository": row["repo"],
                "active_issue": next((i for i in issues if i["number"] == number), None),
                "next_issue": row["override"], "last_poll": row["checked"], "error": row["error"],
                "queue": [i for i in issues if i["number"] != number], "subscriptions": count}


def reconcile(path, repo, issues, claim_allowed=True):
    now = int(time.time())
    with closing(database(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM queue").fetchone()
        done = {r[0] for r in db.execute("""SELECT c.number FROM claims c JOIN runs r
                ON c.id=r.claim_id WHERE c.repo=? AND r.state IN ('approved','skipped','merged')""", (repo,))}
        issues = [i for i in issues if i["number"] not in done]
        eligible = [i["number"] for i in issues if i["eligible"]]
        override = row["override"] if row["repo"] == repo and row["override"] in eligible else None
        claim = active(db)
        if claim and (claim["repo"] != repo or claim["number"] not in eligible):
            db.execute("UPDATE claims SET released=? WHERE id=?", (now, claim["id"]))
            claim = None
        if not claim and eligible and not row["paused"] and claim_allowed:
            db.execute("INSERT INTO claims(repo,number,created) VALUES(?,?,?)",
                       (repo, override or eligible[0], now))
            override = None
        db.execute("UPDATE queue SET repo=?, issues=?, checked=?, error=NULL, override=?",
                   (repo, json.dumps(issues), now, override))


def notify(path):
    with closing(database(path)) as db:
        claim = active(db)
        if not claim:
            return
        rows = db.execute("""SELECT id,url,key FROM subscriptions WHERE expires>?
            AND id LIKE 'issue:%' AND id NOT IN
            (SELECT subscriber FROM receipts WHERE claim_id=?)""",
                          (time.time(), claim["id"])).fetchall()
        for sid, url, key in rows:
            number = claim["number"]
            repo = claim["repo"]
            event = {"eventId": f"evt_claim_{repo.replace('/', '_')}_{claim['id']}",
                     "timestamp": datetime.fromtimestamp(claim["created"], UTC).isoformat(),
                     "name": "issue_claimed", "cursor": None,
                     "data": {"repository": repo, "number": number,
                              "url": f"https://github.com/{repo}/issues/{number}"}}
            try:
                deliver(sid, url, key, event)
            except CallbackError:
                continue
            with db:
                db.execute("INSERT OR IGNORE INTO receipts VALUES(?,?)", (claim["id"], sid))


def poll(path):
    try:
        config = read_config(path)
        from .automation import REPO, before_claim, dispatch
        if config["repo"] != REPO:
            raise ValueError("Wrong playground")
        with app_client(config) as api:
            issues = snapshot(api)
        from .review import sync
        sync(path)
        reconcile(path, config["repo"], issues, before_claim(path, issues))
        notify(path)
        dispatch(path)
    except FileNotFoundError:
        error = "GitHub App not configured"
    except httpx.HTTPStatusError as exc:
        error = f"GitHub HTTP {exc.response.status_code} at {exc.request.url.path}"
    except Exception as exc:
        error = type(exc).__name__
    else:
        return
    with closing(database(path)) as db, db:
        db.execute("UPDATE queue SET error=?", (error,))


async def monitor(path):
    from .automation import recover
    await asyncio.to_thread(recover, path)
    while True:
        await asyncio.to_thread(poll, path)
        await asyncio.sleep(60)
