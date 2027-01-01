# Written by signet's export_tools.py. Do not edit here.
"""Say where on each screenshot the result is, so a reviewer does not have to search for it."""

from __future__ import annotations
import argparse
import html
import json
import struct
import sys
from pathlib import Path
from typing import NamedTuple
import execution_results

MARKS_NAME = execution_results.MARKS_NAME
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
LABELS = {"correct": "Correct", "defect": "Defect", "open": "No agreed result"}
CSS = ".shot { position: relative; display: inline-block; max-width: 100%; }\n.mark {\n    position: absolute; border: 3px solid #e5001f; border-radius: 4px;\n    box-shadow: 0 0 0 2px #fff, inset 0 0 0 2px #fff; pointer-events: none;\n}\n.mark span {\n    position: absolute; right: -3px; bottom: 100%; padding: .1rem .5rem; border-radius: 4px 4px 0 0;\n    font-size: .78rem; font-weight: 600; color: var(--void); background: var(--v-pass); width: max-content;\n}\n.mark.from-left span { right: auto; left: -3px; }\n.mark.below span { bottom: auto; top: 100%; border-radius: 0 0 4px 4px; }\n.mark.defect span { background: #e5001f; color: #fff; }\n.mark.open span { background: var(--v-model); }"
LABEL_ROOM = 0.04
PASSED, FAILED = ({"pass", "passed"}, {"fail", "failed"})
OWES_A_MARK = PASSED | FAILED | {"blocked"}
PNG_HEAD = b"\x89PNG\r\n\x1a\n"


class Mark(NamedTuple):
    box: tuple[float, float, float, float]
    shows: str
    note: str


def png_size(path: Path) -> tuple[int, int] | None:
    """Width and height from the PNG header, or None when the file is not a PNG."""
    with path.open("rb") as f:
        head = f.read(24)
    if len(head) < 24 or not head.startswith(PNG_HEAD):
        return None
    width, height = struct.unpack(">II", head[16:24])
    return (width, height) if width and height else None


def _read_mark(raw: object, size: tuple[int, int]) -> Mark | str:
    """The mark, or what is wrong with it."""
    if not isinstance(raw, dict):
        return "a mark is not an object"
    shows, box = (raw.get("shows"), raw.get("box"))
    if shows not in LABELS:
        return f"`shows` is {shows!r}, not one of {', '.join(LABELS)}"
    if (
        not isinstance(box, list)
        or len(box) != 4
        or (not all((isinstance(n, int | float) and (not isinstance(n, bool)) for n in box)))
    ):
        return "`box` is not four numbers: left, top, width, height"
    left, top, width, height = box
    if left < 0 or top < 0 or width <= 0 or (height <= 0):
        return f"box {box} has no area on the image"
    if left + width > size[0] or top + height > size[1]:
        return f"box {box} is outside the image, which is {size[0]} x {size[1]}"
    return Mark((left, top, width, height), shows, str(raw.get("note") or ""))


def read_marks(case_dir: Path) -> tuple[dict[str, list[Mark]], list[str]]:
    """The usable marks per screenshot of one case, and a line for each that is not."""
    path = case_dir / MARKS_NAME
    if not path.is_file():
        return ({}, [])
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        return ({}, [f"{MARKS_NAME} cannot be read: {exc}"])
    if not isinstance(doc, dict):
        return ({}, [f"{MARKS_NAME} cannot be read: it is not an object keyed by screenshot"])
    marks: dict[str, list[Mark]] = {}
    problems: list[str] = []
    for name, raws in doc.items():
        image = case_dir / Path(name).name
        size = png_size(image) if image.is_file() else None
        if size is None:
            problems.append(f"{name} is marked, but there is no PNG of that name in the folder")
            continue
        for raw in raws if isinstance(raws, list) else [raws]:
            mark = _read_mark(raw, size)
            if isinstance(mark, str):
                problems.append(f"{name}: {mark}")
            else:
                marks.setdefault(name, []).append(mark)
    return (marks, problems)


def mark_findings(case_dir: Path, status: str) -> list[str]:
    """What a reviewer could not see, or would be told wrongly, on this case's screenshots."""
    marks, problems = read_marks(case_dir)
    if status not in OWES_A_MARK or not case_dir.is_dir():
        return problems
    shots = [p.name for p in case_dir.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES]
    shown = {m.shows for found in marks.values() for m in found}
    if shots and (not shown):
        return [*problems, f"no marked spot on its screenshot(s): add {MARKS_NAME}"]
    if status in PASSED and "defect" in shown:
        problems.append("a spot is marked as a defect, which contradicts the PASS")
    if shots and status in FAILED and ("defect" not in shown):
        problems.append("it failed, and no spot marked as the defect")
    return problems


def story_findings(story: Path, rows: list[dict[str, str]]) -> list[str]:
    return [
        f"{r['TC ID']}: {problem}"
        for r in rows
        for problem in mark_findings(story / "evidence" / r["TC ID"], execution_results.verdict_of(r["Status"]))
    ]


def overlay(image: Path, marks: list[Mark]) -> str:
    """The boxes as HTML, placed in percent so that they follow the image at any size."""
    size = png_size(image) if marks else None
    if size is None:
        return ""
    out = []
    for mark in marks:
        left, top, width, height = (
            f"{100 * n / size[i % 2]:.3f}".rstrip("0").rstrip(".") for i, n in enumerate(mark.box)
        )
        place = " from-left" if 2 * mark.box[0] + mark.box[2] < size[0] else ""
        place += " below" if mark.box[1] < LABEL_ROOM * size[1] else ""
        label = LABELS[mark.shows] + (f": {mark.note}" if mark.note else "")
        out.append(
            f'<div class="mark {mark.shows}{place}" style="left:{left}%;top:{top}%;width:{width}%;height:{height}%"><span>{html.escape(label)}</span></div>'
        )
    return "".join(out)


def main() -> int:
    parser = argparse.ArgumentParser(description="Check that each screenshot marks its result.")
    parser.add_argument("story", help="story directory")
    args = parser.parse_args()
    story = Path(args.story)
    if not (story / "evidence").is_dir() or not (story / execution_results.LOG_NAME).is_file():
        print(f"error: {story} has no execution log with an evidence folder", file=sys.stderr)
        return 2
    rows, _findings, _counts = execution_results.build(story)
    found = story_findings(story, rows)
    for line in found:
        print(f"  {line}")
    print(f"{len(rows)} case(s), {len(found)} finding(s) on marked screenshots")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
