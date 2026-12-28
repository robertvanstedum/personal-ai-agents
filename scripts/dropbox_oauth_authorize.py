#!/usr/bin/env python3
"""Owner Dropbox consent. PKCE + localhost callback. Does not print tokens.

Staging MINIMOI_DROPBOX stays off. This only writes the 0600 oauth store.

  1. Redirect URI already in Dropbox App Console:
     http://127.0.0.1:18791/oauth/dropbox
  2. Store App key with the existing Keychain utility:
     python3 scripts/store_key.py dropbox app_key
  3. PYTHONPATH=<repo> /Users/vanstedum/Projects/personal-ai-agents/venv/bin/python3 scripts/dropbox_oauth_authorize.py
  4. Open the printed URL, click Allow.

Do not paste keys or tokens into chat. SSM is not written from this script.
"""
from __future__ import annotations

import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    from core.shared_files.dropbox_oauth import STORE_ENV, begin, finish
except ModuleNotFoundError:
    sys.stderr.write(
        "use the project venv:\n"
        "  PYTHONPATH=/Users/vanstedum/.worktrees/grok-mm13-staging "
        "/Users/vanstedum/Projects/personal-ai-agents/venv/bin/python3 "
        "scripts/dropbox_oauth_authorize.py\n"
    )
    raise SystemExit(2)
from core.shared_files.secret_store import FileSecretStore, SecretRefused


class _Catch(BaseHTTPRequestHandler):
    result = None

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path.rstrip("/") != "/oauth/dropbox":
            self.send_response(404)
            self.end_headers()
            return
        q = parse_qs(parsed.query)
        _Catch.result = {k: (v[0] if v else "") for k, v in q.items()}
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"MiniMoi saved Dropbox consent. You can close this tab.")

    def log_message(self, format, *args):
        return


def _wait(redirect_uri: str, timeout=300):
    parsed = urlparse(redirect_uri)
    host, port = parsed.hostname, parsed.port
    if parsed.scheme != "http" or host not in ("127.0.0.1", "localhost") or not port:
        raise SecretRefused("localhost redirect required")
    server = HTTPServer((host, port), _Catch)
    server.timeout = 1
    waited = 0
    try:
        while _Catch.result is None and waited < timeout:
            server.handle_request()
            waited += 1
    finally:
        server.server_close()
    if _Catch.result is None:
        raise SecretRefused("oauth callback timed out")
    return _Catch.result


# Issue 977, the workstation publisher's upload route: list the store's files and their content hashes
# (files.metadata.read), upload and remove files (files.content.write). Nothing else: it reads no file content, no
# account details and no sharing settings. Kept here, not in core/, because only this workstation script uses it and
# core/ is copied into the services' images: a constant there would make its change a release of those services.
PUBLISH_SCOPES = "files.metadata.read files.content.write"


def main():
    try:
        # --read-only (issue 977): consent without any write scope, for the working-files copy that only reads.
        if "--read-only" in sys.argv[1:]:
            from core.shared_files.dropbox_oauth import READ_SCOPES
            session = begin(scopes=READ_SCOPES)
        elif "--publish" in sys.argv[1:]:
            # --publish (issue 977): the workstation publisher's consent; it may list and write, nothing else.
            session = begin(scopes=PUBLISH_SCOPES)
        else:
            session = begin()
    except SecretRefused as exc:
        print("need App key file and oauth store path:", exc, file=sys.stderr)
        return 2
    print("Redirect URI (add in Dropbox App Console if missing):")
    print(session["redirect_uri"])
    print("Open this URL and click Allow:")
    print(session["url"])
    try:
        got = _wait(session["redirect_uri"])
        if got.get("error"):
            print("Dropbox refused consent.", file=sys.stderr)
            return 3
        record = finish(session, code=got.get("code") or "", state=got.get("state") or "")
        import os
        dest = os.environ.get(STORE_ENV) or "/Users/vanstedum/minimoi-runtime/secrets/dropbox-oauth.json"
        FileSecretStore(dest).write(record)
    except SecretRefused as exc:
        print("consent was not saved:", type(exc).__name__, file=sys.stderr)
        return 3
    print("Consent saved. Staging Dropbox flag is still off.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
