"""Explicit one-claim README pilot. No background dispatch or GitHub writes by Codex."""
import asyncio
import json
import re
import subprocess
from contextlib import closing
from pathlib import Path

from .codex import generate
from .github import app_client, read_config, snapshot
from .supervisor import active, database

REPO = "hndrxc/sam-playground"
REMOTE = f"git@github.com:{REPO}.git"


def command(cwd, *args):
    return subprocess.run(args, cwd=cwd, timeout=45, check=True, stdout=subprocess.PIPE,
                          encoding="utf-8").stdout.strip()


def section(result):
    heading = result["heading"].strip()
    paragraph = result["paragraph"].strip()
    if not re.fullmatch(r"[\w][\w ,.'’():-]{1,79}", heading):
        raise ValueError("Expected a plain heading")
    if (not re.fullmatch(r"[\w][\w ,.'’():;!/?-]{15,499}", paragraph)
            or not re.search(r"\bSam\b", paragraph, re.I)
            or not re.search(r"\bintegration test(?:s|ing)?\b", paragraph, re.I)):
        raise ValueError("Expected a single plain paragraph about Sam integration tests")
    return f"## {heading}\n\n{paragraph}\n"


def check_claim(db, number):
    claim = active(db)
    paused, error = db.execute("SELECT paused,error FROM queue").fetchone()
    if paused or error or not claim or claim["repo"] != REPO or claim["number"] != number:
        raise RuntimeError("Expected a healthy, unpaused playground claim")
    return claim["id"]


def current_issue(path, number):
    config = read_config(path)
    if config["repo"] != REPO:
        raise RuntimeError("Wrong repository")
    with app_client(config) as api:
        item = api.get(f"issues/{number}").raise_for_status().json()
        if not any(i["number"] == number and i["eligible"] for i in snapshot(api)):
            raise RuntimeError("Issue no longer eligible")
        return {k: item[k] for k in ("title", "body", "updated_at")}


def validate(work, base, expected):
    if (work / "README.md").read_bytes() != expected:
        raise RuntimeError("Unexpected README contents")
    if command(work, "git", "diff", "--name-only", base) != "README.md":
        raise RuntimeError("Expected README.md only")
    if command(work, "git", "ls-files", "--others", "--exclude-standard"):
        raise RuntimeError("Unexpected files")
    command(work, "git", "diff", "--check", base)


def run(path, number, publish=False):
    path = path.resolve()
    branch = f"agent/issue-{number}"
    work = path.parent / "work" / f"issue-{number}"
    with closing(database(path)) as db:
        claim = check_claim(db, number)
        row = db.execute("SELECT * FROM runs WHERE claim_id=?", (claim,)).fetchone()
        if row and row["pr"]:
            return row["pr"]
        if publish and not row:
            raise RuntimeError("Run work before publishing")
        issue = current_issue(path, number)
        if not row:
            with db:
                db.execute("INSERT INTO runs(claim_id,branch,state,issue) VALUES(?,?,?,?)",
                           (claim, branch, "preparing", json.dumps(issue)))
            work.parent.mkdir(exist_ok=True)
            command(work.parent, "git", "clone", "--single-branch", "--branch", "main", REMOTE, str(work))
            command(work, "git", "switch", "-c", branch)
            base = command(work, "git", "rev-parse", "HEAD")
            if command(work, "git", "ls-tree", "-r", "--name-only", base) != "README.md":
                raise RuntimeError("Pilot only supports a README-only repository")
            readme = work / "README.md"
            if readme.is_symlink() or not readme.is_file():
                raise RuntimeError("Expected a regular README")
            original = readme.read_bytes()
            prompt = ("Write one short section for the following playground issue. Return a plain heading "
                      "without Markdown and a single paragraph. Include the exact words Sam and integration "
                      "tests in the paragraph. No markup, links or tools. " +
                      json.dumps({"issue": issue, "existing_readme": original.decode()}))

            def save_thread(tid):
                with db:
                    db.execute("UPDATE runs SET state='writing', thread=? WHERE claim_id=?", (tid, claim))

            if check_claim(db, number) != claim:
                raise RuntimeError("Claim changed")
            try:
                result = asyncio.run(generate(work, prompt, save_thread))
                expected = original + (b"\n" if original.endswith(b"\n") else b"\n\n") + section(result).encode()
                readme.write_bytes(expected)
                validate(work, base, expected)
                command(work, "git", "add", "--", "README.md")
                command(work, "git", "commit", "-m", "Document the playground's role in Sam integration tests")
                validate(work, base, expected)
                head = command(work, "git", "rev-parse", "HEAD")
                with db:
                    db.execute("UPDATE runs SET state='validated',base=?,head=?,expected=? WHERE claim_id=?",
                               (base, head, expected, claim))
            except Exception:
                with db:
                    db.execute("UPDATE runs SET state='blocked' WHERE claim_id=?", (claim,))
                raise
            row = db.execute("SELECT * FROM runs WHERE claim_id=?", (claim,)).fetchone()
        if row["state"] not in ("validated", "pushed"):
            raise RuntimeError("Previous run incomplete. Inspect the saved checkout before retrying.")
        if not publish:
            return command(work, "git", "diff", row["base"], row["head"])
        if (check_claim(db, number) != claim or issue != json.loads(row["issue"])
                or command(work, "git", "remote", "get-url", "--push", "origin") != REMOTE
                or command(work, "git", "rev-parse", "HEAD") != row["head"]
                or command(work, "git", "status", "--porcelain")):
            raise RuntimeError("Claim, issue or checkout changed")
        validate(work, row["base"], row["expected"])
        existing = json.loads(command(work, "gh", "pr", "list", "-R", REPO, "--state", "all",
                                      "--head", branch, "--json", "url,headRefOid,state,baseRefName"))
        if existing:
            pr = existing[0]
            if pr["state"] != "OPEN" or pr["headRefOid"] != row["head"] or pr["baseRefName"] != "main":
                raise RuntimeError("Conflicting PR, inspect before publishing")
            url = pr["url"]
        else:
            remote = command(work, "git", "ls-remote", "origin", f"refs/heads/{branch}")
            if remote and remote.split()[0] != row["head"]:
                raise RuntimeError("Remote branch already exists with different content")
            if not remote:
                command(work, "git", "push", "origin", f"{row['head']}:refs/heads/{branch}")
            with db:
                db.execute("UPDATE runs SET state='pushed' WHERE claim_id=?", (claim,))
            url = command(work, "gh", "pr", "create", "-R", REPO, "--draft", "--base", "main",
                          "--head", branch, "--title", "Document the playground’s purpose",
                          "--body", f"Closes #{number}\n\nAdds a README section describing Sam integration tests. "
                          "Sam verified the heading, paragraph, README-only diff and git diff --check.")
        with db:
            db.execute("UPDATE runs SET state='draft',pr=? WHERE claim_id=?", (url, claim))
        return url
