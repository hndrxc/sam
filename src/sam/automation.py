"""Persistent dispatch policy for the private README playground."""
import asyncio
import re
import time
from contextlib import closing

from . import codex
from .supervisor import active, database
from .worker import REPO, run

TURN_LIMIT = 6
DAY = 86400


def configure(path, enabled):
    with closing(database(path)) as db, db:
        db.execute("UPDATE automation SET enabled=?", (enabled,))


def policy(db):
    enabled, reason, retry = db.execute("SELECT enabled,reason,retry FROM automation").fetchone()
    count, oldest = db.execute("SELECT count(*),min(started) FROM turns WHERE started>?",
                               (int(time.time()) - DAY,)).fetchone()
    if count >= TURN_LIMIT:
        reason, retry = "Rolling Codex turn limit", oldest + DAY
    return {"enabled": bool(enabled), "hold": reason, "retry_at": retry,
            "turns_24h": count, "limit_24h": TURN_LIMIT}


def hold(db, message, seconds=300):
    with db:
        db.execute("UPDATE automation SET reason=?,retry=?", (message, int(time.time()) + seconds))


def allowed(db):
    p = policy(db)
    return not p["retry_at"] or p["retry_at"] <= time.time()


def reserve(db, claim):
    with db:
        db.execute("BEGIN IMMEDIATE")
        if not allowed(db) or db.execute("SELECT paused FROM queue").fetchone()[0]:
            raise codex.AllowanceError("Dispatch paused or turn limit reached")
        db.execute("INSERT INTO turns VALUES(?,?)", (claim, int(time.time())))
        db.execute("UPDATE automation SET reason=NULL,retry=NULL")


def scope(issues):
    for issue in issues:
        if (issue.get("owner") != REPO.split("/")[0]
                or not re.search(r"\breadme\b", issue["title"], re.I)):
            issue.update(eligible=False, reason="Autonomy requires an owner-authored README issue")


def before_claim(path, issues):
    with closing(database(path)) as db:
        if not policy(db)["enabled"]:
            return True
        scope(issues)
        done = {r[0] for r in db.execute("""SELECT c.number FROM claims c JOIN runs r
                ON r.claim_id=c.id WHERE c.repo=? AND r.state IN ('merged','approved','skipped')""",
                                        (REPO,))}
        if not allowed(db) or db.execute("SELECT paused FROM queue").fetchone()[0]:
            return False
        if active(db):
            return True
        if not any(i["eligible"] and i["number"] not in done for i in issues):
            with db:
                db.execute("UPDATE automation SET reason=NULL,retry=NULL")
            return True
        try:
            asyncio.run(codex.preflight(path.resolve().parent))
        except (RuntimeError, OSError, TimeoutError) as exc:
            hold(db, "Codex preflight: " + type(exc).__name__)
            return False
        with db:
            db.execute("UPDATE automation SET reason=NULL,retry=NULL")
        return True


def dispatch(path):
    with closing(database(path)) as db:
        claim = active(db)
        if not claim or claim["repo"] != REPO or not policy(db)["enabled"]:
            return
        if db.execute("SELECT paused OR error IS NOT NULL FROM queue").fetchone()[0]:
            return
        row = db.execute("SELECT state,pr FROM runs WHERE claim_id=?", (claim["id"],)).fetchone()
        if row and (row["pr"] or row["state"] not in ("validated", "pushed", "waiting_usage")):
            return
        if not allowed(db):
            return
        try:
            if not row or row["state"] == "waiting_usage":
                run(path, claim["number"], automatic=True)
            if policy(db)["enabled"] and not db.execute("SELECT paused FROM queue").fetchone()[0]:
                run(path, claim["number"], publish=True, automatic=True)
                with db:
                    db.execute("UPDATE automation SET reason=NULL,retry=NULL")
        except codex.AllowanceError:
            hold(db, "Waiting for included Codex usage")
        except Exception as exc:
            with db:
                db.execute("UPDATE runs SET state='blocked' WHERE claim_id=? AND state IN ('preparing','writing')",
                           (claim["id"],))
            hold(db, "Dispatch stopped: " + type(exc).__name__)


def recover(path):
    # These stages have no resumable signed result. Never repeat a model turn on restart.
    with closing(database(path)) as db, db:
        db.execute("UPDATE runs SET state='blocked' WHERE state IN ('preparing','writing','revising')")
