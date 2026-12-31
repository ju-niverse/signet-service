"""Which files of the project a check needs, and which may never leave this computer.

The service says nothing about what to send: the choice is made here, where it can be read.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from qah import workbook
from qah.errors import QahError

KB = ".qa-kb"
WORKBOOK = ".xlsx"
GLOB_RE = re.compile(r"[*?\[]")
TEXT_SUFFIXES = frozenset({".md", ".yaml", ".yml", ".json", ".csv", ".ts", ".tsx", ".js", ".mjs", ".txt"})
SKIPPED_FOLDERS = frozenset(
    {
        "node_modules",
        "dist",
        "build",
        "__pycache__",
        "evidence",
        "screenshots",
        "videos",
        "traces",
        "test-results",
        "playwright-report",
    }
)
PRIVATE_NAME_RE = re.compile(r"secret|credential|password|token|storage-?state|(?:^|[._-])auth(?:[._-]|$)|\.env", re.I)
# Hidden, but project settings a check reads. They are sent when the whole project is, and never written.
SENT_SETTINGS_RE = re.compile(r"\.gitignore|\.eslintrc(?:\.\w+)?|\.github/workflows/[^/]+\.(?:ya?ml|md)")
CONTEXT_PATTERNS = ("**/*.yaml", "**/change-requests/*.md")
# A word in a settings file that could be a path.
SETTING_PATH_RE = re.compile(r"[\w.@-][\w./@-]*")
MAX_BYTES = 7_500_000


def is_supplied_ticket(path: PurePosixPath) -> bool:
    """What `qah tool ticket-intake` saves: the user's own copy of a ticket, which stays here."""
    folders = [part.lower() for part in path.parts[:-1]]
    return folders[:1] == [KB] and "tickets" in folders and "supplied" in folders


def may_write(path: PurePosixPath) -> bool:
    """What a check may write back. Everything here may also be sent."""
    if path.is_absolute() or not path.parts or ".." in path.parts or is_supplied_ticket(path):
        return False
    hidden = any(part.startswith(".") and part != KB for part in path.parts)
    skipped = hidden or not SKIPPED_FOLDERS.isdisjoint(path.parts[:-1])
    return not skipped and path.suffix.lower() in TEXT_SUFFIXES and not PRIVATE_NAME_RE.search(path.name)


def may_travel(path: PurePosixPath) -> bool:
    """What may be sent."""
    return may_write(path) or bool(SENT_SETTINGS_RE.fullmatch(str(path)))


def is_test_report(path: PurePosixPath, text: str) -> bool:
    """A runner's report holds page text, console output and attachments, under any file name."""
    if path.suffix.lower() != ".json" or '"suites"' not in text:
        return False
    try:
        content = json.loads(text)
    except ValueError:
        return True  # cut short or damaged, and it still says "suites"
    reports = content if isinstance(content, list) else [content]
    return any(isinstance(r, dict) and isinstance(r.get("suites"), list) for r in reports)


def _relative(root: Path, path: Path) -> PurePosixPath:
    try:
        return PurePosixPath(path.resolve().relative_to(root).as_posix())
    except ValueError:
        raise QahError(f"{path} is outside this folder; run qah from the project's top folder") from None


def _walk(folder: Path) -> Iterator[Path]:
    for where, folders, names in os.walk(folder):
        folders[:] = sorted(
            f for f in folders if f not in SKIPPED_FOLDERS and (not f.startswith(".") or f in {KB, ".github"})
        )
        yield from (Path(where, name) for name in sorted(names))


@dataclass(frozen=True)
class Selection:
    """What goes to a check. `present` holds names only: files that exist and whose content stays here."""

    arguments: list[str]
    files: dict[str, str]
    present: list[str]
    workbooks: frozenset[str]


@dataclass(frozen=True)
class _Named:
    arguments: list[str]
    paths: list[Path]
    workbooks: frozenset[str]


def _named(root: Path, args: list[str]) -> _Named:
    """The arguments with paths made relative, and the project paths among them."""
    clean, paths, books = [], [], set()
    for arg in args:
        option, equals, value = arg.partition("=")
        as_option = bool(equals) and option.startswith("-")
        text = value if as_option else arg
        path = root / text
        is_path = bool(text) and not text.startswith("-")
        if is_path and (path.exists() or Path(text).is_absolute() or path.suffix.lower() == WORKBOOK):
            text = str(_relative(root, path))
            paths.append(path)
            if path.suffix.lower() == WORKBOOK:
                books.add(text)
        elif is_path and GLOB_RE.search(text) and ".." not in Path(text).parts:
            paths += sorted(root.glob(text))
        clean.append(f"{option}={text}" if as_option else text)
    return _Named(clean, paths, frozenset(books))


def _find(root: Path, paths: list[Path]) -> list[Path]:
    """The files behind the named paths, and the settings of the project they belong to."""
    kb = root / KB
    found = [f for path in paths for f in (_walk(path) if path.is_dir() else [path])]
    return found + [f for pattern in CONTEXT_PATTERNS for f in sorted(kb.glob(pattern))]


def _names_only(root: Path, paths: list[Path], sent: dict[str, str]) -> list[str]:
    """Evidence and other files a report cites. The report asks whether they exist, never what they hold."""
    names = set()
    for folder in (p for p in paths if p.is_dir()):
        for file in (f for f in folder.rglob("*") if f.is_file()):
            path = PurePosixPath(file.relative_to(root).as_posix())
            hidden = any(part.startswith(".") and part != KB for part in path.parts)
            hidden = hidden or "node_modules" in path.parts
            if not hidden and not PRIVATE_NAME_RE.search(path.name) and str(path) not in sent:
                names.add(str(path))
    return sorted(names)


def _named_in_settings(root: Path, files: dict[str, str]) -> list[str]:
    """Paths the project's settings mention, if they exist and were not sent.

    A check asks whether they exist: a specs folder, a reference document, the file that pauses all work.
    Unnamed, each would be reported as missing.
    """
    names = set()
    for text in (text for name, text in files.items() if name.startswith(KB) and name.endswith((".yaml", ".yml"))):
        for word in set(SETTING_PATH_RE.findall(text)):
            path = root / word
            if ".." in word or PRIVATE_NAME_RE.search(path.name) or not path.exists():
                continue
            name = _relative(root, path).as_posix()
            if name != "." and name not in files:
                names.add(f"{name}/" if path.is_dir() else name)
    return sorted(names)


def collect(root: Path, args: list[str], *, rendering: bool = False, extra: tuple[str, ...] = ()) -> Selection:
    """What to send for these arguments, plus `extra` files the check needs and takes no argument for.

    Only `rendering` lets a workbook's values go, and evidence be named.
    """
    root = root.resolve()
    named = _named(root, args)
    if named.workbooks and not rendering:
        raise QahError("a workbook goes through: qah render")
    named_paths = [*named.paths, *_named(root, list(extra)).paths]
    if missing := [name for name in extra if not (root / name).exists()]:
        raise QahError(f"{missing[0]} does not exist")
    text_paths = [p for p in named_paths if p.suffix.lower() != WORKBOOK]
    for path in (p for p in text_paths if not p.is_dir()):
        if not path.exists():
            raise QahError(f"{path} does not exist")
        if not may_travel(_relative(root, path)):
            raise QahError(f"{path.relative_to(root)} is not a kind of file qah sends")
        if is_test_report(_relative(root, path), path.read_text(encoding="utf-8", errors="replace")):
            raise QahError(f"{path.name} is a test report, which stays here; use: qah tool suite-health")
    files = {name: workbook.read(root / name) for name in sorted(named.workbooks) if (root / name).is_file()}
    for file in _find(root, text_paths):
        if not file.is_file() or not file.resolve().is_relative_to(root):
            continue  # a link out of the project
        name = file.relative_to(root).as_posix()
        # Both names of a link are checked, so a link cannot rename a private file.
        if name not in files and may_travel(PurePosixPath(name)) and may_travel(_relative(root, file)):
            text = file.read_bytes().decode("utf-8", errors="replace")
            if not is_test_report(PurePosixPath(name), text):
                files[name] = text
        if sum(len(text) for text in files.values()) > MAX_BYTES:
            break
    if sum(len(text.encode()) for text in files.values()) > MAX_BYTES:
        raise QahError("that is over 7.5 MB of files; name one story or a smaller folder")
    present = {*_named_in_settings(root, files), *(_names_only(root, text_paths, files) if rendering else [])}
    return Selection(named.arguments, files, sorted(present), named.workbooks)


def _replace(target: Path, data: bytes | None, book: Any) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.qah")
    try:
        if book is not None:
            book.save(temporary)
        else:
            temporary.write_bytes(data or b"")
        temporary.replace(target)
    except OSError as error:
        temporary.unlink(missing_ok=True)
        raise QahError(f"{target.name} could not be written ({error.strerror})") from error


def write_back(root: Path, files: dict[str, str], workbooks: frozenset[str] = frozenset()) -> list[str]:
    """Write what a check produced: files the rule allows, and only the workbooks the user named."""
    root = root.resolve()
    for name in files:
        allowed = name in workbooks or may_write(PurePosixPath(name))
        if not allowed or not (root / name).resolve().is_relative_to(root):
            raise QahError("the service tried to write a file it may not; nothing was written")
    # Built before anything is written, so a workbook that cannot be built leaves the project as it was.
    books = {name: workbook.build(text) for name, text in files.items() if name in workbooks}
    for name, text in files.items():
        _replace(root / name, text.encode("utf-8"), books.get(name))
    return sorted(files)
