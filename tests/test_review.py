from contextlib import closing
import json

import pytest

from sam import review, worker
from sam.supervisor import database, reconcile, control
from sam.events import CallbackError

HEAD = "a" * 40
REPO = worker.REPO


def comment(action, sha=HEAD, owner="hndrxc"):
    return {"user": {"login": owner}, "body": f"/sam {action} {sha[:12]}", "id": 42}


def test_owner_decisions():
    assert review.decision(comment("approve"), HEAD) == ("approve", "")
    assert review.decision(comment("approve", "b" * 40), HEAD) is None
    assert review.decision(comment("approve", owner="other"), HEAD) is None
    assert review.decision(comment("changes"), HEAD) is None
    assert review.decision(comment("approve", "aaaa"), HEAD) is None


@pytest.fixture
def setup(tmp_path, monkeypatch):
    path = tmp_path / "db"
    reconcile(path, REPO, [{"number": 3, "eligible": True}])
    with closing(database(path)) as db, db:
        db.execute("INSERT INTO runs(claim_id,branch,state,head,pr) VALUES(1,'agent/issue-3','draft',?,?)",
                   (HEAD, f"https://github.com/{REPO}/pull/4"))
        db.execute("INSERT INTO subscriptions VALUES('sub_test','url',?,0,9999999999)", (b"key",))
    owner = {"login": "hndrxc"}
    pr = {"state": "open", "user": owner, "head": {"sha": HEAD, "ref": "agent/issue-3",
          "repo": {"full_name": REPO}}, "base": {"ref": "main"}, "draft": True}
    checks = {"total_count": 1, "check_runs": [{"name": "Sam README", "app": {"slug": "github-actions"},
              "head_sha": HEAD, "status": "completed", "conclusion": "success"}]}
    commit = {"commit": {"verification": {"verified": True}}, "author": owner, "committer": owner}
    responses = {"pulls/4": pr, f"commits/{HEAD}": commit, f"commits/{HEAD}/check-runs?per_page=100": checks}
    comments, sent = [], []

    def command(cwd, *args):
        if "ready" in args:
            pr["draft"] = False
        else:
            return json.dumps([comments])

    monkeypatch.setattr(review, "api", responses.__getitem__)
    monkeypatch.setattr(review, "command", command)
    monkeypatch.setattr(review, "deliver", lambda *args: sent.append(args[-1]))
    return path, pr, checks, comments, sent


def test_ci_rerun_and_repeated_approval(setup):
    path, pr, checks, comments, sent = setup
    checks["check_runs"][0]["head_sha"] = "b" * 40
    review.sync(path)
    assert pr["draft"] and not sent
    checks["check_runs"][0]["head_sha"] = HEAD
    review.sync(path)
    review.sync(path)
    assert len(sent) == 1 and not pr["draft"] and not sent[0]["data"]["test"]
    comments.append(comment("approve"))
    review.sync(path)
    review.sync(path)
    with closing(database(path)) as db:
        assert db.execute("SELECT count(*) FROM decisions").fetchone()[0] == 1
    reconcile(path, REPO, [{"number": 3, "eligible": True}, {"number": 5, "eligible": True}])
    assert control(path, "status", {})["active_issue"]["number"] == 5


def test_retry_and_close(setup, monkeypatch):
    path, pr, checks, comments, sent = setup
    def flaky(*args):
        sent.append(args[-1])
        if len(sent) == 1:
            raise CallbackError
    monkeypatch.setattr(review, "deliver", flaky)
    for _ in range(3):
        review.sync(path)
    assert len(sent) == 2 and sent[0] == sent[1]
    pr.update(state="closed", merged_at=None)
    review.sync(path)
    assert control(path, "status", {})["worker"]["state"] == "skipped"


def test_changes_are_bound_to_revision(setup):
    path, pr, checks, comments, sent = setup
    changes = comment("changes")
    changes["body"] += " Clarify the checks"
    comments.append(changes)
    review.sync(path)
    assert control(path, "status", {})["worker"]["state"] == "changes_requested"
    assert not sent


def test_resume_thread_once_and_include_inline(setup, monkeypatch):
    path, pr, checks, comments, sent = setup
    changes = comment("changes")
    changes["body"] += " Clarify the checks"
    comments.append(changes)
    review.sync(path)
    work = path.parent / "work" / "issue-3"
    work.mkdir(parents=True)
    old = b"# Playground\n\n## Old\n\nSam integration tests."
    (work / "README.md").write_bytes(old)
    with closing(database(path)) as db, db:
        db.execute("UPDATE runs SET thread='saved',expected=?", (old,))
    new = "b" * 40
    calls = []
    def command(cwd, *args):
        if args[0] == "gh":
            return "hndrxc"
        if "remote" in args:
            return worker.REMOTE
        if "rev-parse" in args:
            return HEAD if args[-1] == "HEAD^" or not calls else new
        if "push" in args:
            assert args[-1] == f"{new}:refs/heads/agent/issue-3"
            pr["head"]["sha"] = new
        return ""

    async def generate(cwd, prompt, save, resume, reserve):
        reserve()
        assert resume == "saved" and "inline note" in prompt
        calls.append(prompt)
        return {"heading": "Review", "paragraph": "Sam integration tests check signed draft PRs."}

    monkeypatch.setattr(worker, "command", command)
    monkeypatch.setattr(worker, "generate", generate)
    monkeypatch.setattr(worker, "current_issue", lambda *_: {})
    monkeypatch.setattr(worker, "validate", lambda *_: None)
    monkeypatch.setattr(worker.signing, "verify", lambda *_: None)
    monkeypatch.setattr(worker.signing, "commit", lambda *_: None)
    monkeypatch.setattr(review, "api", lambda endpoint: pr if endpoint == "pulls/4" else [
        {"user": {"login": "hndrxc"}, "body": "inline note", "commit_id": HEAD}])
    review.sync(path)
    run = control(path, "status", {})["worker"]
    assert run["head"] == new and run["state"] == "waiting_ci" and len(calls) == 1
    assert review.decision(changes, new) is None
