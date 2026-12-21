# Sam

Phase 1 runs a single-user, local MCP server for testing the coding supervisor.
It exposes a read-only `status` tool and a simulated `pr_ready_for_review`
event. GitHub and Codex dispatch are disabled.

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
subscriptions on a fresh setup. The tests use an isolated database and
a simulated webhook receiver to verify challenge handling, signatures,
refresh, restart persistence, delivery and cancellation.

## Dot integration

This local prototype implements a subset of Streamable HTTP with
[OpenAI MCP Events](https://developers.openai.com/plugins/build/mcp-events).
Subscriptions last 24 hours and have no replay. Only the local operator
can trigger a simulated event with `conda run -n sam python -m sam test-event`.
It sends to all active subscribers. Zero deliveries means no active subscriber.

Before live testing, implement [OAuth](https://developers.openai.com/plugins/build/auth)
and owner authorization, configure the trusted host and HTTPS endpoint, and
register the private plugin. The local bearer token is for development only.
Keep this build on loopback.

Once connected, ask Dot to call Sam's status tool and subscribe to
`pr_ready_for_review` in the intended conversation. Check the subscription
count, trigger the test event once, confirm Dot reports the simulated PR,
then stop monitoring and confirm the count returns to zero.
