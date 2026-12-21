import argparse
import secrets
from pathlib import Path

import uvicorn

from .events import CallbackError, send_test
from .server import create_app


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["serve", "test-event", "work", "publish", "auto-on", "auto-off"])
    parser.add_argument("--issue", type=int)
    args = parser.parse_args()
    state = Path(".sam")
    state.mkdir(mode=0o700, exist_ok=True)
    db = state / "sam.db"
    if args.command in ("auto-on", "auto-off"):
        from .automation import configure
        configure(db, args.command == "auto-on")
        print("Autonomous dispatch setting saved:", args.command)
        return
    if args.command in ("work", "publish"):
        from .worker import run
        if not args.issue or args.issue < 1:
            parser.error("Provide a positive --issue number")
        print(run(db, args.issue, publish=args.command == "publish"))
        return
    if args.command == "test-event":
        try:
            count = send_test(db)
        except CallbackError:
            raise SystemExit("Callback delivery failed. Check the subscription.") from None
        print(f"Delivered to {count} active subscription(s).")
        return
    token = state / "token"
    if not token.exists():
        token.touch(mode=0o600, exist_ok=False)
        token.write_text(secrets.token_urlsafe(32))
    uvicorn.run(create_app(db, token.read_text().strip()), host="127.0.0.1", port=8765)


if __name__ == "__main__":
    main()
