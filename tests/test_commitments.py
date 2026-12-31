"""What SECURITY.md promises about connections, checked in the code."""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "src" / "qah"
CAN_CONNECT = {"urllib.request", "http.client", "socket", "ssl", "ftplib", "smtplib", "asyncio", "requests", "httpx"}


# A file lock records which computer holds it. That reads a name and opens no connection.
HARMLESS = "socket.gethostname"


def opens_a_connection(path: Path) -> bool:
    text = path.read_text(encoding="utf-8")
    needed = imported(path) & CAN_CONNECT
    if needed == {"socket"}:
        return "from socket" in text or text.count("socket.") != text.count(HARMLESS)
    return bool(needed)


def imported(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            names |= {node.module, *(f"{node.module}.{alias.name}" for alias in node.names)}
    return names


class CommitmentTests(unittest.TestCase):
    def test_only_one_file_can_connect_to_anything(self) -> None:
        found = {p.relative_to(SOURCE).as_posix() for p in SOURCE.rglob("*.py") if opens_a_connection(p)}
        self.assertEqual(found, {"service.py"})

    def test_the_promises_are_still_written_down(self) -> None:
        text = " ".join((ROOT / "SECURITY.md").read_text(encoding="utf-8").split())
        for promise in ("never connects to your Jira", "never asks for a Jira password or token", "full text"):
            self.assertIn(promise, text)
