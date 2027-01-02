"""Talking to the service: its address, the saved session, and signed requests."""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

from qah import __version__, keychain
from qah.errors import QahError, SignedOut, Unreachable, printable
from qah.tools._common import LockTimeout, kb_lock

TIMEOUT_SECONDS = 20.0
EXPIRY_MARGIN_SECONDS = 30
MAX_REPLY_BYTES = 8 * 1024 * 1024
UNAUTHORIZED = 401
TOO_MANY_REQUESTS = 429
# The service counts requests per minute, so these add up to just over one.
BUSY_PAUSES_SECONDS = (5, 10, 20, 30)
LOOPBACK = {"localhost", "127.0.0.1"}
ADDRESS_RE = re.compile(r"https?://[A-Za-z0-9.-]+(?::[0-9]{1,5})?")
NO_ADDRESS = "no service address is set; run: qah login --service https://<address>"

Reply = dict[str, Any]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib resends the Authorization header to wherever a redirect points."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def clean_address(address: str) -> str:
    trimmed = address.strip().removesuffix("/")
    if not ADDRESS_RE.fullmatch(trimmed):
        raise QahError("the service address must look like https://name.example, with no path")
    parts = urlsplit(trimmed)
    if parts.scheme != "https" and parts.hostname not in LOOPBACK:
        raise QahError("the service address must start with https://")
    return trimmed


def _config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    return (Path(base) if base else Path.home() / ".config") / "qah" / "config.json"


def remember(address: str) -> None:
    path = _config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"service": address}) + "\n", encoding="utf-8")


def current_address() -> str:
    if from_env := os.environ.get("QAH_SERVICE"):
        return clean_address(from_env)
    path = _config_path()
    if not path.exists():
        raise QahError(NO_ADDRESS)
    try:
        return clean_address(json.loads(path.read_text(encoding="utf-8"))["service"])
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise QahError(f"{path} is damaged; run: qah login --service https://<address>") from error


def send(
    address: str, path: str, *, token: str = "", form: dict[str, str] | None = None, body: object = None
) -> tuple[int, Reply]:
    """One request. Any HTTP status is an answer; no answer at all raises Unreachable."""
    headers = {"Accept": "application/json", "User-Agent": f"qah/{__version__}"}
    data = None
    if form is not None:
        data = urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        # Escaped as \u sequences, Vietnamese or Chinese text would triple in size and hit the limit.
        data = json.dumps(body, ensure_ascii=False).encode("utf-8", errors="replace")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(address + path, data=data, headers=headers)
    try:
        with _opener.open(request, timeout=TIMEOUT_SECONDS) as response:
            status, raw = response.status, response.read(MAX_REPLY_BYTES)
    except urllib.error.HTTPError as error:
        with error:
            status, raw = error.code, error.read(MAX_REPLY_BYTES)
    except (urllib.error.URLError, OSError) as error:
        reason = printable(getattr(error, "reason", error))
        raise Unreachable(f"could not reach {address} ({reason})") from error
    try:
        reply = json.loads(raw) if raw else {}
    except ValueError:
        reply = None
    if not isinstance(reply, dict):
        raise Unreachable(f"{address} answered {status} with something that is not a signet reply")
    return status, reply


def is_ok(status: int) -> bool:
    return 200 <= status < 300


def explain(status: int, reply: Reply) -> str:
    text = reply.get("message") or reply.get("error_description") or reply.get("error")
    return printable(text) if text else f"the service answered {status}"


@dataclass(frozen=True)
class Session:
    address: str
    client_id: str
    access_token: str
    refresh_token: str
    expires_at: float

    def save(self) -> None:
        keychain.save(self.address, json.dumps(asdict(self)))

    @staticmethod
    def load(address: str) -> Session:
        saved = keychain.load(address)
        if saved is None:
            raise SignedOut("you are not signed in; run: qah login")
        try:
            return Session(**json.loads(saved))
        except (ValueError, TypeError) as error:
            raise SignedOut("the saved session is damaged; run: qah login") from error

    def with_tokens(self, reply: Reply) -> Session:
        try:
            return replace(
                self,
                access_token=str(reply["access_token"]),
                refresh_token=str(reply["refresh_token"]),
                expires_at=time.time() + float(reply["expires_in"]),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise Unreachable("the service sent an incomplete sign-in reply; try again") from error

    def is_old(self) -> bool:
        return self.expires_at - EXPIRY_MARGIN_SECONDS < time.time()

    def refreshed(self) -> Session:
        form = {"grant_type": "refresh_token", "refresh_token": self.refresh_token, "client_id": self.client_id}
        status, reply = send(self.address, "/oauth/token", form=form)
        if reply.get("error") in {"invalid_grant", "invalid_client"}:
            raise SignedOut("your session ended or your access was removed; run: qah login")
        if not is_ok(status):
            raise QahError(explain(status, reply))
        renewed = self.with_tokens(reply)
        renewed.save()
        return renewed


def _renewed(old: Session) -> Session:
    """The session to use instead of `old`. Of several commands at once, only the first renews it.

    Each renewal replaces the refresh token, so two of them leave one command's token dead, and
    whichever is saved last decides whether the user has to sign in again.
    """
    try:
        with kb_lock(_config_path().parent, "session", purpose="renew the sign-in"):
            saved = Session.load(old.address)
            replaced = saved.access_token != old.access_token
            return saved if replaced and not saved.is_old() else saved.refreshed()
    except LockTimeout as error:
        raise QahError("another qah command is still renewing the sign-in; try again") from error


def _patiently(session: Session, path: str, body: object) -> tuple[int, Reply]:
    """One request, repeated while the service says that it had too many. An epic asks once per story."""
    status, reply = send(session.address, path, token=session.access_token, body=body)
    for pause in BUSY_PAUSES_SECONDS:
        if status != TOO_MANY_REQUESTS:
            break
        print(f"the service is busy; trying again in {pause} seconds", file=sys.stderr)
        time.sleep(pause)
        status, reply = send(session.address, path, token=session.access_token, body=body)
    return status, reply


def call(path: str, body: object = None) -> Reply:
    """A signed request to the current service, renewing the session when it has to."""
    session = Session.load(current_address())
    if session.is_old():
        session = _renewed(session)
    status, reply = _patiently(session, path, body)
    if status == UNAUTHORIZED:
        session = _renewed(session)
        status, reply = _patiently(session, path, body)
    if not is_ok(status):
        raise QahError(explain(status, reply))
    return reply
