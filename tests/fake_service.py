"""A stand-in for the service: the same routes, with every request recorded."""

from __future__ import annotations

import base64
import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs


class FakeService:
    def __init__(self) -> None:
        self.requests: list[tuple[str, str, dict[str, str], str]] = []
        self.replies: dict[str, tuple[int, dict[str, Any]]] = {}
        self.queued: dict[str, list[tuple[int, dict[str, Any]]]] = {}  # answered once each, before `replies`
        self.redirect_to: str | None = None
        self.challenge = ""
        self.valid_access = "access-1"
        self.valid_refresh = "refresh-1"
        self.minimum = "0.1.0"
        self.check: dict[str, Any] = {}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                outer.handle(self, "")

            def do_POST(self) -> None:
                outer.handle(self, self.rfile.read(int(self.headers.get("Content-Length", 0))).decode())

            def log_message(self, format: str, *args: Any) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def handle(self, http: BaseHTTPRequestHandler, body: str) -> None:
        self.requests.append((http.command, http.path, dict(http.headers), body))
        status, reply = self.answer(http, body)
        raw = json.dumps(reply).encode()
        http.send_response(302 if self.redirect_to else status)
        if self.redirect_to:
            http.send_header("Location", self.redirect_to)
        http.send_header("Content-Length", str(len(raw)))
        http.end_headers()
        http.wfile.write(raw)

    def answer(self, http: BaseHTTPRequestHandler, body: str) -> tuple[int, dict[str, Any]]:
        if self.queued.get(http.path):
            return self.queued[http.path].pop(0)
        if http.path in self.replies:
            return self.replies[http.path]
        if http.path == "/oauth/register":
            return 201, {"client_id": "client-1"}
        if http.path == "/oauth/token":
            return self.token({key: values[0] for key, values in parse_qs(body).items()})
        if http.headers.get("Authorization") != f"Bearer {self.valid_access}":
            return 401, {"error": "invalid_token"}
        if http.path == "/v1/version":
            client = {"latest": "0.5.0", "minimum": self.minimum}
            return 200, {"line": "latest", "playbook": "0.0.0", "client": client, "user": "alice"}
        if http.path in {"/v1/check/lint", "/v1/check/workbook-build"}:
            return 200, {"exit": 0, "stdout": "ok\n", "stderr": "", "files": {}, **self.check}
        if http.path == "/v1/admin/users":
            return 200, {"users": [{"id": "42", "login": "alice", "added": "2026-12-29T00:00:00.000Z"}]}
        if http.path == "/v1/admin/allow":
            return 200, {"allowed": {"id": "42", "login": json.loads(body)["login"]}}
        if http.path == "/v1/admin/revoke":
            return 404, {"code": "not_on_allowlist", "message": "That account is not on the allowlist."}
        return 404, {"code": "not_found", "message": "There is no such operation."}

    def token(self, form: dict[str, str]) -> tuple[int, dict[str, Any]]:
        if "grant_type" not in form:
            return 200, {}
        if form["grant_type"] == "authorization_code":
            digest = hashlib.sha256(form["code_verifier"].encode()).digest()
            if base64.urlsafe_b64encode(digest).rstrip(b"=").decode() != self.challenge:
                return 400, {"error": "invalid_grant", "error_description": "PKCE failed"}
        elif form["refresh_token"] != self.valid_refresh:
            return 400, {"error": "invalid_grant", "error_description": "Access was revoked"}
        return 200, {"access_token": self.valid_access, "refresh_token": self.valid_refresh, "expires_in": 900}
