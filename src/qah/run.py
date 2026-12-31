"""A run of the pipeline: which card is next, and where that is written down.

The service keeps nothing, so the run lives in the project, in `.qa-kb/.qa-runs/<name>.json`. What goes to the
service is that state plus each file's name and sign-off status, never what a file says.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from qah import service
from qah.errors import QahError, printable, printable_lines

KB = ".qa-kb"
RUNS = ".qa-runs"
NAME_RE = re.compile(r"[^a-z0-9]+")
FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---", re.S)
STATUS_RE = re.compile(r"^status:[ \t]*['\"]?([\w-]+)", re.M)
MAX_NAME = 60


@dataclass(frozen=True)
class Run:
    name: str
    ticket: str
    playbook: str | None = None
    stage: int | None = None
    current: str | None = None
    done: tuple[str, ...] = ()
    story: str | None = None
    # The answered escalation that allows this story's pinned spec to be replaced.
    reingest: str | None = None
    # A story of an epic: it may start stage 2 on drafts, and both stages are signed off at the end of stage 2.
    ahead: bool = False

    def save(self, root: Path) -> None:
        path = folder_of_runs(root) / f"{self.name}.json"
        path.parent.mkdir(exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(asdict(self), indent=2) + "\n", encoding="utf-8")
        temporary.replace(path)


def folder_of_runs(root: Path) -> Path:
    return root / KB / RUNS


def name_of(ticket: str) -> str:
    """`PROJ-1` and a link to it name the same run."""
    last = ticket.split("?")[0].split("#")[0].rstrip("/").rpartition("/")[2]
    name = NAME_RE.sub("-", last.lower()).strip("-")[:MAX_NAME]
    if not name:
        raise QahError("name the ticket: a key such as PROJ-123, or its link")
    return name


def _load(path: Path) -> Run:
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        return Run(**{**saved, "done": tuple(saved["done"])})
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise QahError(f"{path.name} is damaged; delete it and run: qah start <ticket>") from error


def find(root: Path, name: str | None) -> Run:
    """The run that was named, or the only one there is."""
    if name:
        path = folder_of_runs(root) / f"{name_of(name)}.json"
        if not path.is_file():
            raise QahError(f"there is no run named {name_of(name)}; run: qah start {printable(name)}")
        return _load(path)
    paths = sorted(folder_of_runs(root).glob("*.json"))
    if not paths:
        raise QahError("no run has been started here; run: qah start <ticket>")
    if len(paths) > 1:
        raise QahError(f"say which run: --run {' or --run '.join(p.stem for p in paths)}")
    return _load(paths[0])


def story_path(root: Path, story: str) -> str:
    """The folder may not exist yet: stage 1 settles its name before it writes there."""
    path = (root / story).resolve()
    kb = (root / KB).resolve()
    if kb not in path.parents:
        raise QahError(f"the story folder has to be inside {KB}/")
    return path.relative_to(root.resolve()).as_posix()


def statuses(folder: Path) -> dict[str, str]:
    """Each artifact's own status, or nothing for one that exists and states none."""
    found = {}
    for path in sorted(folder.glob("*")):
        if path.suffix == ".md" and path.is_file():
            head = FRONTMATTER_RE.match(path.read_text(encoding="utf-8", errors="replace"))
            status = STATUS_RE.search(head.group(1)) if head else None
            value: Any = status.group(1) if status else ""
        elif path.suffix == ".json" and path.is_file():
            try:
                content = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                content = None
            value = content.get("status", "") if isinstance(content, dict) else ""
        else:
            continue
        found[path.name] = value if isinstance(value, str) else ""
    return found


def start(root: Path, ticket: str, story: str | None) -> str:
    if not (root / KB).is_dir():
        raise QahError(f"this folder has no {KB}/; go to the project's top folder, or set this one up with: qah init")
    run = Run(name_of(ticket), ticket, story=story_path(root, story) if story else None)
    if (folder_of_runs(root) / f"{run.name}.json").exists():
        raise QahError(f"{run.name} is already started; run: qah next --run {run.name}")
    # A story that exists is picked up where its files say it is; a new ticket starts at stage 1.
    return _ask(root, run if story else replace(run, stage=1), advance=False, step=None)


def proceed(
    root: Path, run: Run, *, done: str | None, story: str | None, advance: bool = False, step: str | None = None
) -> str:
    if story:
        run = replace(run, story=story_path(root, story))
    if done:
        if done != run.current:
            raise QahError(f"the current step is {run.current}, not {printable(done)}; run: qah next --run {run.name}")
        run = replace(run, done=(*run.done, done))
    return _ask(root, run, advance=advance, step=step)


def reingest_of(root: Path, path: str) -> str | None:
    """The escalation that covers this file, if a run in the project recorded one for its story."""
    target = (root / path).resolve()
    for saved in sorted(folder_of_runs(root).glob("*.json")):
        run = _load(saved)
        if run.reingest and run.story and target == (root / run.story / "spec.md").resolve():
            return run.reingest
    return None


def allow_reingest(root: Path, run: Run, escalation: str) -> str:
    """Record it for the story's spec.md. Whether it authorises anything is the policy's to say, on each write."""
    if not run.story:
        raise QahError("the story folder is not settled yet, so there is no spec to replace")
    if not (root / escalation).is_file():
        raise QahError(f"{escalation} does not exist")
    replace(run, reingest=_relative_to(root, escalation)).save(root)
    return f"{run.story}/spec.md"


def _relative_to(root: Path, path: str) -> str:
    return (root / path).resolve().relative_to(root.resolve()).as_posix()


def _ask(root: Path, run: Run, *, advance: bool, step: str | None) -> str:
    reply, run = ask(root, run, advance=advance, step=step)
    return _signed(reply, run) if reply.get("step") is None else _card(reply, run, looked_up=step is not None)


def ask(root: Path, run: Run, *, advance: bool, step: str | None = None) -> tuple[service.Reply, Run]:
    """The service's answer for where the run stands, and the run as it now is, saved."""
    state = {"playbook": run.playbook, "stage": run.stage, "step": step}
    files = statuses(root / run.story) if run.story else {}
    body = {k: v for k, v in state.items() if v is not None} | {"done": run.done, "files": files, "advance": advance}
    if run.ahead:
        body["ahead"] = True
    reply = service.call("/v1/next", body)
    card = reply.get("step")
    entered = reply["stage"] != run.stage
    run = replace(run, playbook=str(reply["playbook"]), stage=int(reply["stage"]), done=() if entered else run.done)
    if step is None:  # looking at a card by name does not move the run
        run = replace(run, current=str(card["id"]) if card else None)
    run.save(root)
    return reply, run


def _command(run: Run, rest: str) -> str:
    return f"qah next --run {run.name} {rest}"


def _signed(reply: service.Reply, run: Run) -> str:
    stage = f"Stage {reply['stage']} ({printable(reply['name'])})"
    if reply.get("signed_by_user") is False:
        return (
            f"{stage} has written its results, and nobody has signed them. Stop here. Show the user the report, "
            "and ask for their decision."
        )
    done = f"{stage} is signed off."
    following = reply.get("next")
    if not following:
        return f"{done} It is the last stage the service has so far. Stop here and tell the user."
    ahead = f"stage {following['stage']} ({printable(following['name'])}): {printable(following['summary'])}"
    return (
        f"{done} Stop here. Tell the user what comes next, {ahead}\n"
        f"Only when they say to go on, run: {_command(run, '--advance')}"
    )


def _card(reply: service.Reply, run: Run, *, looked_up: bool) -> str:
    card, steps = reply["step"], reply["steps"]
    place = f"step {steps.index(card['id']) + 1} of {len(steps)}" if card["id"] in steps else "between the steps"
    if reply["kind"] == "gate":
        place = "the gate"
    lines = [
        f"# {printable(card['title'])}",
        f"Stage {reply['stage']}, {printable(reply['name'])}: {place} ({printable(card['id'])}).",
        f"Ticket: {printable(run.ticket)}. Story folder: {run.story or 'not settled yet'}.",
        "",
        printable_lines(card["instruction"]),
        "",
        "---",
    ]
    lines += [f"{label}: {', '.join(map(printable, card[key]))}" for label, key in _LISTS if card[key]]
    tools = [printable(t) for t in reply["tools"]]
    lines.append(f"Tools for this stage: {', '.join(tools)}{'' if 'Bash' in tools else ', and Bash for `qah` only'}.")
    lines += [f"Only if the user asks for it: {_command(run, '--step ' + o['id'])}" for o in reply["optional"]]
    return "\n".join([*lines, _what_next(reply, run, looked_up), f"ref {printable(reply['marker'])}"])


SHORT = (
    "Tell the user in a few lines: run `qah report {name}`, show the table it prints and its link, and ask for the "
    "decision. Findings, check results and counts are in the report. Say in chat only what failed, what was skipped, "
    "and what they have to decide."
)
_LISTS = (("Needs", "inputs"), ("Writes", "produces"))


def _what_next(reply: service.Reply, run: Run, looked_up: bool) -> str:
    settle = "" if run.story else " --story <story folder>, once it is settled"
    if looked_up:
        return f"Then go back to the run: {_command(run, '')}".rstrip()
    if reply["kind"] == "gate":
        wait = f"Waiting for: {', '.join(reply['unsigned'])}. Then run: {_command(run, '')}{settle}".rstrip()
        return f"{wait}\n{SHORT.format(name=run.name)}"
    return f"When this step is done, run: {_command(run, '--done ' + reply['step']['id'])}{settle}"
