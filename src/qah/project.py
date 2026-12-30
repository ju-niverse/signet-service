"""Which files of the project a check needs, and which may never leave this computer.

The service says nothing about what to send: the choice is made here, where it can be read.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from pathlib import Path, PurePosixPath

from qah.errors import QahError

KB = ".qa-kb"
TEXT_SUFFIXES = frozenset({".md", ".yaml", ".yml", ".json", ".csv", ".ts", ".tsx", ".js", ".mjs", ".txt"})
SKIPPED_FOLDERS = frozenset(
    {"node_modules", "dist", "build", "__pycache__", "evidence", "screenshots", "videos", "traces", "test-results"}
)
PRIVATE_NAME_RE = re.compile(r"secret|credential|password|token|storage-?state|(?:^|[._-])auth(?:[._-]|$)|\.env", re.I)
# Hidden, but project settings a check reads. They are sent when the whole project is, and never written.
SENT_SETTINGS_RE = re.compile(r"\.gitignore|\.eslintrc(?:\.\w+)?|\.github/workflows/[^/]+\.(?:ya?ml|md)")
CONTEXT_PATTERNS = ("**/*.yaml", "**/change-requests/*.md")
MAX_BYTES = 1_800_000


def may_write(path: PurePosixPath) -> bool:
    """What a check may write back. Everything here may also be sent."""
    if path.is_absolute() or not path.parts or ".." in path.parts:
        return False
    hidden = any(part.startswith(".") and part != KB for part in path.parts)
    skipped = hidden or not SKIPPED_FOLDERS.isdisjoint(path.parts[:-1])
    return not skipped and path.suffix.lower() in TEXT_SUFFIXES and not PRIVATE_NAME_RE.search(path.name)


def may_travel(path: PurePosixPath) -> bool:
    """What may be sent."""
    return may_write(path) or bool(SENT_SETTINGS_RE.fullmatch(str(path)))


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


def _named(root: Path, args: list[str]) -> tuple[list[str], list[Path]]:
    """The arguments with paths made relative, and the paths among them that exist."""
    clean, paths = [], []
    for arg in args:
        option, equals, value = arg.partition("=")
        text = value if equals and option.startswith("-") else arg
        path = root / text
        if text and not text.startswith("-") and path.exists():
            paths.append(path)
            text = str(_relative(root, path))
        elif Path(text).is_absolute():
            raise QahError(f"{text} does not exist")
        clean.append(f"{option}={text}" if equals and option.startswith("-") else text)
    return clean, paths


def collect(root: Path, args: list[str]) -> tuple[list[str], dict[str, str]]:
    """The arguments to send, and the text files behind them, keyed by path inside the project."""
    root = root.resolve()
    clean, paths = _named(root, args)
    for path in (p for p in paths if p.is_file()):
        if not may_travel(_relative(root, path)):
            raise QahError(f"{path.relative_to(root)} is not a kind of file qah sends")
    found = [f for path in paths for f in (_walk(path) if path.is_dir() else [path])]
    kb = root / KB
    found += [f for pattern in CONTEXT_PATTERNS for f in sorted(kb.glob(pattern))]
    files: dict[str, str] = {}
    size = 0
    for file in found:
        if not file.is_file() or not file.resolve().is_relative_to(root):
            continue  # a link out of the project
        name = file.relative_to(root)
        # Both names of a link are checked, so a link cannot rename a private file.
        if str(name) in files or not (may_travel(PurePosixPath(name)) and may_travel(_relative(root, file))):
            continue
        files[name.as_posix()] = text = file.read_bytes().decode("utf-8", errors="replace")
        size += len(text.encode())
        if size > MAX_BYTES:
            raise QahError("that is over 1.8 MB of files; name one story or a smaller folder")
    return clean, files


def write_back(root: Path, files: dict[str, str]) -> list[str]:
    """Write what a check produced. The service is not trusted to pick paths outside the rule."""
    root = root.resolve()
    targets = {name: root / name for name in files}
    for name, target in targets.items():
        if not may_write(PurePosixPath(name)) or not target.resolve().is_relative_to(root):
            raise QahError("the service tried to write a file it may not; nothing was written")
    for name, target in targets.items():
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".{target.name}.qah")
        temporary.write_bytes(files[name].encode("utf-8"))
        temporary.replace(target)
    return sorted(targets)
