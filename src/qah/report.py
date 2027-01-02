"""Where the work stands, read from the project's own files. Nothing is sent."""

from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass, replace
from pathlib import Path

from qah import epic_file, report_page, run
from qah.errors import QahError, printable

FOLDER = "reports"
STAGES = (
    ("Ticket", ("spec.md",)),
    ("Claims", ("claims.json", "gaps.md", "risk-register.md")),
    ("Questions", ("questions.md",)),
    ("Requirements", ("requirements.md",)),
    ("Test cases", ("rbt-analysis.md", "testcases.md")),
    ("Execution", ("test-execution-log.md",)),
    ("Results", ("metrics.md",)),
)
SIGNED, WRITTEN, DRAFT, TODO = "signed", "written", "draft", "todo"
TITLE_RE = re.compile(r"^(?:title|summary):[ \t]*[\"']?(.+?)[\"']?[ \t]*$", re.M)
BLOCK_RE = re.compile(r"^(?=## Q-)", re.M)
PART_RE = re.compile(r"^(?=### Q\d)", re.M)
# Of the eight questions about an item, the ones without which no test case can be written.
HOLDING_RE = re.compile(r"### Q[347]\b")
UNKNOWN_RE = re.compile(r"answer:[ \t]*`?UNKNOWN", re.I)
STALE_RE = re.compile(r"\*\*stale:\*\*[ \t]*true", re.I)
BLOCKER_RE = re.compile(r"\*\*blocker:\*\*[ \t]*true", re.I)
ACCEPT_RE = re.compile(r"^accept_gaps:[ \t]*\n((?:[ \t]+.*\n|- .*\n)*)", re.M)
ACCEPTED_ITEM_RE = re.compile(r"\bitem:[ \t]*[\"']?(Q-[\w.-]+)")
CASE_RE = re.compile(r"^## TC-", re.M)
CLOSED = frozenset({"confirmed", "silent", "implemented", "settled", "skipped"})
BLANK = "<NEEDS_DATA>"


@dataclass(frozen=True)
class Asked:
    item: str
    text: str
    owner: str
    blocking: bool
    deferred: bool = False  # the user accepted that it stays open


@dataclass(frozen=True)
class Story:
    key: str
    title: str
    folder: str
    stages: tuple[str, ...]
    files: tuple[str, ...]
    criteria: int
    gaps: tuple[tuple[str, str, str, str], ...]
    asked: tuple[Asked, ...]
    cases: int
    blanks: int
    held: str | None = None
    notes: tuple[str, ...] = ()

    @property
    def blocking(self) -> int:
        """Items that hold the story, however many of their questions are open."""
        return len({a.item for a in self.waiting if a.blocking})

    @property
    def waiting(self) -> tuple[Asked, ...]:
        return tuple(a for a in self.asked if not a.deferred)

    @property
    def stage(self) -> int:
        """The stage it is in: the last with a draft, or else the first that is not signed off."""
        drafts = [n for n, state in enumerate(self.stages, 1) if state == DRAFT]
        return (
            max(drafts)
            if drafts
            else next((n for n, s in enumerate(self.stages, 1) if s not in (SIGNED, WRITTEN)), len(STAGES))
        )

    def needs(self) -> list[str]:
        """What only the user can do, most pressing first."""
        if self.held:
            return [f"Stopped: {self.held}"]
        drafts = [name for (name, _), state in zip(STAGES, self.stages, strict=True) if state == DRAFT]
        rest = len({a.text for a in self.waiting} - {a.text for a in self.waiting if a.blocking})
        counted = (
            (len(self.notes), "remark", ""),
            (self.blocking, "blocking question", ""),
            (rest, "other open question" if self.blocking else "open question", ""),
            (self.blanks, "blank", " in the test cases"),
        )
        needed = [f"{count} {_plural(word, count)}{where}" for count, word, where in counted if count]
        # Neither can be signed off as it is, so do not ask for it.
        waiting = self.blocking or self.blanks
        return needed + ([f"Read and sign off: {', '.join(drafts)}"] if drafts and not waiting else [])


def _plural(word: str, count: int) -> str:
    return word if count == 1 else f"{word}s"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""


def _state(names: tuple[str, ...], found: dict[str, str]) -> str:
    # The results file has no sign-off: being there finishes the stage, and nobody signed it.
    if names == ("metrics.md",) and "metrics.md" in found:
        return WRITTEN
    if all(found.get(name) == "signed-off" for name in names):
        return SIGNED
    return DRAFT if any(name in found for name in names) else TODO


def _claims(folder: Path) -> int:
    try:
        content = json.loads(_text(folder / "claims.json") or "{}")
        return len(content.get("acceptance_criteria") or [])
    except (ValueError, AttributeError, TypeError):
        return 0


def _gaps(text: str) -> tuple[tuple[str, str, str, str], ...]:
    """Open rows of the tables in gaps.md: id, what it concerns, status, evidence."""
    rows, columns = [], None
    for line in text.splitlines():
        cells = [c.replace("`", "").strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
        if not line.lstrip().startswith("|"):
            columns = None
        elif columns is None:
            columns = {name.lower(): n for n, name in enumerate(cells)}
        elif {"id", "status"} <= columns.keys() and not set(line) <= set("|-: "):
            picked = [cells[columns[c]] if c in columns and columns[c] < len(cells) else "" for c in _GAP]
            if picked[2].lower() not in CLOSED:
                rows.append((picked[0], picked[1], picked[2], picked[3]))
    return tuple(rows)


_GAP = ("id", "claim_ref", "status", "evidence")


def _field(part: str, name: str) -> str:
    found = re.search(rf"^- {name}:[ \t]*(.+)$", part, re.M)
    return found.group(1).strip() if found else ""


def _asked(text: str) -> tuple[Asked, ...]:
    found = []
    for block in BLOCK_RE.split(text):
        if not block.startswith("## Q-") or STALE_RE.search(block):
            continue
        head = block.splitlines()[0].removeprefix("## ").replace("`", "")
        for part in PART_RE.split(block)[1:]:
            if UNKNOWN_RE.search(part):
                asks = _field(part, "question") or part.splitlines()[0].removeprefix("### ")
                owner = _field(part, "escalate_to").split("`")
                name = owner[1] if len(owner) > 1 else "".join(owner)
                holds = bool(BLOCKER_RE.search(block) and HOLDING_RE.match(part))
                known = name if name != "null" else ""
                found.append(Asked(head, asks, known, holds))
    return tuple(found)


def _plain(text: str) -> str:
    return " ".join(text.split()).lower()


def _deferred(asked: tuple[Asked, ...], questions: str, accepted: str) -> tuple[Asked, ...]:
    """Marks what the user accepted as open: a named item, or a question in the table of accepted gaps.

    The same question is often asked under several items, and one decision covers them all.
    """
    items = {
        i
        for text in (questions, accepted)
        for block in ACCEPT_RE.findall(text)
        for i in ACCEPTED_ITEM_RE.findall(block)
    }
    words = {_plain(a.text) for a in asked if a.item.split(" ")[0] in items}
    for line in accepted.splitlines():
        if line.lstrip().startswith("|"):
            words.add(_plain(line.strip().strip("|").split("|")[0]))
    return tuple(replace(a, deferred=_plain(a.text) in words) for a in asked)


def read_story(root: Path, current: run.Run, held: str | None = None, notes: tuple[str, ...] = ()) -> Story:
    folder = root / current.story if current.story else None
    found = run.statuses(folder) if folder and folder.is_dir() else {}
    where = folder if folder else root / run.KB / "none"
    head = _text(where / "spec.md").partition("\n---")[0]
    cases = _text(where / "testcases.md").partition("\n---\n")[2]
    title = TITLE_RE.search(head)
    questions = _text(where / "questions.md")
    return Story(
        key=current.name.upper(),
        title=title.group(1) if title else "",
        folder=current.story or "",
        stages=tuple(_state(names, found) for _, names in STAGES),
        files=tuple(sorted(found)),
        criteria=_claims(where),
        gaps=_gaps(_text(where / "gaps.md")),
        asked=_deferred(_asked(questions), questions, _text(where / "accepted-gaps.md")),
        cases=len(CASE_RE.findall(cases)),
        blanks=cases.count(BLANK),
        held=held,
        notes=notes,
    )


def make(root: Path, name: str) -> str:
    """Writes the page, and returns the short table for the chat."""
    if epic_file.exists(root, name):
        group = epic_file.load(root, name)
        runs = [run.find(root, story) for story in group.stories]
        stories = [read_story(root, r, group.held.get(r.name), group.notes.get(r.name, ())) for r in runs]
        title, file = f"Epic {group.name.upper()}", group.name
    else:
        single = run.find(root, name)
        stories, title, file = [read_story(root, single)], single.name.upper(), single.name
    target = root / run.KB / FOLDER / f"{file}.html"
    made = dt.datetime.now().astimezone().strftime("%d %b %Y, %H:%M")
    try:
        target.parent.mkdir(exist_ok=True)
        target.write_text(report_page.render(title, stories, [n for n, _ in STAGES], made), encoding="utf-8")
    except OSError as error:
        raise QahError(f"{target} could not be written ({error.strerror})") from error
    return table(stories) + f"\n\nFull report, on this computer only: {target}"


def table(stories: list[Story]) -> str:
    """Stories that stand alike share a row."""
    alike: dict[tuple[str, str], list[str]] = {}
    for story in stories:
        place = f"{story.stage}. {STAGES[story.stage - 1][0]}"
        alike.setdefault((place, "; ".join(story.needs()) or "Nothing"), []).append(story.key)
    rows = [f"| {', '.join(keys)} | {place} | {_cell(needs)} |" for (place, needs), keys in alike.items()]
    return "\n".join(["| Story | Stage | Needs you |", "| --- | --- | --- |", *rows])


def _cell(text: str) -> str:
    return printable(text).replace("|", "\\|")
