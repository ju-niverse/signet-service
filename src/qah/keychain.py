"""The operating system's keychain, through the tool each system ships.

There is no fallback to a file: a token on disk is what this module exists to avoid.
"""

from __future__ import annotations

import shutil
import subprocess
import sys

from qah.errors import QahError

SERVICE = "qah"
SECURITY = "/usr/bin/security"
MACOS_NOT_FOUND = 44


def _run(command: list[str], *, stdin: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, input=stdin, capture_output=True, text=True, check=False)


def _is_macos() -> bool:
    return sys.platform == "darwin"


def _secret_tool() -> str:
    tool = shutil.which("secret-tool")
    if not tool:
        raise QahError("secret-tool is missing; install libsecret (Debian, Ubuntu: apt install libsecret-tools)")
    return tool


def load(account: str) -> str | None:
    if _is_macos():
        found = _run([SECURITY, "find-generic-password", "-s", SERVICE, "-a", account, "-w"])
        missing = found.returncode == MACOS_NOT_FOUND
    else:
        found = _run([_secret_tool(), "lookup", "service", SERVICE, "account", account])
        # Both "no such item" and "no keyring" exit 1; only the second says anything.
        missing = found.returncode == 1 and not found.stderr.strip()
    if missing:
        return None
    if found.returncode != 0:
        raise QahError("the keychain could not be read; unlock it and try again")
    return found.stdout.removesuffix("\n")


def save(account: str, secret: str) -> None:
    # Always through stdin: command-line arguments are visible to every process on the machine.
    if _is_macos():
        line = f'add-generic-password -U -s "{SERVICE}" -a "{account}" -X {secret.encode().hex()}\n'
        _run([SECURITY, "-i"], stdin=line)
    else:
        _run([_secret_tool(), "store", "--label=qah", "service", SERVICE, "account", account], stdin=secret)
    # `security -i` exits 0 even when the command inside it failed.
    if load(account) != secret:
        raise QahError("the keychain did not save the session; unlock it and try again")


def delete(account: str) -> None:
    if _is_macos():
        _run([SECURITY, "delete-generic-password", "-s", SERVICE, "-a", account])
    else:
        _run([_secret_tool(), "clear", "service", SERVICE, "account", account])
    if load(account) is not None:
        raise QahError("the keychain did not remove the session; unlock it and try again")
