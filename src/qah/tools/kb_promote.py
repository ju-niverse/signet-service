# Written by signet's export_tools.py. Do not edit here.
"""Promote KB entries in a `domain/.../*.md` file from `status: proposed` to `status: signed-off`, setting `sign_off_source: <STORY-KEY>` and `last_verified_on: <today>`. Body of the entry is never edited."""

from __future__ import annotations
import argparse
import datetime as _dt
import re
import sys
from pathlib import Path
from _common import ENTRY_BLOCK_RE_TPLS, LockTimeout, kb_lock, kb_root_of, write_text_atomic

STORY_KEY_RE = re.compile("\\A[A-Z][A-Z0-9_]*-\\d+\\Z")


class InvalidStoryKey(ValueError):
    """A story key that cannot be written into a record. Distinct because it is exit 2."""


def promote(kb_text: str, entry_id: str, story_key: str, today: str) -> tuple[str, str, str]:
    """Return (new_text, prior_status, message). Raises ValueError if entry not found."""
    if not STORY_KEY_RE.match(story_key):
        raise InvalidStoryKey(
            f"story key is not a Jira key: {story_key!r}. Expected PROJECT-123. This value is written into a sign-off record, so a key carrying a newline or a regex group reference is refused rather than escaped."
        )
    m = None
    for tpl in ENTRY_BLOCK_RE_TPLS:
        m = re.compile(tpl.format(entry_id=re.escape(entry_id)), re.M).search(kb_text)
        if m:
            break
    if not m:
        raise ValueError(f"entry_id not found: {entry_id}")
    block = m.group(1)
    status_m = re.search("^(\\s*status:\\s*)(\\S+)", block, flags=re.M)
    if not status_m:
        raise ValueError(f"entry {entry_id}: missing `status:` field")
    prior = status_m.group(2)
    if prior == "signed-off":
        s = re.search("^(\\s*sign_off_source:\\s*)(\\S+)", block, flags=re.M)
        if s and s.group(2) == story_key:
            return (kb_text, prior, "no-op (already signed-off)")
    new_block = re.sub("^(\\s*status:\\s*)\\S+", "\\g<1>signed-off", block, count=1, flags=re.M)
    new_block = re.sub(
        "^(\\s*sign_off_source:\\s*)\\S+", lambda mo: mo.group(1) + story_key, new_block, count=1, flags=re.M
    )
    new_block = re.sub(
        "^(\\s*last_verified_on:\\s*)\\S+", lambda mo: mo.group(1) + today, new_block, count=1, flags=re.M
    )
    new_text = kb_text[: m.start(1)] + new_block + kb_text[m.end(1) :]
    return (new_text, prior, f"promoted {prior!r} → 'signed-off'")


def _lock_name(kb_file: Path) -> str:
    """One lock per KB FILE, not one per run."""
    root = kb_root_of(kb_file.resolve())
    try:
        rel = kb_file.resolve().relative_to(root) if root else Path(kb_file.name)
    except ValueError:
        rel = Path(kb_file.name)
    return "promote-" + re.sub("[^A-Za-z0-9]+", "-", str(rel)).strip("-")


def _apply_all(text: str, entries: list[tuple[str, str]], today: str) -> tuple[str, list[str], int]:
    """Fold every promotion for one file over one in-memory text. Pure."""
    lines: list[str] = []
    worst = 0
    for entry_id, story_key in entries:
        try:
            new_text, _prior, msg = promote(text, entry_id, story_key, today)
        except InvalidStoryKey as e:
            lines.append(f"error: {entry_id}: {e}")
            worst = max(worst, 2)
            continue
        except ValueError as e:
            lines.append(f"error: {entry_id}: {e}")
            worst = max(worst, 1)
            continue
        lines.append(f"{('ok: ' if new_text == text else '')}{entry_id}: {msg}")
        text = new_text
    return (text, lines, worst)


def _process_file(kb_file: Path, entries: list[tuple[str, str]], today: str, dry_run: bool) -> int:
    if not kb_file.exists():
        print(f"error: file not found: {kb_file}", file=sys.stderr)
        return 2
    if dry_run:
        _, lines, worst = _apply_all(kb_file.read_text(encoding="utf-8"), entries, today)
        for line in lines:
            print(f"would promote {kb_file} :: {line}" if not line.startswith("error:") else line)
        return worst
    try:
        with kb_lock(
            kb_root_of(kb_file.resolve()) or kb_file.parent,
            _lock_name(kb_file),
            purpose=f"promote {len(entries)} entr(y/ies) in {kb_file.name}",
        ):
            original = kb_file.read_text(encoding="utf-8")
            text, lines, worst = _apply_all(original, entries, today)
            if text != original:
                write_text_atomic(kb_file, text)
    except LockTimeout as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for line in lines:
        print(line if line.startswith("error:") else f"{kb_file} :: {line}")
    return worst


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    g_one = ap.add_argument_group("single-entry mode")
    g_one.add_argument("--kb-file", help="Path to KB markdown file")
    g_one.add_argument("--entry-id", help="Full entry_id, e.g. 'platform/glossary#foo'")
    g_one.add_argument("--story-key", help="Story key for sign_off_source, e.g. PROJ-142")
    g_batch = ap.add_argument_group("batch mode")
    g_batch.add_argument("--batch", help="Tab-separated batch file: '<kb-file>\\t<entry-id>\\t<story-key>' per line")
    ap.add_argument(
        "--today",
        default=_dt.date.today().isoformat(),
        help="Override last_verified_on date (default: today, YYYY-MM-DD)",
    )
    ap.add_argument("--dry-run", action="store_true", help="Print planned changes; do not write")
    args = ap.parse_args()
    if args.batch:
        batch_path = Path(args.batch)
        if not batch_path.exists():
            print(f"error: batch file not found: {batch_path}", file=sys.stderr)
            return 2
        worst = 0
        grouped: dict[Path, list[tuple[str, str]]] = {}
        for raw in batch_path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) != 3:
                print(f"error: bad batch line (expected 3 tab-separated fields): {line!r}", file=sys.stderr)
                worst = max(worst, 1)
                continue
            kb_file, entry_id, story_key = parts
            grouped.setdefault(Path(kb_file), []).append((entry_id, story_key))
        for path, entries in grouped.items():
            worst = max(worst, _process_file(path, entries, args.today, args.dry_run))
        return worst
    missing = [
        n
        for n, v in (("--kb-file", args.kb_file), ("--entry-id", args.entry_id), ("--story-key", args.story_key))
        if not v
    ]
    if missing:
        print(f"error: missing required argument(s): {', '.join(missing)} (or use --batch)", file=sys.stderr)
        return 2
    return _process_file(Path(args.kb_file), [(args.entry_id, args.story_key)], args.today, args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
