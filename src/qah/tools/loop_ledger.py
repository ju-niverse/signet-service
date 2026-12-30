# Written by signet's export_tools.py. Do not edit here.
"""Enforce the attempt cap by recording attempts, not by counting in your head."""

from __future__ import annotations
import argparse
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from _common import LockTimeout, append_jsonl, kb_lock, parse_profile, profile_get, read_json, read_jsonl, session_id

DEFAULT_LEDGER = ".qa-kb/loop-ledger.jsonl"
LEGACY_LEDGER = ".qa-kb/loop-ledger.json"
DEFAULT_GATE = ".qa-kb/gate.yaml"
FALLBACK_CAP = 3
MAX_TEXT = 400


def read_cap(gate_path: Path) -> tuple[int, str]:
    """Cap from gate.yaml, so the number lives in one place."""
    if not gate_path.exists():
        return (FALLBACK_CAP, f"gate.yaml absent, falling back to {FALLBACK_CAP}")
    try:
        data, _unparsed = parse_profile(gate_path.read_text(encoding="utf-8"))
    except OSError as exc:
        return (FALLBACK_CAP, f"{gate_path} unreadable ({exc}), falling back to {FALLBACK_CAP}")
    value = profile_get(data, "attempts.gate_fix")
    if isinstance(value, int) and value > 0:
        return (value, f"from {gate_path}")
    return (FALLBACK_CAP, f"no attempts.gate_fix in {gate_path}, falling back to {FALLBACK_CAP}")


def resolve_ledger(cli_value: str, gate_path: Path) -> Path:
    """The ledger path: an explicit --ledger, else gate.yaml's `attempts.ledger`, else default."""
    if cli_value:
        return Path(cli_value)
    if gate_path.exists():
        try:
            data, _ = parse_profile(gate_path.read_text(encoding="utf-8"))
            declared = profile_get(data, "attempts.ledger")
        except OSError:
            declared = None
        if isinstance(declared, str) and declared.strip():
            return Path(declared.strip()).with_suffix(".jsonl")
    return Path(DEFAULT_LEDGER)


@dataclass
class Attempt:
    attempt_id: str
    what: str
    at: str | None
    result: str | None = None
    note: str = ""


@dataclass
class ItemState:
    attempts: list[Attempt] = field(default_factory=list)
    escalated: bool = False
    resets: list[dict[str, Any]] = field(default_factory=list)

    @property
    def used(self) -> int:
        return len(self.attempts)

    @property
    def passed(self) -> bool:
        return any((a.result == "pass" for a in self.attempts))

    def open_attempt(self) -> Attempt | None:
        return next((a for a in reversed(self.attempts) if a.result is None), None)


def fold(events: list[Any], item: str | None = None) -> dict[str, ItemState]:
    """Replay events into per-item state. Pure: no IO, no clock, no config."""
    out: dict[str, ItemState] = {}
    for ev in events:
        if not isinstance(ev, dict):
            continue
        name = ev.get("item")
        if not isinstance(name, str) or (item is not None and name != item):
            continue
        state = out.setdefault(name, ItemState())
        kind = ev.get("event")
        if kind == "start":
            state.attempts.append(
                Attempt(attempt_id=str(ev.get("attempt_id", "")), what=str(ev.get("what", "")), at=ev.get("at"))
            )
        elif kind == "close":
            target = next((a for a in state.attempts if a.attempt_id == ev.get("attempt_id")), None)
            if target is not None:
                target.result = ev.get("result")
                target.note = str(ev.get("note", ""))
        elif kind == "escalate":
            state.escalated = True
        elif kind == "reset":
            state.resets.append({"reason": ev.get("reason"), "at": ev.get("at")})
            state.attempts = []
            state.escalated = False
    return out


def emit(path: Path, item: str, kind: str, at: str, **fields: object) -> None:
    event: dict[str, object] = {"at": at or None, "session": session_id(), "item": item, "event": kind}
    event.update({k: v for k, v in fields.items() if v is not None})
    append_jsonl(path, event)


def clip(text: str) -> str:
    text = text.strip()
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…"


def render_status(states: dict[str, ItemState], cap: int, cap_src: str) -> tuple[str, int]:
    if not states:
        return (f"no attempts recorded (cap {cap}, {cap_src})", 0)
    lines = [f"cap {cap} per item ({cap_src})", ""]
    worst = 0
    for name, st in sorted(states.items()):
        state = "resolved" if st.passed else "ESCALATED" if st.escalated or st.used >= cap else "open"
        if state == "ESCALATED":
            worst = 1
        suffix = f"  (epoch {len(st.resets) + 1})" if st.resets else ""
        lines.append(f"  {name:<40} {st.used}/{cap}  {state}{suffix}")
        for i, a in enumerate(st.attempts, 1):
            res = a.result or "in-flight"
            lines.append(f"      {i}. {res:<10} {a.what[:52]}" + (f"  ({a.note[:40]})" if a.note else ""))
    return ("\n".join(lines), worst)


def migrate(legacy: Path, ledger: Path) -> int:
    """Replay a legacy loop-ledger.json into the event log. Idempotent."""
    if not legacy.exists():
        print(f"nothing to migrate: {legacy} does not exist")
        return 0
    data = read_json(legacy)
    if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
        print(f"error: {legacy} is not a readable ledger document", file=sys.stderr)
        return 2
    existing, problems = read_jsonl(ledger)
    for p in problems:
        print(f"warning: {p}", file=sys.stderr)
    already = {ev["item"] for ev in existing if isinstance(ev, dict) and isinstance(ev.get("item"), str)}
    clash = sorted(already & set(data["items"]))
    if clash:
        print(
            f"error: {ledger} already holds events for {len(clash)} item(s) also in {legacy} ({', '.join(clash[:3])}…). Refusing to double-count; move or delete one.",
            file=sys.stderr,
        )
        return 2
    emitted = 0
    for item, rec in sorted(data["items"].items()):
        if not isinstance(rec, dict):
            continue
        for reset in rec.get("resets") or []:
            emit(ledger, item, "reset", str(reset.get("at") or ""), reason=clip(str(reset.get("reason", "migrated"))))
            emitted += 1
        for att in rec.get("attempts") or []:
            if not isinstance(att, dict):
                continue
            aid = uuid.uuid4().hex[:12]
            emit(ledger, item, "start", str(att.get("at") or ""), attempt_id=aid, what=clip(str(att.get("what", ""))))
            emitted += 1
            if att.get("result") is not None:
                emit(
                    ledger,
                    item,
                    "close",
                    str(att.get("at") or ""),
                    attempt_id=aid,
                    result=att.get("result"),
                    note=clip(str(att.get("note", ""))),
                )
                emitted += 1
        if rec.get("escalated"):
            emit(ledger, item, "escalate", "", cap=None)
            emitted += 1
    retired = legacy.with_suffix(".json.migrated")
    legacy.rename(retired)
    print(f"migrated {len(data['items'])} item(s), {emitted} event(s) → {ledger}")
    print(f"legacy document retired to {retired}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Record and enforce the attempt cap.")
    ap.add_argument("command", choices=["check", "start", "close", "status", "reset", "migrate"])
    ap.add_argument("item", nargs="?")
    ap.add_argument("--what", default="", help="what this attempt changes (required for start)")
    ap.add_argument("--result", choices=["pass", "fail"])
    ap.add_argument("--attempt-id", default="", help="the id `start` printed; close targets it")
    ap.add_argument("--note", default="")
    ap.add_argument("--reason", default="")
    ap.add_argument("--at", default="", help="timestamp; the caller supplies it")
    ap.add_argument("--ledger", default="")
    ap.add_argument("--gate", default=DEFAULT_GATE)
    ap.add_argument("--timeout", type=float, default=30.0, help="seconds to wait for the lock")
    args = ap.parse_args()
    gate_path = Path(args.gate)
    ledger = resolve_ledger(args.ledger, gate_path)
    kb_root = ledger.parent
    cap, cap_src = read_cap(gate_path)
    events, problems = read_jsonl(ledger)
    if problems:
        for p in problems:
            print(f"error: {p}", file=sys.stderr)
        print(
            "error: the attempt count cannot be trusted while an event is unreadable. Repair the log before relying on the cap.",
            file=sys.stderr,
        )
        return 2
    if args.command == "migrate":
        return migrate(Path(LEGACY_LEDGER) if not args.ledger else ledger.with_suffix(".json"), ledger)
    if args.command == "status":
        text, worst = render_status(fold(events, args.item or None), cap, cap_src)
        print(text)
        return worst
    if not args.item:
        print("error: this command needs an <item>", file=sys.stderr)
        return 2
    st = fold(events, args.item).get(args.item, ItemState())
    if args.command == "check":
        if st.used >= cap:
            print(
                f"CAP REACHED. {args.item}: {st.used}/{cap} attempts used. Escalate with the history; a fourth attempt will not fix what three could not."
            )
            for i, a in enumerate(st.attempts, 1):
                print(f"  {i}. {a.result or 'in-flight':<10} {a.what}" + (f" ({a.note})" if a.note else ""))
            return 1
        stale = st.open_attempt()
        if stale:
            print(
                f"attempt {st.used} is still open ('{stale.what}', id {stale.attempt_id}). Close it with --result before starting another"
            )
            return 1
        print(f"ok: {st.used}/{cap} used, {cap - st.used} remaining (read at this moment)")
        return 0
    if args.command == "start":
        if not args.what.strip():
            print(
                "error: --what is required. An attempt must name the failing check it addresses; 'try again' is not a fix.",
                file=sys.stderr,
            )
            return 2
        try:
            with kb_lock(kb_root, "ledger", purpose=f"start {args.item}", timeout_s=args.timeout):
                fresh, fresh_problems = read_jsonl(ledger)
                if fresh_problems:
                    for p in fresh_problems:
                        print(f"error: {p}", file=sys.stderr)
                    return 2
                st = fold(fresh, args.item).get(args.item, ItemState())
                if st.used >= cap:
                    print(f"REFUSED: {args.item} is at {st.used}/{cap}. Escalate instead.")
                    return 1
                stale = st.open_attempt()
                if stale:
                    print(
                        f"REFUSED: attempt {st.used} is still open ('{stale.what}', id {stale.attempt_id}). Close it before starting another."
                    )
                    return 1
                aid = uuid.uuid4().hex[:12]
                emit(ledger, args.item, "start", args.at, attempt_id=aid, what=clip(args.what))
        except LockTimeout as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(f"attempt {st.used + 1}/{cap} recorded for {args.item} (id {aid})")
        return 0
    if args.command == "close":
        if not args.result:
            print("error: --result pass|fail is required", file=sys.stderr)
            return 2
        target = None
        if args.attempt_id:
            target = next((a for a in st.attempts if a.attempt_id == args.attempt_id), None)
            if target is None:
                print(
                    f"error: no attempt {args.attempt_id!r} for {args.item}. Pass the id that `start` printed.",
                    file=sys.stderr,
                )
                return 2
            if target.result is not None:
                print(
                    f"error: attempt {args.attempt_id} is already {target.result}. A closed attempt is terminal.",
                    file=sys.stderr,
                )
                return 2
        else:
            target = st.open_attempt()
            if target is None:
                print(f"error: no open attempt for {args.item}", file=sys.stderr)
                return 2
        try:
            with kb_lock(kb_root, "ledger", purpose=f"close {args.item}", timeout_s=args.timeout):
                emit(
                    ledger,
                    args.item,
                    "close",
                    args.at,
                    attempt_id=target.attempt_id,
                    result=args.result,
                    note=clip(args.note),
                )
                if args.result == "fail" and st.used >= cap:
                    emit(ledger, args.item, "escalate", args.at, attempt_id=target.attempt_id, cap=cap)
        except LockTimeout as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if args.result == "fail" and st.used >= cap:
            print("attempt failed, cap reached. ESCALATE: report every failing check with the full attempt history.")
            return 1
        left = cap - st.used
        print(
            f"attempt {target.attempt_id} {args.result}"
            + (f", {left} remaining" if args.result == "fail" else ", resolved")
        )
        return 0
    if not args.reason.strip():
        print(
            "error: --reason is required. Clearing an attempt history is a human act and the reason is kept.",
            file=sys.stderr,
        )
        return 2
    try:
        with kb_lock(kb_root, "ledger", purpose=f"reset {args.item}", timeout_s=args.timeout):
            emit(ledger, args.item, "reset", args.at, reason=clip(args.reason))
    except LockTimeout as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"{args.item}: new epoch opened, {args.reason.strip()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
