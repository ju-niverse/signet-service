"""Several stories of one epic, worked through together.

Each story keeps its own run and its own sign-offs. This only asks for all of them at once, prints a card one time
for every story it applies to, and leaves behind a story that cannot go on.
"""

from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass, replace
from pathlib import Path

from qah import report, run, service
from qah.epic_file import Epic, exists
from qah.errors import QahError, printable, printable_lines

LAST_TOGETHER = 3  # requirements and test cases need reading one story at a time
SOURCE_RE = re.compile(r"in-chat:\d{4}-\d{2}-\d{2}")
SIGN = Path(__file__).parent / "tools" / "fm_status.py"
RULES = """Rules for an epic:
- Follow the card for each story in the list, and keep the stories apart. Read shared material, such as the epic, once.
- The user started the epic, and with that agreed to drafts being written for these stories: ticket copies, and files
  with `status: draft`. Where the card asks for approval of a draft, write it. Anything else still needs the user.
- Stage 1 and stage 2 are signed off together, after stage 2. Until then a finished draft of `spec.md` is enough.
- Compare the stories with each other too. Record a contradiction in the files of both, and with: {note}
- Do not report or ask per story. Record an open point where the card says, for the report.
- A story that cannot go on, whatever the reason: {hold}"""


@dataclass(frozen=True)
class Place:
    """Where one story stands."""

    run: run.Run
    reply: service.Reply

    @property
    def kind(self) -> str:
        return str(self.reply["kind"])


def _scope(root: Path, given: str | None) -> str:
    kb = root / run.KB
    if not kb.is_dir():
        raise QahError(f"this folder has no {run.KB}/; go to the project's top folder, or run: qah init")
    if given:
        folder = run.story_path(root, f"{run.KB}/{given.removeprefix(f'{run.KB}/')}")
        if not (root / folder / "config.yaml").is_file():
            raise QahError(f"{folder} holds no config.yaml, so it is not a scope")
        return folder
    found = sorted(
        p.parent.relative_to(root).as_posix() for p in (*kb.glob("*/config.yaml"), *kb.glob("*/*/config.yaml"))
    )
    if len(found) != 1:
        raise QahError(f"say which folder the stories belong to: --scope {' or '.join(found) or '<folder>'}")
    return found[0]


def start(root: Path, ticket: str, stories: list[str], scope: str | None) -> str:
    name, names = run.name_of(ticket), [run.name_of(story) for story in stories]
    if len(set(names)) != len(names) or name in names:
        raise QahError("name each story once, and not the epic itself")
    folder = f"{_scope(root, scope)}/{name}"
    if exists(root, ticket):
        raise QahError(f"{name} is already started; run: qah epic next {name}")
    begun = {story: _begun(root, story) for story in names}
    if late := [s for s, r in begun.items() if r and (r.stage or 1) > 1]:
        gone = f"{', '.join(late)} went past stage 1 alone"
        raise QahError(f"{gone}; leave it out and go on with: qah next --run {late[0]}")
    for story, text in zip(names, stories, strict=True):
        fresh = begun[story] or run.Run(story, text, stage=1)
        replace(fresh, story=fresh.story or f"{folder}/{story}", ahead=True).save(root)
    current = Epic(name, ticket, tuple(names))
    current.save(root)
    return proceed(root, current, done=None, advance=False)


def _begun(root: Path, story: str) -> run.Run | None:
    return run.find(root, story) if (run.folder_of_runs(root) / f"{story}.json").is_file() else None


def _place(root: Path, story: str, done: str | None, advance: bool) -> Place:
    current = run.find(root, story)
    if done and current.current == done:
        current = replace(current, done=(*current.done, done))
    try:
        reply, current = run.ask(root, current, advance=False)
        if advance and reply["kind"] == "signed" and int(reply["stage"]) < LAST_TOGETHER:
            reply, current = run.ask(root, current, advance=True)
    except QahError as error:
        # What was done before this story is saved, so the same command goes on from here.
        raise type(error)(f"{story.upper()}: {error} Repeat the command to go on.") from error
    return Place(current, reply)


def proceed(root: Path, current: Epic, *, done: str | None, advance: bool) -> str:
    if not current.active:
        return f"Every story of {current.name} is on hold.\n{report.make(root, current.name)}"
    if done and all(run.find(root, story).current != done for story in current.active):
        raise QahError(f"no story is at {printable(done)}; run: qah epic next {current.name}")
    places = [_place(root, story, done, advance) for story in current.active]
    working = [place for place in places if place.kind == "step"]
    if not working:
        return _stop(root, current, places)
    first = min(working, key=lambda p: (int(p.reply["stage"]), p.reply["steps"].index(p.reply["step"]["id"])))
    return _card(current, first, [p for p in working if p.reply["step"]["id"] == first.reply["step"]["id"]])


def _card(current: Epic, first: Place, group: list[Place]) -> str:
    reply, step = first.reply, first.reply["step"]
    place = f"step {reply['steps'].index(step['id']) + 1} of {len(reply['steps'])} ({printable(step['id'])})"
    command = f"qah epic hold {current.name} <story> --why <reason>"
    note = f"qah epic note {current.name} <story> <text>"
    return "\n".join(
        [
            f"# {printable(step['title'])}",
            f"Epic {current.name}. Stage {reply['stage']}, {printable(reply['name'])}: {place}.",
            f"Do this for each of these stories ({len(group)}):",
            *(f"- {p.run.name.upper()}: ticket {printable(p.run.ticket)}, folder {p.run.story}" for p in group),
            "",
            printable_lines(step["instruction"]),
            "",
            "---",
            RULES.format(note=note, hold=command),
            f"Tools for this stage: {', '.join(map(printable, reply['tools']))}, and Bash for `qah`.",
            f"When it is done for every story above, run: qah epic next {current.name} --done {step['id']}",
        ]
    )


def _names(places: list[Place]) -> str:
    return ", ".join(place.run.name.upper() for place in places)


def _absent(root: Path, place: Place) -> list[str]:
    folder = root / str(place.run.story)
    return [name for name in map(str, place.reply["unsigned"]) if not (folder / Path(name).name).is_file()]


def _blocking(root: Path, place: Place) -> int:
    return report.read_story(root, place.run).blocking


def _stop(root: Path, current: Epic, places: list[Place]) -> str:
    gates = [p for p in places if p.kind == "gate"]
    unfinished = [p for p in gates if _absent(root, p)]
    asked = [p for p in gates if p not in unfinished and _blocking(root, p)]
    ready = [p for p in gates if p not in unfinished and p not in asked]
    signed = [p for p in places if p.kind == "signed"]
    last = [p for p in signed if int(p.reply["stage"]) >= LAST_TOGETHER]
    lines = [report.make(root, current.name), "", "Stop here. Show the user this table and the link, and nothing else."]
    lines += [
        f"{_names([p])}: {', '.join(_absent(root, p))} is not there. Write it, or put it on hold." for p in unfinished
    ]
    if asked:
        lines.append(
            f"Waiting for answers: {_names(asked)}. The report has one message per person, for the user to send."
        )
    if ready:
        lines += [
            f"To be signed off: {_names(ready)}.",
            "Only when the user has said which of them they sign off, run:",
            f"  qah epic sign-off {current.name} --source in-chat:<YYYY-MM-DD> [--except <story> ...]",
        ]
    if len(signed) > len(last):
        lines.append(f"When they say to go on to the next stage, run: qah epic next {current.name} --advance")
    if last:
        lines += [
            f"Requirements and test cases go one story at a time: {_names(last)}.",
            "When the user says which story goes on, run: qah next --run <story> --advance",
        ]
    return "\n".join(lines)


def _changed(root: Path, current: Epic, said: str) -> str:
    current.save(root)
    return said


def hold(root: Path, current: Epic, ticket: str, why: str) -> str:
    story = current.member(ticket)
    if not why.strip():
        raise QahError("say why the story cannot go on")
    return _changed(root, replace(current, held={**current.held, story: why.strip()}), f"{story} is on hold.")


def resume(root: Path, current: Epic, ticket: str) -> str:
    story = current.member(ticket)
    held = {name: why for name, why in current.held.items() if name != story}
    return _changed(root, replace(current, held=held), f"{story} goes on. Run: qah epic next {current.name}")


def note(root: Path, current: Epic, ticket: str, text: str) -> str:
    story = current.member(ticket)
    notes = {**current.notes, story: (*current.notes.get(story, ()), text.strip())}
    return _changed(root, replace(current, notes=notes), "Noted for the report.")


def sign_off(root: Path, current: Epic, leave_out: list[str], source: str) -> tuple[str, bool]:
    """The user's sign-off, recorded in every file of every story it covers. False if one could not be recorded."""
    if not SOURCE_RE.fullmatch(source):
        raise QahError("say when the user signed off: --source in-chat:YYYY-MM-DD")
    excluded = {current.member(ticket) for ticket in leave_out}
    lines, complete = [], True
    for story in (s for s in current.active if s not in excluded):
        place = _place(root, story, None, False)
        problem = _sign(root, place, source) if place.kind == "gate" else "not at a sign-off yet"
        already = place.kind == "signed"
        complete = complete and (already or problem is None)
        lines.append(f"{story.upper()}: {'already signed off' if already else problem or 'signed off'}")
    lines += [f"{story.upper()}: left as a draft" for story in current.stories if story in excluded]
    lines += [f"When the user says to go on, run: qah epic next {current.name} --advance"]
    return "\n".join(lines), complete


def _sign(root: Path, place: Place, source: str) -> str | None:
    """Files in the order the service names them: a file is final before another records its hash."""
    if absent := _absent(root, place):
        return f"{', '.join(absent)} is not there"
    if count := _blocking(root, place):
        return f"{count} blocking {'question' if count == 1 else 'questions'}, left as a draft"
    for name in place.reply["unsigned"]:
        path = root / str(place.run.story) / Path(str(name)).name
        options = ["--to", "signed-off", "--stamp-inputs", "--sign-off-source", source, "--require-from", "draft"]
        done = subprocess.run(
            [sys.executable, str(SIGN), str(path), *options], capture_output=True, text=True, check=False
        )
        if done.returncode != 0:
            return f"{path.name} could not be signed off ({printable(done.stderr or done.stdout)})"
    return None
