"""Which stories belong to an epic, kept in `.qa-kb/.qa-runs/epics/<name>.json`."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from qah import run
from qah.errors import QahError, printable

FOLDER = "epics"


@dataclass(frozen=True)
class Epic:
    name: str
    ticket: str
    stories: tuple[str, ...]
    held: dict[str, str] = field(default_factory=dict)
    notes: dict[str, tuple[str, ...]] = field(default_factory=dict)

    @property
    def active(self) -> tuple[str, ...]:
        return tuple(story for story in self.stories if story not in self.held)

    def save(self, root: Path) -> None:
        path = _path(root, self.name)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(asdict(self), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        temporary.replace(path)

    def member(self, ticket: str) -> str:
        name = run.name_of(ticket)
        if name not in self.stories:
            raise QahError(f"{printable(ticket)} is not one of the stories of {self.name}")
        return name


def _path(root: Path, name: str) -> Path:
    return run.folder_of_runs(root) / FOLDER / f"{name}.json"


def exists(root: Path, ticket: str) -> bool:
    return _path(root, run.name_of(ticket)).is_file()


def load(root: Path, ticket: str) -> Epic:
    path = _path(root, run.name_of(ticket))
    if not path.is_file():
        raise QahError(f"no epic named {run.name_of(ticket)} was started; run: qah epic start <epic> --stories ...")
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        notes = {story: tuple(texts) for story, texts in saved["notes"].items()}
        return Epic(**{**saved, "stories": tuple(saved["stories"]), "notes": notes})
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        raise QahError(f"{path.name} is damaged; the stories themselves are intact, so start the epic again") from error
