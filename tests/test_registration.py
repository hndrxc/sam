import runpy
import json
import pytest
from pathlib import Path


def test_polling_only_manifest():
    script = Path(__file__).resolve().parents[1] / "scripts" / "register_app.py"
    manifest = runpy.run_path(str(script))["MANIFEST"]
    assert manifest["url"].startswith("https://")
    assert manifest["redirect_url"] == "http://127.0.0.1:8767/callback"
    assert "hook_attributes" not in manifest
    assert manifest["default_events"] == []
    assert manifest["public"] is False
    assert manifest["default_permissions"] == {"issues": "read", "pull_requests": "read"}


def test_renamed_app_and_owner_checks(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[1] / "scripts" / "register_app.py"
    monkeypatch.chdir(tmp_path)
    Path(".sam").mkdir()
    save = runpy.run_path(str(script))["save_app"]
    app = dict(id=42, slug="renamed-sam", owner={"login": "hndrxc"},
               permissions={"metadata": "read", "issues": "read", "pull_requests": "read"})
    with pytest.raises(ValueError):
        save(dict(app, owner={"login": "other"}), "dummy")
    with pytest.raises(ValueError):
        save(dict(app, permissions=dict(app["permissions"], issues="write")), "dummy")
    save(app, "dummy")
    assert json.loads(Path(".sam/github.json").read_text())["slug"] == "renamed-sam"
    with pytest.raises(FileExistsError):
        save(app, "replacement")
