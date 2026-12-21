"""One-shot GitHub App manifest exchange. Run from the Sam repository root."""
import html
import json
import re
import secrets
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt

ROOT = Path(".sam")
CONFIG = ROOT / "github.json"
BASE = "http://127.0.0.1:8767"
STATE = secrets.token_urlsafe(32)
MANIFEST = {
    "name": "sam-supervisor-" + secrets.token_hex(4),
    "url": "https://github.com/hndrxc/sam",
    "redirect_url": BASE + "/callback",
    "public": False,
    # Polling only. GitHub requires a URL whenever hook_attributes is present.
    "default_events": [],
    "default_permissions": {"issues": "read", "pull_requests": "read"},
}


def save_app(app, pem):
    if app["owner"]["login"].casefold() != "hndrxc":
        raise ValueError("Expected an app owned by hndrxc.")
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", app["slug"]):
        raise ValueError("Unexpected GitHub app slug.")
    permissions = app["permissions"]
    if (any(permissions.get(k) != "read" for k in MANIFEST["default_permissions"])
            or any(v != "read" or k not in ("issues", "pull_requests", "metadata")
                   for k, v in permissions.items())):
        raise ValueError("Expected read-only Issues, Pull requests and Metadata access.")
    config = {"repo": "hndrxc/sam-playground", "id": app["id"],
              "slug": app["slug"], "pem": pem}
    temporary = ROOT / ("app-" + secrets.token_hex(12))
    temporary.touch(mode=0o600, exist_ok=False)
    try:
        temporary.write_text(json.dumps(config))
        CONFIG.hardlink_to(temporary)
    finally:
        temporary.unlink()


def recover():
    import tkinter as tk
    import webbrowser
    from tkinter import filedialog, messagebox, simpledialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    while True:
        number = simpledialog.askinteger("Sam - recover GitHub App",
            "Enter the numeric App ID from the existing private Sam app\n"
            "under hndrxc in GitHub Developer settings.\n"
            "Next, select its newly generated private key (.pem).",
            parent=root, minvalue=1)
        if not number:
            return
        path = filedialog.askopenfilename(parent=root, title="Select Sam's GitHub App key",
                                          filetypes=[("GitHub App key", "*.pem")])
        if not path:
            return
        try:
            pem = Path(path).read_text()
            now = int(time.time())
            token = jwt.encode({"iat": now - 60, "exp": now + 540, "iss": str(number)},
                               pem, algorithm="RS256")
            response = httpx.get("https://api.github.com/app", trust_env=False, timeout=15,
                                 headers={"Authorization": "Bearer " + token})
            response.raise_for_status()
            app = response.json()
            if app["id"] != number:
                raise ValueError
            if not messagebox.askyesno("Confirm Sam app",
                    f"Use {app['owner']['login']}/{app['slug']} for hndrxc/sam-playground?",
                    parent=root):
                return
            save_app(app, pem)
        except (OSError, ValueError, KeyError, jwt.PyJWTError, httpx.HTTPError) as exc:
            messagebox.showerror("Sam setup", f"Could not verify or save the app ({type(exc).__name__}). "
                                 "Check App ID, PEM, owner and read-only permissions.", parent=root)
            continue
        webbrowser.open(f"https://github.com/apps/{app['slug']}/installations/new")
        return


class Registration(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Never log callback codes.

    def do_GET(self):
        if self.headers.get("Host") != "127.0.0.1:8767":
            return self.send_error(403)
        target = urlsplit(self.path)
        if target.path == "/":
            manifest = html.escape(json.dumps(MANIFEST))
            page = f"""<title>Sam setup</title><h1>Register private GitHub App</h1>
            <p>Use the hndrxc account. Grant read access to issues and pull requests.
            Install only on hndrxc/sam-playground.</p>
            <form method="post" action="https://github.com/settings/apps/new?state={STATE}">
            <input type="hidden" name="manifest" value="{manifest}">
            <button>Continue to GitHub</button></form>"""
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(page.encode())
            return
        query = parse_qs(target.query)
        code = query.get("code", [""])[0]
        if (target.path != "/callback" or query.get("state") != [STATE]
                or not re.fullmatch(r"[a-zA-Z0-9_-]+", code)):
            return self.send_error(400)
        try:
            r = httpx.post(f"https://api.github.com/app-manifests/{code}/conversions",
                           timeout=20, trust_env=False)
            r.raise_for_status()
            app = r.json()
            save_app(app, app["pem"])
        except (httpx.HTTPError, KeyError, ValueError, OSError):
            return self.send_error(502, "App exchange failed. Check GitHub developer settings.")
        self.send_response(303)
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Location", f"https://github.com/apps/{app['slug']}/installations/new")
        self.end_headers()


if __name__ == "__main__":
    ROOT.mkdir(mode=0o700, exist_ok=True)
    if CONFIG.exists():
        raise SystemExit("GitHub App already configured.")
    if "--recover" in sys.argv:
        recover()
        sys.exit()
    with HTTPServer(("127.0.0.1", 8767), Registration) as server:
        print(BASE, flush=True)
        server.timeout = 2
        deadline = time.monotonic() + 1800
        while not CONFIG.exists() and time.monotonic() < deadline:
            server.handle_request()
