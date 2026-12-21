"""Scoped README worker. Only the supervisor signs commits and publishes."""
import asyncio
import json
import re
import subprocess
from contextlib import closing
from pathlib import Path

from .codex import AllowanceError, generate
from . import signing, ci
from .github import app_client, read_config, snapshot
from .supervisor import active, database

REPO = "hndrxc/sam-playground"
REMOTE = f"git@github.com:{REPO}.git"


def command(cwd, *args):
    import os
    return subprocess.run(args, cwd=cwd, timeout=45, check=True, stdout=subprocess.PIPE,
                          env={**os.environ, "GH_PROMPT_DISABLED": "1", "GIT_TERMINAL_PROMPT": "0"},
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
        repo = api.get(str(api.base_url).rstrip("/")).raise_for_status().json()
        if not repo["private"] or repo["default_branch"] != "main" or repo["full_name"] != REPO:
            raise RuntimeError("Expected private playground on main")
        item = api.get(f"issues/{number}").raise_for_status().json()
        if item["user"]["login"] != REPO.split("/")[0]:
            raise RuntimeError("Only owner-authored issues are supported")
        if not any(i["number"] == number and i["eligible"] for i in snapshot(api)):
            raise RuntimeError("Issue no longer eligible")
        return {k: item[k] for k in ("title", "body", "updated_at")}


def validate(work, base, expected):
    if (work / "README.md").read_bytes() != expected:
        raise RuntimeError("Unexpected README contents")
    files = set(command(work, "git", "diff", "--name-only", base).splitlines())
    if files not in ({"README.md"}, {"README.md", ci.WORKFLOW}):
        raise RuntimeError("Unexpected changed files")
    if (work / ci.WORKFLOW).read_text() != ci.YAML:
        raise RuntimeError("CI definition changed")
    if command(work, "git", "ls-files", "--others", "--exclude-standard"):
        raise RuntimeError("Unexpected files")
    command(work, "git", "diff", "--check", base)


def run(path, number, publish=False, automatic=False):
    from .automation import reserve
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
        if automatic and not re.search(r"\breadme\b", issue["title"], re.I):
            raise RuntimeError("Automatic dispatch is restricted to README issues")

        def guard():
            if check_claim(db, number) != claim:
                raise RuntimeError("Claim changed")
            if automatic and not db.execute("SELECT enabled FROM automation").fetchone()[0]:
                raise RuntimeError("Dispatch disabled")

        if not row or row["state"] == "waiting_usage":
            guard()
            with db:
                if row:
                    if issue != json.loads(row["issue"]) or not db.execute(
                            "UPDATE runs SET state='preparing' WHERE claim_id=? AND state='waiting_usage'",
                            (claim,)).rowcount:
                        raise RuntimeError("Stored issue changed")
                else:
                    db.execute("INSERT INTO runs(claim_id,branch,state,issue) VALUES(?,?,?,?)",
                               (claim, branch, "preparing", json.dumps(issue)))
            work.parent.mkdir(exist_ok=True)
            if not row:
                command(work.parent, "git", "clone", "--single-branch", "--branch", "main", REMOTE, str(work))
                command(work, "git", "switch", "-c", branch)
            if (command(work, "git", "status", "--porcelain")
                    or command(work, "git", "branch", "--show-current") != branch
                    or command(work, "git", "remote", "get-url", "origin") != REMOTE):
                raise RuntimeError("Unexpected checkout")
            base = command(work, "git", "rev-parse", "HEAD")
            tree = command(work, "git", "ls-tree", "-r", base).splitlines()
            if any(not line.startswith("100644 blob ") or line.split("\t")[-1]
                   not in {"README.md", ci.WORKFLOW} for line in tree):
                raise RuntimeError("Unsupported playground tree")
            readme = work / "README.md"
            if readme.is_symlink() or not readme.is_file():
                raise RuntimeError("Expected a regular README")
            original = readme.read_bytes()
            prompt = ("Write one short section for the following playground issue. Return a plain heading "
                      "without Markdown and a single paragraph. Include the exact words Sam and integration "
                      "tests in the paragraph. Mention signed commits and draft pull requests. "
                      "No markup, links or tools. " +
                      json.dumps({"issue": issue, "existing_readme": original.decode()}))

            def save_thread(tid):
                with db:
                    db.execute("UPDATE runs SET state='writing', thread=? WHERE claim_id=?", (tid, claim))

            guard()
            try:
                def start_turn():
                    guard()
                    reserve(db, claim)
                result = asyncio.run(generate(work, prompt, save_thread, reserve=start_turn))
                expected = original + (b"\n" if original.endswith(b"\n") else b"\n\n") + section(result).encode()
                readme.write_bytes(expected)
                ci.setup(work)
                command(work, "git", "add", "--", "README.md", ci.WORKFLOW)
                validate(work, base, expected)
                signing.commit(work, f"Document Sam integration tests for issue #{number}")
                validate(work, base, expected)
                head = command(work, "git", "rev-parse", "HEAD")
                with db:
                    db.execute("UPDATE runs SET state='validated',base=?,head=?,expected=? WHERE claim_id=?",
                               (base, head, expected, claim))
            except AllowanceError:
                with db:
                    db.execute("UPDATE runs SET state='waiting_usage' WHERE claim_id=?", (claim,))
                raise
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
        signing.verify(work, row["head"])
        if command(work, "gh", "api", "user", "--jq", ".login") != REPO.split("/")[0]:
            raise RuntimeError("Unexpected GitHub account")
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
                guard()
                command(work, "git", "push", "origin", f"{row['head']}:refs/heads/{branch}")
            with db:
                db.execute("UPDATE runs SET state='pushed' WHERE claim_id=?", (claim,))
            guard()
            url = command(work, "gh", "pr", "create", "-R", REPO, "--draft", "--base", "main",
                          "--head", branch, "--title", issue["title"],
                          "--body", f"Closes #{number}\n\nAdds README documentation and a draft PR check. "
                          "Sam validated the changed files and verified the SSH signature locally.")
        with db:
            db.execute("UPDATE runs SET state='draft',pr=? WHERE claim_id=?", (url, claim))
        return url


def revise(path, db, row):
    """One turn per explicit owner request, at most two repairs per claim."""
    from .review import api, matches
    from .automation import allowed, hold, reserve
    if not allowed(db):
        return
    claim, head = row["claim_id"], row["head"]
    work = path.resolve().parent / "work" / f"issue-{row['number']}"
    number = int(row["pr"].rsplit("/", 1)[1])
    requests = db.execute("""SELECT head,body FROM decisions WHERE claim_id=? AND action='changes'
                             ORDER BY id DESC""", (claim,)).fetchall()
    if not requests or requests[0]["head"] != head or len(requests) > 2 or not row["thread"]:
        with db:
            db.execute("UPDATE runs SET state='blocked' WHERE claim_id=?", (claim,))
        return

    def guard():
        pr = api(f"pulls/{number}")
        if (pr["state"] != "open" or not matches(pr, row)
                or command(work, "gh", "api", "user", "--jq", ".login") != REPO.split("/")[0]
                or check_claim(db, row["number"]) != claim
                or command(work, "git", "remote", "get-url", "--push", "origin") != REMOTE
                or command(work, "git", "status", "--porcelain")):
            raise RuntimeError("Review no longer current")

    with db:
        if not db.execute("""UPDATE runs SET state='revising' WHERE claim_id=?
                            AND head=? AND state='changes_requested'""", (claim, head)).rowcount:
            return
    try:
        guard()
        current_issue(path, row["number"])
        if command(work, "git", "rev-parse", "HEAD") != head:
            raise RuntimeError("Local revision changed")
        validate(work, row["base"], row["expected"])
        signing.verify(work, head)
        inline = api(f"pulls/{number}/comments?per_page=100")
        comments = [i["body"] for i in inline if i["commit_id"] == head
                    and i["user"]["login"] == REPO.split("/")[0]]
        prompt = ("Revise only the last README section. Keep one plain heading and one plain "
                  "paragraph including Sam integration tests, signed and draft. No tools. " +
                  json.dumps({"request": requests[0]["body"], "inline": comments,
                              "readme": row["expected"].decode()}))
        result = asyncio.run(generate(work, prompt, lambda _: None, resume=row["thread"],
                                      reserve=lambda: reserve(db, claim)))
        prefix, separator, _ = row["expected"].rpartition(b"\n## ")
        expected = prefix + b"\n" + section(result).encode()
        if not separator or expected == row["expected"]:
            raise RuntimeError("No revision produced")
        guard()
        (work / "README.md").write_bytes(expected)
        command(work, "git", "add", "--", "README.md")
        validate(work, row["base"], expected)
        signing.commit(work, f"Address review on PR #{number}")
        new = command(work, "git", "rev-parse", "HEAD")
        guard()
        if command(work, "git", "rev-parse", "HEAD^") != head:
            raise RuntimeError("Unexpected parent")
        command(work, "git", "push", "origin", f"{new}:refs/heads/{row['branch']}")
        with db:
            db.execute("UPDATE runs SET head=?,expected=?,state='waiting_ci' WHERE claim_id=?",
                       (new, expected, claim))
    except AllowanceError:
        with db:
            db.execute("UPDATE runs SET state='changes_requested' WHERE claim_id=?", (claim,))
        hold(db, "Waiting for included Codex usage")
    except Exception:
        with db:
            db.execute("UPDATE runs SET state='blocked' WHERE claim_id=?", (claim,))
        raise
