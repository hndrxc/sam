import asyncio
from contextlib import closing

import pytest

from sam import automation as auto, codex, supervisor as s


def candidate(number=5):
    return dict(number=number, title="Document README checks", owner="hndrxc", eligible=True)


def test_scoped_opt_in_and_pause(tmp_path, monkeypatch):
    path = tmp_path / "db"
    calls = []
    monkeypatch.setattr(auto, "run", lambda path, n, publish=False, **kw: calls.append((n, publish)))
    items = [candidate(), dict(candidate(6), owner="other"), dict(candidate(7), title="Edit code")]
    auto.scope(items)
    assert [i["eligible"] for i in items] == [True, False, False]
    s.reconcile(path, auto.REPO, items)
    auto.dispatch(path)
    assert calls == []
    auto.configure(path, True)
    assert not s.control(path, "pause", {})["dispatch_enabled"]
    auto.dispatch(path)
    assert calls == []
    assert s.control(path, "resume", {})["dispatch_enabled"]
    auto.dispatch(path)
    assert calls == [(5, False), (5, True)]
    auto.configure(path, False)
    assert not s.control(path, "status", {})["dispatch_enabled"]


def test_pause_between_work_and_push(tmp_path, monkeypatch):
    path = tmp_path / "db"
    auto.configure(path, True)
    s.reconcile(path, auto.REPO, [candidate()])
    calls = []

    def work(path, number, publish=False, **kwargs):
        calls.append(publish)
        s.control(path, "pause", {})

    monkeypatch.setattr(auto, "run", work)
    auto.dispatch(path)
    assert calls == [False]


def test_cutoff_before_claim_and_recheck(tmp_path, monkeypatch):
    path = tmp_path / "db"
    auto.configure(path, True)
    calls = []

    async def preflight(cwd):
        calls.append(True)
        if len(calls) == 1:
            raise codex.AllowanceError("cutoff")

    monkeypatch.setattr(codex, "preflight", preflight)
    items = [candidate()]
    for _ in range(2):
        s.reconcile(path, auto.REPO, items, auto.before_claim(path, items))
    assert len(calls) == 1
    assert s.control(path, "status", {})["active_issue"] is None
    with closing(s.database(path)) as db, db:
        db.execute("UPDATE automation SET retry=1")
    assert auto.before_claim(path, items)
    assert len(calls) == 2


def test_rolling_budget_and_restart(tmp_path):
    path = tmp_path / "db"
    auto.configure(path, True)
    s.reconcile(path, auto.REPO, [candidate()])
    with closing(s.database(path)) as db, db:
        for _ in range(auto.TURN_LIMIT):
            auto.reserve(db, 1)
        with pytest.raises(codex.AllowanceError):
            auto.reserve(db, 1)
        db.execute("INSERT INTO runs(claim_id,state,thread) VALUES(1,'writing','saved')")
    auto.recover(path)
    state = s.control(path, "status", {})
    assert not state["dispatch_enabled"] and state["worker"]["state"] == "blocked"
    with closing(s.database(path)) as db, db:
        assert db.execute("SELECT thread FROM runs").fetchone()[0] == "saved"
        db.execute("UPDATE turns SET started=1")
        assert auto.allowed(db)


@pytest.mark.parametrize("state", ["validated", "pushed"])
def test_resume_without_regenerating(tmp_path, monkeypatch, state):
    path = tmp_path / "db"
    auto.configure(path, True)
    s.reconcile(path, auto.REPO, [candidate()])
    with closing(s.database(path)) as db, db:
        db.execute("INSERT INTO runs(claim_id,state) VALUES(1,?)", (state,))
    auto.recover(path)
    calls = []
    monkeypatch.setattr(auto, "run", lambda path, n, **kw: calls.append(kw))
    auto.dispatch(path)
    assert calls == [{"automatic": True, "publish": True}]


def test_deadline_closes_session(tmp_path, monkeypatch):
    from contextlib import asynccontextmanager

    closed = []
    class Client:
        async def preflight(self):
            await asyncio.sleep(10)

    @asynccontextmanager
    async def session(cwd):
        try:
            yield Client()
        finally:
            closed.append(True)

    monkeypatch.setattr(codex, "session", session)
    with pytest.raises(TimeoutError):
        asyncio.run(codex.generate(tmp_path, "test", None, timeout=0.02))
    assert closed
