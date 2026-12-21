"""Manage only Sam's recorded playground PRs. Review decisions never merge."""
import json
import re
import time
from contextlib import closing
from datetime import UTC, datetime

from .ci import CHECK
from .events import CallbackError, deliver
from .supervisor import database
from .worker import REPO, command

OWNER = REPO.split("/")[0]


def api(endpoint):
    return json.loads(command(None, "gh", "api", f"repos/{REPO}/{endpoint}"))


def decision(comment, head):
    if comment["user"]["login"] != OWNER or comment.get("performed_via_github_app"):
        return None
    match = re.fullmatch(r"/sam (approve|skip|changes) ([0-9a-f]{12,40})(?:\s+(.+))?",
                         comment["body"].strip(), re.S)
    if not match or not head.startswith(match[2]):
        return None
    if (match[1] == "changes") != bool(match[3]):
        return None
    return match[1], match[3] or ""


def green(checks, head):
    runs = checks["check_runs"]
    return (len(runs) == checks["total_count"]
            and any(r["name"] == CHECK and r["app"]["slug"] == "github-actions" for r in runs)
            and all(r["head_sha"] == head and r["status"] == "completed"
                    and r["conclusion"] == "success" for r in runs))


def matches(pr, row):
    return (pr["head"]["sha"] == row["head"] and pr["head"]["ref"] == row["branch"]
            and pr["head"]["repo"] and pr["head"]["repo"]["full_name"] == REPO
            and pr["base"]["ref"] == "main" and pr["user"]["login"] == OWNER)


def state(db, row, value):
    with db:
        db.execute("UPDATE runs SET state=? WHERE claim_id=? AND head=? AND state=?",
                   (value, row["claim_id"], row["head"], row["state"]))


def ready(db, row, number):
    head = row["head"]
    event_id = f"evt_{REPO.replace('/', '_')}_{number}_{head}"
    message = (f"PR #{number} is ready for review. {row['pr']} "
               f"Commit {head}. SSH signature verified. {CHECK} passed.")
    event = {"eventId": event_id, "name": "pr_ready_for_review", "cursor": None,
             "timestamp": datetime.now(UTC).isoformat(),
             "data": {"test": False, "message": message}}
    with db:
        updated = db.execute("UPDATE runs SET state='ready' WHERE claim_id=? AND head=? AND state=?",
                             (row["claim_id"], head, row["state"]))
        if updated.rowcount:
            db.execute("INSERT OR IGNORE INTO alerts VALUES(?,?,?,?)",
                       (event_id, row["claim_id"], head, json.dumps(event)))


def flush(db, row):
    pending = db.execute("""SELECT a.id,a.payload,s.id,s.url,s.key FROM alerts a
        JOIN subscriptions s ON s.id LIKE 'sub!_%' ESCAPE '!' AND s.expires>?
        LEFT JOIN deliveries d ON d.event=a.id AND d.subscriber=s.id
        WHERE a.claim_id=? AND a.head=? AND d.event IS NULL""",
                         (time.time(), row["claim_id"], row["head"])).fetchall()
    for ident, payload, sid, url, key in pending:
        try:
            deliver(sid, url, key, json.loads(payload))
        except CallbackError:
            continue
        with db:
            db.execute("INSERT OR IGNORE INTO deliveries VALUES(?,?)", (ident, sid))


def process(db, row):
    number = int(row["pr"].rsplit("/", 1)[1])
    endpoint = f"pulls/{number}"
    pr = api(endpoint)
    if pr["state"] == "closed":
        state(db, row, "merged" if pr["merged_at"] else "skipped")
        return
    if not matches(pr, row):
        state(db, row, "unexpected_head")
        return
    if row["state"] == "approved":
        return
    head = row["head"]
    commit = api(f"commits/{head}")
    if (not commit["commit"]["verification"]["verified"]
            or any((commit[k] or {}).get("login") != OWNER for k in ("author", "committer"))):
        state(db, row, "waiting_signature")
        return
    checks = api(f"commits/{head}/check-runs?per_page=100")
    passed = green(checks, head)
    comments = json.loads(command(None, "gh", "api", "--paginate", "--slurp",
                                 f"repos/{REPO}/issues/{number}/comments?per_page=100"))
    for comment in (c for page in comments for c in page):
        choice = decision(comment, head)
        if not choice or db.execute("SELECT 1 FROM decisions WHERE id=?", (comment["id"],)).fetchone():
            continue
        latest = api(endpoint)
        if not matches(latest, row) or latest["state"] != "open":
            return
        action, body = choice
        if action == "approve" and (latest["draft"] or not passed):
            continue
        with db:
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute("UPDATE runs SET state=? WHERE claim_id=? AND head=? AND state=?",
                                 ({"approve": "approved", "skip": "skipped", "changes": "changes_requested"}[action],
                                  row["claim_id"], head, row["state"]))
            if not changed.rowcount:
                return
            db.execute("INSERT INTO decisions VALUES(?,?,?,?,?)",
                       (comment["id"], row["claim_id"], head, action, body))
        return
    if not passed:
        state(db, row, "waiting_ci")
        return
    latest = api(endpoint)
    if not matches(latest, row) or latest["state"] != "open":
        return
    if latest["draft"]:
        command(None, "gh", "pr", "ready", str(number), "-R", REPO)
        latest = api(endpoint)
        if latest["draft"] or latest["state"] != "open" or not matches(latest, row):
            return
        if not green(api(f"commits/{head}/check-runs?per_page=100"), head):
            state(db, row, "waiting_ci")
            return
    ready(db, row, number)
    flush(db, row)


def sync(path):
    with closing(database(path)) as db:
        if db.execute("SELECT paused FROM queue").fetchone()[0]:
            return
        rows = db.execute("""SELECT r.*,c.number,c.released FROM runs r JOIN claims c ON c.id=r.claim_id
            WHERE c.repo=? AND r.pr IS NOT NULL AND r.state NOT IN ('merged','skipped','blocked','revising')
            AND (c.released IS NULL OR r.state IN ('approved','draft','ready'))""", (REPO,)).fetchall()
        for row in rows:
            if row["released"] is not None:
                pr = api("pulls/" + row["pr"].rsplit("/", 1)[1])
                if pr["state"] == "closed":
                    state(db, row, "merged" if pr["merged_at"] else "skipped")
            elif row["state"] == "changes_requested":
                from .worker import revise
                revise(path, db, row)
            else:
                process(db, row)
