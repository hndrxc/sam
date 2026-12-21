"""Read-only GitHub issue source. Installation credentials stay in this process."""
import json
import re
import time

import httpx
import jwt

PRIORITY = ("priority:high", "priority:medium", "priority:low")


def app_client(config):
    now = int(time.time())
    signed = jwt.encode({"iat": now - 60, "exp": now + 540, "iss": str(config["id"])},
                        config["pem"], algorithm="RS256")
    repo = config["repo"]
    with httpx.Client(base_url="https://api.github.com", trust_env=False, timeout=15,
                      headers={"Authorization": f"Bearer {signed}"}) as app:
        installation = app.get(f"/repos/{repo}/installation").raise_for_status().json()
        if installation["repository_selection"] != "selected":
            raise ValueError("Install only on the playground")
        response = app.post(f"/app/installations/{installation['id']}/access_tokens",
                            json={"repositories": [repo.split("/")[1]],
                                  "permissions": {"issues": "read", "pull_requests": "read"}})
        token = response.raise_for_status().json()["token"]
    return httpx.Client(base_url=f"https://api.github.com/repos/{repo}/", timeout=15,
                        trust_env=False, headers={"Authorization": f"Bearer {token}"})


def pages(client, path, **params):
    page = 1
    while True:
        result = client.get(path, params=dict(params, per_page=100, page=page))
        yield from result.raise_for_status().json()
        if "next" not in result.links:
            return
        page += 1


def dependencies_met(client, issue, base):
    # Explicit dependencies refer to same-repository pull requests.
    for line in (issue.get("body") or "").splitlines():
        if not re.match(r"^\s*depends[ -]on\b", line, re.I):
            continue
        if not re.fullmatch(r"\s*depends[ -]on:\s*#\d+(?:\s*,\s*#\d+)*\s*", line, re.I):
            return False
        for number in re.findall(r"#(\d+)", line):
            result = client.get(f"pulls/{number}")
            if result.status_code == 404:
                return False
            pr = result.raise_for_status().json()
            if not pr["merged_at"] or pr["base"]["ref"] != base:
                return False
    # Native blockers need evidence of a merged closing PR, even if closed.
    for blocker in pages(client, f"issues/{issue['number']}/dependencies/blocked_by"):
        if blocker["state"] != "closed" or blocker["repository_url"] != str(client.base_url).rstrip("/"):
            return False
        events = pages(client, f"issues/{blocker['number']}/timeline")
        if not any(e.get("event") == "cross-referenced" and
                   (e.get("source", {}).get("issue", {}).get("pull_request") or {}).get("merged_at")
                   and e["source"]["issue"].get("repository_url") == blocker["repository_url"]
                   and closing_pr(client, e["source"]["issue"]["number"], blocker["number"], base)
                   for e in events):
            return False
    return True


def closing_pr(client, number, blocker, base):
    pr = client.get(f"pulls/{number}").raise_for_status().json()
    return bool(pr["merged_at"] and pr["base"]["ref"] == base and
                re.search(rf"\b(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?)\s+#{blocker}\b",
                          pr.get("body") or "", re.I))


def snapshot(client):
    base = client.get(str(client.base_url).rstrip("/")).raise_for_status().json()["default_branch"]
    issues = []
    for item in pages(client, "issues", state="open", labels="agent-ready"):
        labels = {label["name"].lower() for label in item["labels"]}
        if "pull_request" in item or "agent-ready" not in labels or item["state"] != "open":
            continue
        rank = next((i for i, label in enumerate(PRIORITY) if label in labels), 1)
        issues.append({"number": item["number"], "title": item["title"], "url": item["html_url"],
                       "owner": item.get("user", {}).get("login"),
                       "priority": PRIORITY[rank], "eligible": dependencies_met(client, item, base)})
    return sorted(issues, key=lambda i: (PRIORITY.index(i["priority"]), i["number"]))


def read_config(path):
    data = json.loads(path.with_name("github.json").read_text())
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", data["repo"]):
        raise ValueError("Invalid repo")
    return data
