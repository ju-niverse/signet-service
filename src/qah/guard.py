"""The write guard: asks the service whether the project's policy allows a write, before it happens.

Claude Code runs it as a hook on every file write while a run is under way in the project. It fails closed for
the pipeline's own folder: when the service cannot answer, nothing under `.qa-kb/` is written. For the rest of
the project it lets the write through, because losing the connection should not stop somebody's other work.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from qah import project, run, service
from qah.errors import QahError, printable_lines

CHECK = "/v1/check/gate-policy"
REFUSED = 1
# Claude Code lets a write through when its hook takes too long, so qah has to give up first. One answer can take
# four requests: two tries, each with a renewed session. hooks.json allows more than four of these.
HOOK_REQUEST_SECONDS = 10.0


@dataclass(frozen=True)
class Verdict:
    allowed: bool
    reason: str = ""


def judge(root: Path, path: Path, reingest: str | None = None) -> Verdict:
    """Whether this write may happen. A path outside the project is not the project's business."""
    root = root.resolve()
    target = path if path.is_absolute() else root / path
    if not target.resolve().is_relative_to(root):
        return Verdict(True)
    name = PurePosixPath(target.resolve().relative_to(root).as_posix())
    if name.parts[:2] == (run.KB, run.RUNS):
        return Verdict(False, "qah keeps this file itself; use qah next")
    inside = name.parts[:1] == (run.KB,)
    try:
        return _ask(root, str(name), reingest, send=inside)
    except QahError as error:
        return (
            Verdict(False, f"{error}; until that is fixed nothing under {run.KB}/ is written")
            if inside
            else Verdict(True)
        )


def _ask(root: Path, name: str, reingest: str | None, *, send: bool) -> Verdict:
    extra = [n for n in ([name] if send else []) + ([reingest] if reingest else []) if _can_be_sent(root, n)]
    chosen = project.collect(root, [], extra=tuple(extra))
    # A file that exists and is not sent is named, so the policy can tell an edit from a new file.
    present = {*chosen.present, *([name] if (root / name).exists() and name not in chosen.files else [])}
    arguments = ["check", "--writing", name, *(["--reingest", reingest] if reingest else [])]
    reply = service.call(CHECK, {"args": arguments, "files": chosen.files, "present": sorted(present)})
    if reply["exit"] == 0:
        return Verdict(True)
    text = printable_lines(reply["stdout"] if reply["exit"] == REFUSED else reply["stderr"]).strip()
    return Verdict(False, text or "the project's policy refuses this write")


def _can_be_sent(root: Path, name: str) -> bool:
    return (root / name).is_file() and project.may_travel(PurePosixPath(name))


def from_hook(text: str) -> Verdict:
    """The answer for one tool call, as Claude Code describes it to a hook."""
    service.TIMEOUT_SECONDS = min(service.TIMEOUT_SECONDS, HOOK_REQUEST_SECONDS)
    try:
        call: dict[str, Any] = json.loads(text)
        root, given = Path(call["cwd"]), call["tool_input"]
        path = given.get("file_path") or given["notebook_path"]
    except (ValueError, KeyError, TypeError, AttributeError):
        return Verdict(False, "qah could not read what is about to be written")
    root = _project_of(root)
    return judge(root, Path(path), run.reingest_of(root, path))


def _project_of(folder: Path) -> Path:
    """The project's top folder: Claude Code may have changed into one below it."""
    return next((p for p in (folder, *folder.parents) if (p / run.KB / run.RUNS).is_dir()), folder)
