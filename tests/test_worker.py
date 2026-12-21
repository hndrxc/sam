from contextlib import closing

import pytest

from sam import worker
from sam.codex import check_allowance
from sam.supervisor import control, database, reconcile


def test_usage_gate():
    account = {"account": {"type": "chatgpt"}}
    for allowed, used in [(False, 10), (None, 0), (True, 95)]:
        with pytest.raises(RuntimeError):
            check_allowance(account, {"ordinaryUsageAllowed": allowed,
                                      "rateLimits": {"primary": {"usedPercent": used}}})
    with pytest.raises(RuntimeError):
        check_allowance({"account": {"type": "apiKey"}}, {})
    check_allowance(account, {"ordinaryUsageAllowed": True, "rateLimits": {"primary": {"usedPercent": 5}}})


@pytest.mark.parametrize("text", ["No explanation", "Sam integration tests.\n\nExtra", "Sam integration tests <script>"])
def test_invalid_prose(text):
    with pytest.raises(ValueError):
        worker.section({"heading": "Purpose", "paragraph": text})


def test_local_worker_resume(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Sam")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "test@example.org")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Sam")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "test@example.org")
    worker.command(repo, "git", "init", "-b", "main")
    (repo / "README.md").write_text("# Test\n")
    worker.command(repo, "git", "add", "README.md")
    worker.command(repo, "git", "commit", "-m", "Base")
    monkeypatch.setattr(worker, "REMOTE", str(repo))
    monkeypatch.setattr(worker.signing, "commit",
                        lambda cwd, msg: worker.command(cwd, "git", "commit", "-m", msg))
    monkeypatch.setattr(worker, "current_issue", lambda *_: {"title": "Test"})
    calls = []

    async def generate(work, prompt, save, reserve):
        reserve()
        calls.append(work)
        save("thread-1")
        return {"heading": "Purpose", "paragraph": "This repository hosts Sam integration tests."}

    monkeypatch.setattr(worker, "generate", generate)
    path = tmp_path / "sam.db"
    reconcile(path, worker.REPO, [{"number": 1, "eligible": True}])
    control(path, "pause", {})
    with pytest.raises(RuntimeError):
        worker.run(path, 1)
    control(path, "resume", {})
    assert "## Purpose" in worker.run(path, 1)
    assert "## Purpose" in worker.run(path, 1)
    assert len(calls) == 1
    with closing(database(path)) as db:
        assert db.execute("SELECT thread FROM runs").fetchone()[0] == "thread-1"
    assert control(path, "status", {})["worker"]["state"] == "validated"
    (calls[0] / "README.md").write_text("changed")
    with pytest.raises(RuntimeError):
        worker.run(path, 1, publish=True)
