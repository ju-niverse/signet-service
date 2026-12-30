"""Signing in through the browser: OAuth 2.1 with PKCE and a one-time listener on this computer."""

from __future__ import annotations

import base64
import hashlib
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from qah import keychain, service
from qah.errors import QahError, SignedOut, printable

WAIT_SECONDS = 300.0
POLL_SECONDS = 0.05
SCOPE = "signet"
CALLBACK = "/callback"
DONE_PAGE = (
    b"<!doctype html><meta charset=utf-8><title>qah</title><p>You can close this tab and go back to the terminal."
)


class _Listener(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, state: str) -> None:
        super().__init__(("127.0.0.1", 0), _Callback)
        self.state = state
        self.answer: dict[str, str] = {}
        self.answered = threading.Event()

    @property
    def redirect_uri(self) -> str:
        return f"http://127.0.0.1:{self.server_port}{CALLBACK}"


class _Callback(BaseHTTPRequestHandler):
    server: _Listener

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        # Any web page can make the browser request this address, so only the matching state counts.
        ours = url.path == CALLBACK and secrets.compare_digest(
            query.get("state", "").encode(), self.server.state.encode()
        )
        self.send_response(200 if ours else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        if ours and not self.server.answered.is_set():
            self.wfile.write(DONE_PAGE)
            self.server.answer = query
            self.server.answered.set()

    def log_message(self, format: str, *args: Any) -> None:
        """The default writes the request line, which holds the sign-in code, to stderr."""


def _register(address: str, redirect_uri: str) -> str:
    client = {"client_name": "qah", "redirect_uris": [redirect_uri], "token_endpoint_auth_method": "none"}
    status, reply = service.send(address, "/oauth/register", body=client)
    if not service.is_ok(status) or not isinstance(reply.get("client_id"), str):
        raise QahError(service.explain(status, reply))
    return str(reply["client_id"])


def _ask_browser(address: str, client_id: str, listener: _Listener, verifier: str, open_browser: bool) -> str:
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    query = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": listener.redirect_uri,
        "scope": SCOPE,
        "state": listener.state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    url = f"{address}/authorize?{urlencode(query)}"
    print(f"Sign in in your browser. If it does not open, visit:\n\n  {url}\n", flush=True)
    if open_browser:
        webbrowser.open(url)
    if not listener.answered.wait(WAIT_SECONDS):
        raise QahError("sign-in timed out; run: qah login")
    if "code" not in listener.answer:
        reason = listener.answer.get("error_description") or listener.answer.get("error") or "no reason given"
        raise QahError(f"sign-in was refused: {printable(reason)}")
    return listener.answer["code"]


def login(address: str, *, open_browser: bool = True) -> str:
    """Signs in, saves the session and returns the GitHub username."""
    verifier = secrets.token_urlsafe(48)
    with _Listener(secrets.token_urlsafe(24)) as listener:
        threading.Thread(target=listener.serve_forever, args=(POLL_SECONDS,), daemon=True).start()
        try:
            client_id = _register(address, listener.redirect_uri)
            code = _ask_browser(address, client_id, listener, verifier, open_browser)
        finally:
            listener.shutdown()
        form = {
            "grant_type": "authorization_code",
            "client_id": client_id,
            "redirect_uri": listener.redirect_uri,
            "code": code,
            "code_verifier": verifier,
        }
    status, reply = service.send(address, "/oauth/token", form=form)
    if not service.is_ok(status):
        raise QahError(service.explain(status, reply))
    session = service.Session(address, client_id, "", "", 0).with_tokens(reply)
    session.save()
    service.remember(address)
    status, reply = service.send(address, "/v1/version", token=session.access_token)
    if not service.is_ok(status):
        raise QahError(service.explain(status, reply))
    return printable(reply.get("user", ""))


def logout(address: str) -> bool:
    """Forgets the session here. Returns whether the service also ended it."""
    try:
        session = service.Session.load(address)
    except SignedOut:
        keychain.delete(address)
        return True
    keychain.delete(address)
    form = {"token": session.refresh_token, "token_type_hint": "refresh_token", "client_id": session.client_id}
    try:
        status, _ = service.send(address, "/oauth/token", form=form)
    except QahError:
        return False
    return service.is_ok(status)
