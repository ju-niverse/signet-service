# Written by signet's export_tools.py. Do not edit here.
"""Append-only record of what each stage did: the pipeline's episodic memory."""

from __future__ import annotations
import argparse
import json
import re
import sys
from pathlib import Path
from _common import append_jsonl, kb_root_of, resolve_within

ACTIONS = ("wrote", "skipped", "found", "signed-off", "blocked")
DATE_RE = re.compile("^\\d{4}-\\d{2}-\\d{2}$")
TRACE_DIR = "traces"


def append(args: argparse.Namespace) -> int:
    story = Path(args.story)
    if not story.is_dir():
        print(f"error: not a directory: {story}", file=sys.stderr)
        return 2
    kb = kb_root_of(story.resolve())
    if kb is None:
        print(f"error: {story} is not inside a .qa-kb tree: cannot place the trace", file=sys.stderr)
        return 2
    date = args.at.split("T")[0]
    if not DATE_RE.match(date):
        print(f"error: --at must carry a date (YYYY-MM-DD or full ISO timestamp), got {args.at!r}", file=sys.stderr)
        return 2
    entry = {
        "at": args.at,
        "stage": args.stage,
        "story": story.name,
        "action": args.action,
        "what": args.what,
        "why": args.why,
    }
    if args.refs:
        entry["refs"] = [r.strip() for r in args.refs.split(",") if r.strip()]
    if getattr(args, "seconds", None) is not None:
        entry["seconds"] = args.seconds
    if getattr(args, "tokens", None) is not None:
        entry["tokens"] = args.tokens
    out = resolve_within(kb / TRACE_DIR, f"{date}.jsonl")
    if out is None:
        print(
            f"error: --at must be a date, not a path: {args.at!r} places the trace outside {kb / TRACE_DIR}",
            file=sys.stderr,
        )
        return 2
    try:
        append_jsonl(out, entry)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"traced: stage {args.stage} · {args.action} · {args.what}")
    print(f"  → {out}")
    return 0


def show(args: argparse.Namespace) -> int:
    root = Path(args.kb) if args.kb else None
    if args.story:
        story = Path(args.story)
        root = kb_root_of(story.resolve())
        story_name = story.name
    else:
        story_name = None
    if root is None:
        root = Path(".qa-kb")
    tdir = root / TRACE_DIR
    if not tdir.is_dir():
        print(f"error: no traces under {root}: nothing has recorded a run yet", file=sys.stderr)
        return 2
    entries = []
    for f in sorted(tdir.glob("*.jsonl")):
        if args.since and f.stem < args.since:
            continue
        for line in f.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                entries.append(
                    {
                        "at": "?",
                        "stage": "?",
                        "story": "?",
                        "action": "corrupt",
                        "what": f.name,
                        "why": "unparseable trace line",
                    }
                )
    if story_name:
        entries = [e for e in entries if e.get("story") == story_name]
    if args.action:
        entries = [e for e in entries if e.get("action") == args.action]
    if args.json:
        print(json.dumps({"entries": entries, "count": len(entries)}, indent=2))
        return 0 if entries else 1
    if not entries:
        print("no matching trace entries.\nThat is not evidence a stage did nothing. It means nothing recorded it.")
        return 1
    print(f"{len(entries)} entr{('y' if len(entries) == 1 else 'ies')}\n")
    for e in entries:
        print(f"  {e.get('at', '?'):<22} stage {e.get('stage', '?')} · {e.get('action', '?')}")
        print(f"    {e.get('what', '')}")
        if e.get("why"):
            print(f"    why: {e['why']}")
        if e.get("refs"):
            print(f"    refs: {', '.join(e['refs'])}")
        print()
    skipped = [e for e in entries if e.get("action") == "skipped"]
    if skipped and (not args.action):
        print(
            f"{len(skipped)} skipped capabilit{('y' if len(skipped) == 1 else 'ies')} above. Read these first. A skip with a stated reason is a decision; the same skip unrecorded is a silent gap."
        )
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Append-only stage trace (episodic memory).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("append", help="record one event")
    a.add_argument("--stage", required=True)
    a.add_argument("--story", required=True)
    a.add_argument("--at", required=True, help="ISO timestamp; the caller supplies it")
    a.add_argument("--action", required=True, choices=ACTIONS)
    a.add_argument("--what", required=True)
    a.add_argument("--why", default="", help="required in spirit for `skipped`")
    a.add_argument("--refs", default="", help="comma-separated paths or ids")
    a.add_argument(
        "--seconds", type=float, default=None, help="wall-clock seconds this step took; omit if not measured"
    )
    a.add_argument("--tokens", type=int, default=None, help="tokens spent on this step; omit if not measured")
    s = sub.add_parser("show", help="read the trace")
    s.add_argument("--story", default="")
    s.add_argument("--kb", default="")
    s.add_argument("--since", default="", help="YYYY-MM-DD")
    s.add_argument("--action", default="", choices=("", *ACTIONS))
    s.add_argument("--json", action="store_true")
    args = ap.parse_args()
    if args.cmd == "append":
        if args.action == "skipped" and (not args.why.strip()):
            print(
                "error: --why is required for a skipped action: an unexplained skip is the thing this record exists to prevent",
                file=sys.stderr,
            )
            return 2
        return append(args)
    return show(args)


if __name__ == "__main__":
    raise SystemExit(main())
