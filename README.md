# Sam

Sam is a single-owner coding supervisor. The background service reads GitHub
issues and reserves one in SQLite. Starting a new issue requires the CLI.
An explicit owner review command can trigger a bounded follow-up turn.

## Signed playground PRs

The local CLI supports operator-triggered README work in
`hndrxc/sam-playground`. It requires an active eligible claim, an installed
GitHub App for reads, Git SSH access, a ChatGPT-authenticated Codex CLI
and GitHub CLI authorization as `hndrxc` for publication and review polling.
Use the same Windows account for the background service. Keep the SSH agent
running with the signing key loaded. Register the public key on GitHub as a
signing key. Sam uses `~/.ssh/id_ed25519.pub` or an absolute Ed25519 public
key path in `SAM_SIGNING_KEY`. Git signing flags apply only to Sam's commands.
The configured Git name and email must identify the operator. Signing or
verification failures stop publication.

```powershell
conda run -n sam python -m sam work --issue 3
# Inspect the printed diff before publishing.
conda run -n sam python -m sam publish --issue 3
```

Sam clones main into `.sam/work/issue-3`, checks included usage and stops if
either usage window is at least 95% used. It allows one three-minute App
Server turn with a read-only sandbox. The model returns a heading and
paragraph. Sam applies the section and the fixed GitHub Actions README check,
validates the diff and signs locally. Git commands have separate timeouts.
This pilot does not execute repository code locally or fall back to API keys.

The publisher uses the operator's Git SSH and GitHub CLI accounts. It checks
the claim, issue snapshot, branch and commit before publishing a draft.
Sam stores the thread ID, checkout commit and PR URL in SQLite. Rerunning
the commands after publication returns the recorded URL. A blocked run
requires inspection before a retry. The MCP status tool includes the stored
worker state and PR link.

## Review commands

The monitor checks GitHub signature verification, author, committer, branch,
head SHA and CI. Sam requires the GitHub Actions job `Sam README` and success
on every reported check run. This is a Sam policy, separate from GitHub branch
protection. A ready transition queues one stable Dot event per PR revision.
Sam retries failed deliveries while that revision remains ready.

On the PR, post a new conversation comment as `hndrxc`. Replace SHA with
the first 12 to 40 lowercase hexadecimal characters of the current commit.

- `/sam changes SHA Clarify who reviews the draft.` resumes the saved thread,
  includes your current inline comments, signs the revised README and pushes
  to the same branch. Each claim allows two revision attempts. A failed
  attempt requires inspection. CI must pass again before the next alert.
- `/sam approve SHA` records a local decision after CI passes and frees the
  queue for independent work. This does not submit a GitHub approval.
- `/sam skip SHA` releases the issue without closing the PR or merging it.

Pause stops review processing and new claims. Sam never merges. Merge manually
on GitHub. A closed unmerged PR marks the issue skipped. Dependency checks
still require merge. The monitor ignores previously handled comment IDs.

## Run locally

Run commands from the repository root. For a fresh environment, use
`conda env create -f environment.yml`. For an existing Sam environment, use
`conda run -n sam python -m pip install -e ".[test]"`.

```powershell
conda run --no-capture-output -n sam python -m sam serve
```

The endpoint is `http://127.0.0.1:8765/mcp`. Use Ctrl+C in the server
terminal to stop it. The first launch generates a bearer token in
`.sam/token`. Keep the whole ignored `.sam/` directory private. Its SQLite
database contains callback URLs and signing secrets in plaintext.

## Verify the connection

In a second terminal run the SDK smoke test against the running server.

```powershell
conda run -n sam python scripts/smoke.py
conda run -n sam python -m pytest -q
```

The smoke test reads the token locally, initializes MCP, calls `status`
and lists events. Expect `online=True`, `dispatch_enabled=False` and zero
subscriptions on a fresh setup. Without an app, status reports a configuration
error and preserves any last known claim. The tests use an isolated database and
a simulated webhook receiver to verify challenge handling, signatures,
refresh, restart persistence, delivery and cancellation.

## GitHub App and queue

The registration helper targets the private `hndrxc/sam-playground` sandbox.
Run `conda run --no-capture-output -n sam python scripts/register_app.py` and
visit http://127.0.0.1:8767/ within 30 minutes. Use the generated app name.
Install the app only on that repository. It requests read access to issues
and pull requests. Keep the resulting private key in `.sam/github.json`
private. This file is unencrypted and Git-ignored. Restrict local folder access.
Sam discovers the installation on its next poll and requests a token scoped to
the configured repo. No personal GitHub CLI credentials are needed for polling.

Every 60 seconds Sam refreshes open issues labeled `agent-ready`. It excludes PRs.
`priority:high` wins over `priority:medium` (default) and `priority:low`.
Lower issue numbers win ties. A line like `Depends on: #8, #12` requires
both PRs to merge into the default branch. Native issue blockers need a closed
issue and a linked merged PR in the same repo with a closing reference such
as `Fixes #8`. Unsupported dependencies can leave a task blocked.

- `status` returns the latest snapshot, active claim, last successful poll
  (Unix seconds), polling error, pause state and subscription count.
- `pause` blocks new claims. Polling continues. `resume` allows selection on
  the next successful poll.
- `set_next_issue` takes a numeric `number` for an eligible queued issue.
  It never preempts the current claim. Sam rechecks eligibility at selection.
- To release a claim, close the issue or remove its ready label. An issue that
  becomes blocked is also released. Failed polls preserve prior state.

## Dot integration

This local prototype implements a subset of Streamable HTTP with
[OpenAI MCP Events](https://developers.openai.com/plugins/build/mcp-events).
Subscriptions last 24 hours and have no replay. Only the local operator
can trigger a simulated event with `conda run -n sam python -m sam test-event`.
It sends to all active subscribers. Zero deliveries means no active subscriber.

The private test setup uses Secure MCP Tunnel with the local token injected
by the Windows launcher. Keep the plugin personal and the server on loopback.
Anyone authorized to use the tunnel with its injected token can control the
queue. Add per-user authorization before sharing access or enabling dispatch.

Rescan the private plugin when tools or events change. Ask Dot to check
Sam's status and subscribe to `issue_claimed`. The next successful poll
delivers the current claim and future new claims. Failed deliveries retry
with a stable ID while the claim and subscription remain active. The separate
PR simulation requires a subscription to
`pr_ready_for_review` in the intended conversation. Check the subscription
count, trigger the test event once, confirm Dot reports the simulated PR,
then stop monitoring that event and confirm the count drops by one.

## This Windows checkout

The per-user Startup shortcut `Sam Supervisor.lnk` runs
`scripts/start-windows.ps1` at sign-in. It assumes the local Sam Conda
environment and the existing ignored `.sam/start-tunnel.ps1`, tunnel client
and profile. These local files do not travel with Git. Save or replace the
restricted tunnel runtime key using `.\scripts\save-tunnel-key.ps1`.
The masked dialog verifies the encrypted file at
`%LOCALAPPDATA%\SamSupervisor\runtime.dpapi` using Windows DPAPI for this user.
Run `.\scripts\save-tunnel-key.ps1 -SelfTest` to test with dummy data. Without a saved key
only Sam starts automatically. Logs are in `.sam/`. Check readiness at
http://127.0.0.1:8766/readyz. Remove the shortcut to disable automatic startup.
