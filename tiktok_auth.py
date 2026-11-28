"""
ONE-TIME TikTok authorization — run this on a machine with a browser (your
laptop), once per TikTok account, to create the token file the unattended
uploader (tiktok_upload.py) uses forever after.

Prereqs (do these in the TikTok developer portal first):
  1. Create a PRODUCTION app (NOT sandbox — sandbox can't post).
  2. Add products: "Login Kit" and "Content Posting API".
  3. Request the scope: video.upload
  4. Register a redirect URI. Easiest: http://localhost:8080/callback
     (if the portal only accepts https, register your https URI and this
     script will fall back to asking you to paste the redirected URL).
  5. Put the app's key/secret in .env:
        TIKTOK_CLIENT_KEY=...
        TIKTOK_CLIENT_SECRET=...
        TIKTOK_REDIRECT_URI=http://localhost:8080/callback   # match the portal

Usage:
    python3 tiktok_auth.py tiktok_tokens/ritkomdfk.json

It opens a browser, you log into the TikTok account whose drafts clips
should land in, approve, and the token file is written. That's it.
"""

from __future__ import annotations

import secrets
import sys
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import requests

import config

AUTHORIZE_URL = "https://www.tiktok.com/v2/auth/authorize/"
TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"
SCOPE = "video.upload"


def _build_authorize_url(state: str) -> str:
    params = {
        "client_key": config.TIKTOK_CLIENT_KEY,
        "scope": SCOPE,
        "response_type": "code",
        "redirect_uri": config.TIKTOK_REDIRECT_URI,
        "state": state,
    }
    return AUTHORIZE_URL + "?" + urllib.parse.urlencode(params)


def _capture_code_via_server(expected_state: str) -> str:
    """Runs a tiny local server to catch the redirect (localhost URIs only)."""
    parsed = urllib.parse.urlparse(config.TIKTOK_REDIRECT_URI)
    host = parsed.hostname or "localhost"
    port = parsed.port or 8080
    holder: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            holder["code"] = (q.get("code") or [None])[0]
            holder["state"] = (q.get("state") or [None])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(
                b"<h2>TikTok authorization received.</h2>"
                b"<p>You can close this tab and return to the terminal.</p>"
            )

        def log_message(self, *args):  # silence
            pass

    server = HTTPServer((host, port), Handler)
    print(f"Waiting for the TikTok redirect on {host}:{port} ...")
    server.timeout = 300
    server.handle_request()

    if holder.get("state") != expected_state:
        raise SystemExit("State mismatch — aborting (possible CSRF).")
    code = holder.get("code")
    if not code:
        raise SystemExit("No authorization code received.")
    return code


def _capture_code_via_paste(expected_state: str) -> str:
    print(
        "\nAfter you approve, your browser lands on your redirect URI with "
        "?code=...&state=... in the address bar.\nPaste that FULL redirected "
        "URL (or just the code) here:"
    )
    pasted = input("> ").strip()
    if "code=" in pasted:
        q = urllib.parse.parse_qs(urllib.parse.urlparse(pasted).query)
        if q.get("state", [expected_state])[0] != expected_state:
            raise SystemExit("State mismatch — aborting (possible CSRF).")
        return q.get("code", [""])[0]
    return pasted


def _exchange_code(code: str) -> dict:
    resp = requests.post(
        TOKEN_URL,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data={
            "client_key": config.TIKTOK_CLIENT_KEY,
            "client_secret": config.TIKTOK_CLIENT_SECRET,
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": config.TIKTOK_REDIRECT_URI,
        },
        timeout=30,
    )
    data = resp.json()
    if "access_token" not in data:
        raise SystemExit(
            f"Token exchange failed: {data.get('error')} — "
            f"{data.get('error_description')}"
        )
    return data


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python3 tiktok_auth.py <token_file.json>")
    token_file = Path(sys.argv[1])

    if not (config.TIKTOK_CLIENT_KEY and config.TIKTOK_CLIENT_SECRET):
        raise SystemExit(
            "Set TIKTOK_CLIENT_KEY and TIKTOK_CLIENT_SECRET in .env first."
        )

    state = secrets.token_urlsafe(16)
    url = _build_authorize_url(state)
    print("Opening TikTok authorization in your browser...\n", url)
    try:
        webbrowser.open(url)
    except Exception:
        pass

    is_localhost = urllib.parse.urlparse(config.TIKTOK_REDIRECT_URI).hostname in (
        "localhost",
        "127.0.0.1",
    )
    if is_localhost:
        try:
            code = _capture_code_via_server(state)
        except OSError:
            code = _capture_code_via_paste(state)
    else:
        code = _capture_code_via_paste(state)

    data = _exchange_code(code)
    now = time.time()
    tokens = {
        "access_token": data["access_token"],
        "refresh_token": data["refresh_token"],
        "open_id": data.get("open_id"),
        "scope": data.get("scope"),
        "access_expires_at": now + int(data.get("expires_in", 7200)) - 60,
        "refresh_expires_at": now + int(data.get("refresh_expires_in", 0)) - 60
        if data.get("refresh_expires_in")
        else None,
    }
    token_file.parent.mkdir(parents=True, exist_ok=True)
    token_file.write_text(__import__("json").dumps(tokens, indent=2))
    try:
        token_file.chmod(0o600)
    except OSError:
        pass
    print(f"\n✅ Saved token to {token_file}. This account is now authorized.")
    print("Keep this file safe and never commit it (it's in .gitignore).")


if __name__ == "__main__":
    main()
