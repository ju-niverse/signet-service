"""Setting up a project: the settings files in `.qa-kb/` that every step reads.

The service supplies the blank files. The answers are filled in here, and are not sent.
"""

from __future__ import annotations

import re
import shutil
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from qah import service
from qah.errors import QahError

KB = ".qa-kb"
PLACEHOLDER = "REPLACE_ME"
NO_JIRA = "none"
# Folders of the knowledge base itself, so a product cannot take one of these names.
TAKEN = frozenset({"tickets", "change-requests", "metrics", "traces", "domain", "sources"})
# Evidence can hold a saved sign-in, and a run belongs to one person's computer.
IGNORED = "evidence/\n.qa-runs/\nreports/\n"


def _product(text: str) -> str | None:
    return text if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", text) and text.lower() not in TAKEN else None


def _key(text: str) -> str | None:
    return text.upper() if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]+", text) else None


def _name(text: str) -> str | None:
    return text if text.isprintable() and not set('"\\') & set(text) else None


def _host(text: str) -> str | None:
    if text.lower() == NO_JIRA:
        return NO_JIRA
    try:
        host = urlsplit(text if "://" in text else f"https://{text}").hostname or ""
    except ValueError:
        return None
    return host if re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host) and not re.search(r"[\s@]", text) else None


@dataclass(frozen=True)
class Question:
    option: str
    ask: str
    example: str
    read: Callable[[str], str | None]
    fills: tuple[str, ...] = ()


QUESTIONS = (
    Question("product", "Short name of the product under test, used as a folder name", "portal", _product),
    Question("key", "Jira project key", "PROJ", _key, ("REPLACE_ME_PROJECT_KEY",)),
    Question("name", "Project name, for report headers", "Acme Health", _name, ("REPLACE_ME_PROJECT_NAME",)),
    Question(
        "jira",
        f"Jira site, or {NO_JIRA} if Jira may not be connected",
        "acme.atlassian.net",
        _host,
        ("REPLACE_ME_SITE.atlassian.net",),
    ),
)


def _ask(question: Question) -> str:
    while True:
        try:
            answer = input(f"{question.ask} (such as {question.example}): ").strip()
        except EOFError:
            raise QahError("nothing was set up: the questions were not answered") from None
        if answer:
            return answer


def _answers(given: dict[str, str | None]) -> dict[str, str]:
    missing = [q for q in QUESTIONS if not (given.get(q.option) or "").strip()]
    if missing and not sys.stdin.isatty():
        raise QahError(f"also needed: {'; '.join(f'--{q.option} ({q.ask}, such as {q.example})' for q in missing)}")
    answers = {}
    for question in QUESTIONS:
        value = question.read((given.get(question.option) or "").strip() or _ask(question))
        if value is None:
            raise QahError(f"--{question.option} cannot be used as given: {question.ask}, such as {question.example}")
        answers[question.option] = value
    return answers


def _filled(name: str, answers: dict[str, str]) -> str:
    text = str(service.call(f"/v1/template/project/{name}.yaml")["text"])
    for question in QUESTIONS:
        answer = answers[question.option]
        value = "null" if (question.option, answer) == ("jira", NO_JIRA) else f'"{answer}"'
        for token in question.fills:
            text = text.replace(token, value)
    if PLACEHOLDER in text:
        raise QahError("the service needs an answer this version does not ask for; run: pipx upgrade siignet")
    return text


def _how_tickets_are_read(answers: dict[str, str]) -> str:
    if answers["jira"] != NO_JIRA:
        return ""
    return (
        "This project has no Jira connection, so you supply each ticket: export it from Jira as XML or Word, "
        "save the page, or paste its text when stage 1 asks. No Jira account is needed here.\n"
    )


def init(root: Path, given: dict[str, str | None]) -> str:
    """Write the settings, all of them or none."""
    kb = root / KB
    if kb.exists():
        raise QahError(f"this folder already has a {KB}/; nothing was changed")
    answers = _answers(given)
    config = f"{answers['product']}/config.yaml"
    files = {
        config: _filled("scope", answers),
        "repo.yaml": _filled("repo", answers),
        "gate.yaml": _filled("gate", answers),
        ".gitignore": IGNORED,
    }
    try:
        building = Path(tempfile.mkdtemp(prefix=f"{KB}-", dir=root))
    except OSError as error:
        raise QahError(f"{root} could not be written ({error.strerror})") from error
    try:
        building.chmod(0o755)  # mkdtemp makes a folder only its owner can open
        for name, text in files.items():
            (building / name).parent.mkdir(exist_ok=True)
            (building / name).write_text(text, encoding="utf-8")
        building.rename(kb)
    except OSError as error:
        shutil.rmtree(building, ignore_errors=True)
        raise QahError(f"{kb} could not be written ({error.strerror})") from error
    return (
        f"Set up {kb} with {', '.join(files)}.\n"
        f"Acceptance criteria are read from the ticket's description. If this project keeps them in another field, "
        f"change acceptance_criteria_field in {KB}/{config}.\n"
        f"{_how_tickets_are_read(answers)}"
        f"Next, run: qah start {answers['key']}-<number>"
    )
