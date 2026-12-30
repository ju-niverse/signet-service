"""Checks this computer's setup. Each failure names the command that fixes it."""

from __future__ import annotations

from dataclasses import dataclass

from qah import __version__, service
from qah.errors import QahError, SignedOut, Unreachable, printable

UPGRADE = "run: pipx upgrade siignet"


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str


def _version_tuple(version: object) -> tuple[int, ...]:
    return tuple(int(part) for part in str(version).split("."))


def _client_check(reply: service.Reply) -> Check:
    try:
        minimum, latest = reply["client"]["minimum"], reply["client"]["latest"]
        too_old = _version_tuple(__version__) < _version_tuple(minimum)
        behind = _version_tuple(__version__) < _version_tuple(latest)
    except (KeyError, TypeError, ValueError):
        return Check("client", False, f"{__version__}, but the service did not say which versions it supports")
    if too_old:
        return Check("client", False, f"{__version__} is older than {printable(minimum)}, the minimum; {UPGRADE}")
    if behind:
        return Check("client", True, f"{__version__}; {printable(latest)} is available, {UPGRADE}")
    return Check("client", True, __version__)


def run() -> list[Check]:
    """Stops at the first failure that would make the later checks meaningless."""
    try:
        address = service.current_address()
    except QahError as error:
        return [Check("service", False, str(error))]
    try:
        reply = service.call("/v1/version")
    except Unreachable as error:
        return [Check("service", False, f"{error}; check the connection, then run: qah doctor")]
    except SignedOut as error:
        return [Check("sign-in", False, str(error))]
    except QahError as error:
        return [Check("access", False, str(error))]
    where = f"{address} ({printable(reply.get('line', '?'))}, playbook {printable(reply.get('playbook', '?'))})"
    return [
        Check("service", True, where),
        Check("sign-in", True, printable(reply.get("user", "?"))),
        _client_check(reply),
    ]
