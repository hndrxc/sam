from contextlib import closing

import httpx
import pytest

from sam import events, github, supervisor as s
from sam.github import snapshot

REPO = "owner/project"
BASE = "https://api.github.com/repos/" + REPO


def issue(n, eligible=True):
    return {"number": n, "eligible": eligible}


def test_restart_pause_and_override(tmp_path):
    path = tmp_path / "db"
    issues = [issue(3), issue(1), issue(2, False)]
    s.control(path, "pause", {})
    s.reconcile(path, REPO, issues)
    for n in (2, 4, True, "1"):
        with pytest.raises(ValueError):
            s.control(path, "set_next_issue", {"number": n})
    s.control(path, "set_next_issue", {"number": 1})
    assert s.control(path, "resume", {})["active_issue"] is None
    s.reconcile(path, REPO, issues)
    assert s.control(path, "status", {})["active_issue"]["number"] == 1
    s.control(path, "pause", {})
    s.reconcile(path, REPO, issues)
    with closing(s.database(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM claims").fetchone()[0] == 1
    s.poll(path)  # No config. Preserve claim on error.
    assert s.control(path, "status", {})["active_issue"]["number"] == 1
    s.reconcile(path, REPO, [issue(3)])
    assert s.control(path, "status", {})["active_issue"] is None
    s.control(path, "resume", {})
    s.reconcile(path, REPO, [issue(3)])
    assert s.control(path, "status", {})["active_issue"]["number"] == 3


def test_snapshot():
    def item(n, priority, body=""):
        return dict(number=n, title="Test", state="open", body=body, html_url="url",
                    labels=[{"name": "agent-ready"}, {"name": "priority:" + priority}])

    def handle(request):
        url = str(request.url).split("?")[0]
        if url == BASE:
            return httpx.Response(200, json={"default_branch": "main"})
        if url == BASE + "/issues":
            if request.url.params["page"] == "1":
                return httpx.Response(200, json=[item(1, "low"), dict(item(2, "high"), pull_request={})],
                                      headers={"Link": f'<{BASE}/issues?page=2>; rel="next"'})
            return httpx.Response(200, json=[item(4, "high", "Depends on: #10"),
                                             item(3, "high", "Depends-on: #11")])
        if "/pulls/" in url:
            return httpx.Response(200, json={"merged_at": "date" if url.endswith("10") else None,
                                            "base": {"ref": "main"}})
        assert url.endswith("/dependencies/blocked_by")
        return httpx.Response(200, json=[])

    with httpx.Client(base_url=BASE + "/", transport=httpx.MockTransport(handle)) as api:
        assert [(i["number"], i["eligible"]) for i in snapshot(api)] == [(3, False), (4, True), (1, True)]


def test_claim_delivery_is_separate_and_retries(tmp_path, monkeypatch):
    path = tmp_path / "db"
    s.reconcile(path, REPO, [issue(1)])
    sent = []

    def deliver(sid, url, key, event):
        sent.append(event)
        if len(sent) == 1:
            raise events.CallbackError

    monkeypatch.setattr(s, "deliver", deliver)
    with closing(s.database(path)) as db, db:
        db.execute("INSERT INTO subscriptions VALUES ('issue:one','url',?,1,9999999999)", (b"k",))
    assert events.send_test(path) == 0
    for _ in range(3):
        s.notify(path)
    assert len(sent) == 2 and sent[0] == sent[1]
    assert sent[1]["name"] == "issue_claimed"


def test_app_token_scoped_to_repository(monkeypatch):
    import json
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    client = httpx.Client

    def handle(request):
        auth = request.headers["Authorization"]
        claims = github.jwt.decode(auth.removeprefix("Bearer "), key.public_key(), algorithms=["RS256"])
        assert claims["iss"] == "123"
        if request.method == "GET":
            assert str(request.url) == BASE + "/installation"
            return httpx.Response(200, json={"id": 456, "repository_selection": "selected"})
        assert request.url.path == "/app/installations/456/access_tokens"
        assert json.loads(request.content) == {
            "repositories": ["project"], "permissions": {"issues": "read", "pull_requests": "read"}}
        return httpx.Response(201, json={"token": "test-only"})

    monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(handle), **kw))
    with github.app_client({"repo": REPO, "id": 123, "pem": key}) as api:
        assert api.headers["Authorization"] == "Bearer test-only"


def test_native_dependency_requires_merged_closing_pr():
    def handle(request):
        if request.url.path.endswith("blocked_by"):
            return httpx.Response(200, json=[{"number": 17, "state": "closed", "repository_url": BASE}])
        if request.url.path.endswith("timeline"):
            return httpx.Response(200, json=[{"event": "cross-referenced", "source": {"issue": {
                "repository_url": BASE, "number": 20, "pull_request": {"merged_at": "date"}}}}])
        return httpx.Response(200, json={"body": "Fixes #17", "base": {"ref": "main"}, "merged_at": "date"})

    with httpx.Client(base_url=BASE, transport=httpx.MockTransport(handle)) as api:
        assert github.dependencies_met(api, issue(1), "main")
        assert not github.dependencies_met(api, issue(1), "other")
