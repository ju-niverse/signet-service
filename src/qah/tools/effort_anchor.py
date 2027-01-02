# Written by signet's export_tools.py. Do not edit here.
"""Bracket a stage run so its time and token cost are measured, not estimated."""

from __future__ import annotations
import argparse
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from _common import append_jsonl, kb_root_of

HIGH_CACHE_PCT = 80
ANCHOR_FILE = "effort-anchors.jsonl"
TRACE_DIR = "traces"
BILLED = ("input_tokens", "output_tokens", "cache_creation_input_tokens")


def parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def anchor_path(story: Path) -> tuple[Path, Path]:
    """(kb_root, anchors file). Raises ValueError when the story is not under a .qa-kb."""
    kb = kb_root_of(story.resolve())
    if kb is None:
        raise ValueError(f"{story} is not inside a .qa-kb tree")
    return (kb, kb / TRACE_DIR / ANCHOR_FILE)


def read_anchors(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    out = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            print(f"warning: {path}:{n} is not JSON - skipped", file=sys.stderr)
    return out


def transcript_mark(path: Path | None) -> int | None:
    """Byte length of the transcript now, as a resume point."""
    if path is None:
        return None
    if not path.is_file():
        print(f"warning: transcript not found: {path} - tokens will not be measured", file=sys.stderr)
        return None
    return path.stat().st_size


def tokens_between(path: Path, start_offset: int) -> tuple[int | None, dict[str, Any]]:
    """Billed tokens recorded after start_offset. (None, detail) if unmeasurable."""
    if not path.is_file():
        return (None, {"reason": f"transcript missing at stop: {path}"})
    size = path.stat().st_size
    if size < start_offset:
        return (None, {"reason": "transcript shrank - rotated or replaced since the anchor"})
    replies: dict[str, dict[str, Any]] = {}
    duration_ms = 0
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        fh.seek(start_offset)
        for line in fh:
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(rec.get("durationMs"), int):
                duration_ms += rec["durationMs"]
            message = rec.get("message")
            usage = message.get("usage") if isinstance(message, dict) else None
            if not isinstance(usage, dict):
                continue
            replies[str(message.get("id") or f"unnamed-{len(replies)}")] = usage
    if not replies:
        return (None, {"reason": "no usage records between the anchors"})
    totals = {key: sum((usage.get(key) or 0 for usage in replies.values())) for key in BILLED}
    detail: dict[str, Any] = dict(totals)
    detail["messages"] = len(replies)
    detail["transcript_duration_ms"] = duration_ms
    return (sum(totals.values()), detail)


def cmd_start(args: argparse.Namespace) -> int:
    story = Path(args.story)
    if not story.is_dir():
        print(f"error: not a directory: {story}", file=sys.stderr)
        return 2
    try:
        _kb, path = anchor_path(story)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    anchors = read_anchors(path)
    open_same = [
        a
        for a in anchors
        if a.get("event") == "start" and a.get("stage") == args.stage and (not _is_closed(anchors, a))
    ]
    if open_same:
        print(
            f"error: stage {args.stage} already has an open anchor at {open_same[-1]['at']} - stop it first",
            file=sys.stderr,
        )
        return 2
    transcript = Path(args.transcript).expanduser() if args.transcript else None
    entry = {
        "event": "start",
        "story": story.name,
        "stage": args.stage,
        "at": args.at,
        "transcript": str(transcript) if transcript else None,
        "transcript_bytes": transcript_mark(transcript),
    }
    append_jsonl(path, entry)
    measured = "time + tokens" if entry["transcript_bytes"] is not None else "time only"
    print(f"stage {args.stage} anchored at {args.at} - measuring {measured}")
    return 0


def _is_closed(anchors: list[dict[str, Any]], start: dict[str, Any]) -> bool:
    return any(
        (
            a.get("event") == "stop" and a["stage"] == start["stage"] and (a.get("start_at") == start["at"])
            for a in anchors
        )
    )


def _events(anchors: list[dict[str, Any]], stage: int, story: str | None = None) -> list[dict[str, Any]]:
    """This stage's events since its most recent start, in file order."""
    mine = [a for a in anchors if a.get("stage") == stage and (story is None or a.get("story") in (story, None))]
    starts = [i for i, a in enumerate(mine) if a.get("event") == "start"]
    return mine[starts[-1] :] if starts else []


def spans(events: list[dict[str, Any]]) -> tuple[int, int, list[str]]:
    """(work_seconds, waiting_seconds, problems) over one stage's event list."""
    work = waiting = 0
    running_since = None
    paused_since = None
    problems = []
    for e in events:
        kind, at = (e.get("event"), e.get("at"))
        when = None
        if isinstance(at, str):
            try:
                when = parse_iso(at)
            except ValueError:
                when = None
        if when is None:
            problems.append(f"unparseable timestamp: {at!r}")
            continue
        if kind in ("start", "resume"):
            if running_since is not None:
                problems.append(f"{kind} at {at} while already running")
            if paused_since is not None:
                waiting += int((when - paused_since).total_seconds())
                paused_since = None
            running_since = when
        elif kind in ("pause", "stop"):
            if running_since is None:
                problems.append(f"{kind} at {at} while not running")
                continue
            work += int((when - running_since).total_seconds())
            running_since = None
            if kind == "pause":
                paused_since = when
    return (work, waiting, problems)


def cmd_pause(args: argparse.Namespace) -> int:
    return _mark(args, "pause")


def cmd_resume(args: argparse.Namespace) -> int:
    return _mark(args, "resume")


def _mark(args: argparse.Namespace, kind: str) -> int:
    """Append a pause or resume, refusing the transitions that would corrupt the arithmetic."""
    story = Path(args.story)
    if not story.is_dir():
        print(f"error: not a directory: {story}", file=sys.stderr)
        return 2
    try:
        _kb, path = anchor_path(story)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    events = _events(read_anchors(path), args.stage, story.name)
    if not events:
        print(f"error: stage {args.stage} was never started", file=sys.stderr)
        return 1
    if events[-1].get("event") == "stop":
        print(f"error: stage {args.stage} is already closed", file=sys.stderr)
        return 1
    last = events[-1].get("event")
    if kind == "pause" and last == "pause":
        print(f"error: stage {args.stage} is already paused (since {events[-1]['at']})", file=sys.stderr)
        return 2
    if kind == "resume" and last != "pause":
        print(f"error: stage {args.stage} is not paused - nothing to resume", file=sys.stderr)
        return 2
    entry = {"event": kind, "story": story.name, "stage": args.stage, "at": args.at}
    if kind == "pause" and getattr(args, "waiting_for", None):
        entry["waiting_for"] = args.waiting_for
    append_jsonl(path, entry)
    work, waiting, _problems = spans(_events(read_anchors(path), args.stage, story.name))
    if kind == "pause":
        print(
            f"stage {args.stage} paused at {args.at} - {work / 60:.1f} min of work so far"
            + (f", waiting on: {args.waiting_for}" if entry.get("waiting_for") else "")
        )
    else:
        print(
            f"stage {args.stage} resumed at {args.at} - {waiting / 60:.1f} min waited, {work / 60:.1f} min of work so far"
        )
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    story = Path(args.story)
    if not story.is_dir():
        print(f"error: not a directory: {story}", file=sys.stderr)
        return 2
    try:
        _kb, path = anchor_path(story)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    anchors = read_anchors(path)
    opens = [
        a for a in anchors if a.get("event") == "start" and a["stage"] == args.stage and (not _is_closed(anchors, a))
    ]
    if not opens:
        print(f"error: no open anchor for stage {args.stage} in {path}", file=sys.stderr)
        return 1
    start = opens[-1]
    events = _events(anchors, args.stage, story.name)
    if events and events[-1].get("event") == "pause":
        print(
            f"error: stage {args.stage} is paused (since {events[-1]['at']}) - resume before stopping, or the wait lands in the work total",
            file=sys.stderr,
        )
        return 2
    seconds, waiting, problems = spans(events + [{"event": "stop", "at": args.at}])
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    if problems:
        return 2
    if seconds < 0:
        print(f"error: stop {args.at} precedes the last resume", file=sys.stderr)
        return 2
    tokens, detail = (None, {"reason": "no transcript was anchored"})
    if start.get("transcript") and start.get("transcript_bytes") is not None:
        tokens, detail = tokens_between(Path(start["transcript"]), start["transcript_bytes"])
    checkpoints = sum((1 for e in events if e.get("event") == "pause"))
    append_jsonl(
        path,
        {
            "event": "stop",
            "story": story.name,
            "stage": args.stage,
            "at": args.at,
            "start_at": start["at"],
            "elapsed_seconds": seconds,
            "waiting_seconds": waiting,
            "checkpoints": checkpoints,
            "tokens": tokens,
            "detail": detail,
        },
    )
    trace = [
        sys.executable,
        str(Path(__file__).with_name("trace.py")),
        "append",
        "--stage",
        str(args.stage),
        "--story",
        str(story),
        "--at",
        args.at,
        "--action",
        args.action,
        "--what",
        args.what,
    ]
    if args.why:
        trace += ["--why", args.why]
    if tokens is not None:
        trace += ["--tokens", str(tokens)]
    result = subprocess.run(trace, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"warning: the anchor is recorded but trace.py failed:\n{result.stderr}", file=sys.stderr)
    tok = f"{tokens:,} tokens" if tokens is not None else f"tokens NOT measured ({detail['reason']})"
    print(f"stage {args.stage}: {tok} across {checkpoints + 1} span(s)")
    print(
        f"  elapsed {seconds / 60:.1f} min (NOT work time - includes session idle), {waiting / 60:.1f} min at {checkpoints} declared checkpoint(s), tool time {int(detail.get('transcript_duration_ms') or 0) / 1000:.0f}s (partial)"
    )
    return 0


def collect(story: Path) -> tuple[list[dict[str, Any]], list[int], int]:
    """Closed measurements, the stages still open, and how many predate story scoping."""
    _kb, path = anchor_path(story)
    anchors = [a for a in read_anchors(path) if a.get("story") in (story.name, None)]
    unattributed = sum((1 for a in anchors if a.get("story") is None and a.get("event") == "stop"))
    closed = [a for a in anchors if a.get("event") == "stop"]
    open_stages = sorted({a["stage"] for a in anchors if a.get("event") == "start" and (not _is_closed(anchors, a))})
    return (closed, open_stages, unattributed)


def cmd_report(args: argparse.Namespace) -> int:
    story = Path(args.story)
    if not story.is_dir():
        print(f"error: not a directory: {story}", file=sys.stderr)
        return 2
    try:
        closed, open_stages, unattributed = collect(story)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(
            json.dumps(
                {
                    "story": str(story),
                    "measurements": closed,
                    "open_stages": open_stages,
                    "totals": _totals(closed),
                    "unattributed_measurements": unattributed,
                },
                indent=2,
            )
        )
        return 0 if closed else 1
    if not closed:
        print(f"no closed measurements for {story}")
        if open_stages:
            print(f"  open: stage(s) {', '.join((str(s) for s in open_stages))}")
        return 1
    print(f"{'stage':<7}{'output':>10}{'total':>13}{'cache':>7}{'gates':>7}{'elapsed*':>10}{'at gate':>9}  how")
    for m in sorted(closed, key=lambda a: (a["stage"], a["at"])):
        tok = f"{m['tokens']:,}" if m.get("tokens") is not None else "not measured"
        n = (m.get("detail") or {}).get("messages")
        how = (
            f"{n} message{('s' if n != 1 else '')}"
            if m.get("tokens") is not None
            else (m.get("detail") or {}).get("reason", "")
        )
        el = m.get("elapsed_seconds", m.get("seconds", 0))
        d = m.get("detail") or {}
        outt = d.get("output_tokens")
        pct = cache_share(m)
        flag = "!" if pct >= HIGH_CACHE_PCT else ""
        print(
            f"{m['stage']:<7}{(format(outt, ',') if outt is not None else '-'):>10}{tok:>13}{str(pct) + '%' + flag:>7}{m.get('checkpoints', 0):>7}{el / 60:>10.1f}{m.get('waiting_seconds', 0) / 60:>9.1f}  {how}"
        )
    t = _totals(closed)
    print(
        f"{'total':<7}{format(t['output_tokens'], ','):>10}{(format(t['tokens'], ',') if t['tokens'] is not None else 'partial'):>13}{'':>7}{t['checkpoints']:>7}{t['seconds'] / 60:>10.1f}{t['waiting_seconds'] / 60:>9.1f}  {t['stages_with_tokens']}/{t['stages']} stages carry a token count"
    )
    hot = [m for m in closed if cache_share(m) >= HIGH_CACHE_PCT]
    if hot:
        print(
            f"\n! {len(hot)} stage(s) are >={HIGH_CACHE_PCT}% cache creation and are NOT comparable on total:\n  cache scales with how long the conversation has been running, not with the work.\n  Compare on `output`."
        )
    if unattributed:
        print(
            f"\n{unattributed} measurement(s) above predate story scoping and carry no `story` field.\n  They are included because excluding them would silently drop real data, but they may\n  belong to another story under the same .qa-kb - check before quoting a total."
        )
    print(
        "\ntokens are measured. * elapsed is wall-clock between the anchors and is NOT work time:\n  an interactive session idles between turns, and that idle is invisible to pause/resume.\n  `at gate` is only the time parked at a DECLARED checkpoint - a floor on gate cost."
    )
    if open_stages:
        print(f"still open: stage(s) {', '.join((str(s) for s in open_stages))}")
    return 0


def cache_share(measurement: dict[str, Any]) -> int:
    """Cache creation as a percentage of the billed total, rounded once."""
    total: float = measurement.get("tokens") or 0
    if not total:
        return 0
    cache: float = (measurement.get("detail") or {}).get("cache_creation_input_tokens") or 0
    return round(100 * cache / total)


def _totals(closed: list[dict[str, Any]]) -> dict[str, Any]:
    with_tokens = [m for m in closed if m.get("tokens") is not None]
    return {
        "seconds": sum((m.get("elapsed_seconds", m.get("seconds", 0)) for m in closed)),
        "output_tokens": sum(((m.get("detail") or {}).get("output_tokens", 0) for m in closed)),
        "waiting_seconds": sum((m.get("waiting_seconds", 0) for m in closed)),
        "checkpoints": sum((m.get("checkpoints", 0) for m in closed)),
        "tokens": sum((m["tokens"] for m in with_tokens)) if len(with_tokens) == len(closed) else None,
        "stages": len(closed),
        "stages_with_tokens": len(with_tokens),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    start = sub.add_parser("start", help="open an anchor before a stage runs")
    start.add_argument("story")
    start.add_argument("--stage", type=int, required=True)
    start.add_argument("--at", required=True, help="ISO timestamp; the caller supplies it")
    start.add_argument(
        "--transcript", help="JSONL carrying per-message usage; without it, tokens are recorded as not measured"
    )
    start.set_defaults(fn=cmd_start)
    stop = sub.add_parser("stop", help="close the anchor and write the trace entry")
    stop.add_argument("story")
    stop.add_argument("--stage", type=int, required=True)
    stop.add_argument("--at", required=True, help="ISO timestamp; the caller supplies it")
    stop.add_argument("--what", required=True, help="what the stage produced")
    stop.add_argument("--why", help="one line on what it decided")
    stop.add_argument("--action", default="wrote", choices=("wrote", "skipped", "found", "signed-off", "blocked"))
    stop.set_defaults(fn=cmd_stop)
    pause = sub.add_parser("pause", help="stop the clock at a human checkpoint")
    pause.add_argument("story")
    pause.add_argument("--stage", type=int, required=True)
    pause.add_argument("--at", required=True, help="ISO timestamp; the caller supplies it")
    pause.add_argument("--for", dest="waiting_for", help="what is being waited on")
    pause.set_defaults(fn=cmd_pause)
    resume = sub.add_parser("resume", help="restart the clock after a checkpoint")
    resume.add_argument("story")
    resume.add_argument("--stage", type=int, required=True)
    resume.add_argument("--at", required=True, help="ISO timestamp; the caller supplies it")
    resume.set_defaults(fn=cmd_resume)
    report = sub.add_parser("report", help="per-stage measurements for one story")
    report.add_argument("story")
    report.add_argument("--json", action="store_true")
    report.set_defaults(fn=cmd_report)
    args = parser.parse_args()
    code: int = args.fn(args)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
