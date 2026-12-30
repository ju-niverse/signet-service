# Written by signet's export_tools.py. Do not edit here.
"""Measure suite health from Playwright JSON-reporter output: pass rate, duration, flake rate."""

from __future__ import annotations
import argparse
import json
import math
import re
import sys
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

DEFAULT_MIN_PASS_RATE = 99.5
DEFAULT_MAX_FLAKE_RATE = 0.5
DEFAULT_MAX_QUARANTINE_DAYS = 14
SINCE_RE = re.compile("\\bsince[:\\s]+(\\d{4}-\\d{2}-\\d{2})\\b", re.I)
QUARANTINE_TYPES = ("fixme", "fail")
GATE_TYPES = ("skip",)
FAILED_STATUSES = ("failed", "timedOut", "interrupted")
NOISE = (
    (re.compile("\\x1b\\[[0-9;]*m"), ""),
    (re.compile("(?:[A-Za-z]:)?[\\w./\\\\-]*[\\w.-]+\\.\\w{1,5}:\\d+(?::\\d+)?"), "<loc>"),
    (re.compile("\\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\\b"), "<uuid>"),
    (re.compile("\\b0x[0-9a-fA-F]+\\b"), "<hex>"),
    (re.compile("\\b\\d+(?:\\.\\d+)?m?s\\b"), "<dur>"),
    (re.compile("\\b\\d+\\b"), "<n>"),
    (re.compile("\\s+"), " "),
)


def signature(message: str) -> str:
    """Collapse an error message to the shape shared by every occurrence of one root cause."""
    out = message or ""
    for pattern, repl in NOISE:
        out = pattern.sub(repl, out)
    return out.strip()[:200]


def iter_specs(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Walk the nested suite tree and yield every spec, with the file it came from."""
    for suite in node.get("suites") or []:
        yield from iter_specs(suite)
    yield from (node.get("specs") or [])


def _reports_in(obj: object) -> list[dict[str, Any]]:
    """A Playwright report is an object with `suites`. A list of them is also accepted."""
    if isinstance(obj, dict):
        return [obj] if "suites" in obj else []
    if isinstance(obj, list):
        out: list[dict[str, Any]] = []
        for item in obj:
            out.extend(_reports_in(item))
        return out
    return []


def load_reports(path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    files = sorted(path.glob("*.json")) if path.is_dir() else [path]
    reports: list[dict[str, Any]] = []
    problems: list[str] = []
    for f in files:
        try:
            obj = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            problems.append(f"{f}: {exc}")
            continue
        found = _reports_in(obj)
        if not found:
            problems.append(f"{f}: no Playwright report, no `suites` key")
            continue
        for r in found:
            r.setdefault("_source", str(f))
        reports.extend(found)
    return (reports, problems)


def percentile(values: list[float], pct: float) -> float:
    """Nearest-rank percentile: `ceil(p/100 * N)`, 1-indexed. No numpy, no interpolation."""
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(pct / 100.0 * len(ordered)) - 1))
    return ordered[idx]


def project_note(entry: dict[str, Any]) -> str:
    """The projects an entry covers, shown only when it does not cover them all."""
    return f"  [{', '.join(entry['projects'])} only]" if entry.get("conditional") else ""


def analyse(reports: list[dict[str, Any]], today: date, max_quarantine_days: int) -> dict[str, Any]:
    """Compute the rates, the flake signatures and the quarantine register."""
    passed = failed = skipped = flaky = 0
    durations: list[float] = []
    flakes: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    quarantine: list[dict[str, Any]] = []
    gates: list[dict[str, Any]] = []
    shards: list[dict[str, Any]] = []
    for rep in reports:
        cfg = rep.get("config") or {}
        shard = cfg.get("shard") or {}
        shards.append(
            {
                "source": rep.get("_source"),
                "shard": f"{shard.get('current')}/{shard.get('total')}" if shard else "unsharded",
                "duration_ms": (rep.get("stats") or {}).get("duration"),
                "retries_configured": cfg.get("retries"),
            }
        )
        for spec in iter_specs(rep):
            title = str(spec.get("title") or "<untitled>")
            file_ref = str(spec.get("file") or rep.get("_source") or "?")
            runs = list(spec.get("tests") or [])
            arrivals: list[tuple[dict[str, Any], str | None]] = [(ann, None) for ann in spec.get("annotations") or []]
            for test in runs:
                project = str(test.get("projectName") or "") or None
                arrivals.extend(((ann, project) for ann in test.get("annotations") or []))
            grouped: dict[tuple[str, str, str, str], dict[str, Any]] = {}
            for ann, project in arrivals:
                kind = str(ann.get("type") or "").lower()
                if kind not in QUARANTINE_TYPES and kind not in GATE_TYPES:
                    continue
                desc = str(ann.get("description") or "")
                entry = grouped.get((file_ref, title, kind, desc))
                if entry is not None:
                    if project and project not in entry["projects"]:
                        entry["projects"].append(project)
                    continue
                entry = {
                    "test": title,
                    "file": file_ref,
                    "type": kind,
                    "reason": desc or None,
                    "projects": [project] if project else [],
                }
                if kind in GATE_TYPES:
                    entry["unexplained"] = not desc
                    gates.append(entry)
                else:
                    m = SINCE_RE.search(desc)
                    since = m.group(1) if m else None
                    age = (today - date.fromisoformat(since)).days if since else None
                    entry["since"] = since
                    entry["age_days"] = age
                    entry["over_age"] = age is not None and age > max_quarantine_days
                    quarantine.append(entry)
                grouped[file_ref, title, kind, desc] = entry
            for entry in grouped.values():
                entry["conditional"] = bool(entry["projects"]) and len(entry["projects"]) < len(runs)
            for test in spec.get("tests") or []:
                results = test.get("results") or []
                status = str(test.get("status") or "")
                for r in results:
                    if isinstance(r.get("duration"), (int, float)):
                        durations.append(float(r["duration"]))
                if status == "skipped" or (results and all((str(r.get("status")) == "skipped" for r in results))):
                    skipped += 1
                    continue
                attempts = [str(r.get("status")) for r in results]
                recovered = (
                    len(attempts) > 1
                    and attempts[-1] == "passed"
                    and any((a in FAILED_STATUSES for a in attempts[:-1]))
                )
                if status == "flaky" or recovered:
                    flaky += 1
                    passed += 1
                    first_fail: dict[str, Any] = next(
                        (r for r in results if str(r.get("status")) in FAILED_STATUSES), {}
                    )
                    msg = str((first_fail.get("error") or {}).get("message") or "")
                    flakes.append(
                        {
                            "test": title,
                            "file": file_ref,
                            "attempts": len(results),
                            "signature": signature(msg) or "<no error message recorded>",
                        }
                    )
                elif attempts and attempts[-1] == "passed":
                    passed += 1
                elif status == "expected":
                    passed += 1
                else:
                    failed += 1
                    last_fail: dict[str, Any] = next(
                        (r for r in reversed(results) if str(r.get("status")) in FAILED_STATUSES), {}
                    )
                    msg = str((last_fail.get("error") or {}).get("message") or "")
                    failures.append(
                        {
                            "test": title,
                            "file": file_ref,
                            "attempts": len(results),
                            "signature": signature(msg) or "<no error message recorded>",
                        }
                    )
    executed = passed + failed
    clusters: dict[str, dict[str, Any]] = {}
    for entry in flakes + failures:
        slot = clusters.setdefault(entry["signature"], {"count": 0, "tests": []})
        slot["count"] += 1
        if entry["test"] not in slot["tests"]:
            slot["tests"].append(entry["test"])
    return {
        "reports": len(reports),
        "shards": shards,
        "executed": executed,
        "passed": passed,
        "failed": failed,
        "skipped": skipped,
        "flaky": flaky,
        "pass_rate": round(100.0 * passed / executed, 2) if executed else 0.0,
        "flake_rate": round(100.0 * flaky / executed, 2) if executed else 0.0,
        "p95_test_ms": round(percentile(durations, 95), 1),
        "flakes": flakes,
        "failures": failures,
        "signatures": clusters,
        "quarantine": quarantine,
        "gates": gates,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Measure suite health from Playwright JSON-reporter output.")
    ap.add_argument("input_path", help="a Playwright JSON report, or a directory of them")
    ap.add_argument("--at", required=True, help="today's date (YYYY-MM-DD), never read from the clock")
    ap.add_argument("--check", action="store_true", help="fail on a breached threshold")
    ap.add_argument("--min-pass-rate", type=float, default=DEFAULT_MIN_PASS_RATE)
    ap.add_argument("--max-flake-rate", type=float, default=DEFAULT_MAX_FLAKE_RATE)
    ap.add_argument("--max-quarantine-days", type=int, default=DEFAULT_MAX_QUARANTINE_DAYS)
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args()
    try:
        today = date.fromisoformat(args.at)
    except ValueError:
        print(f"error: --at is not an ISO date: {args.at!r}", file=sys.stderr)
        return 2
    path = Path(args.input_path)
    if not path.exists():
        print(f"error: input not found: {path}", file=sys.stderr)
        return 2
    reports, problems = load_reports(path)
    if not reports:
        for p in problems:
            print(f"error: {p}", file=sys.stderr)
        print(f"error: no Playwright report read from {path}", file=sys.stderr)
        return 2
    a = analyse(reports, today, args.max_quarantine_days)
    breaches: list[str] = []
    if a["executed"] == 0:
        breaches.append("the report executed no test: zero failures is not a clean run")
    else:
        if a["pass_rate"] < args.min_pass_rate:
            breaches.append(f"pass rate {a['pass_rate']}% < {args.min_pass_rate}%")
        if a["flake_rate"] > args.max_flake_rate:
            breaches.append(f"flake rate {a['flake_rate']}% > {args.max_flake_rate}%")
    stale = [q for q in a["quarantine"] if q["over_age"]]
    undated = [q for q in a["quarantine"] if q["since"] is None]
    if stale:
        breaches.append(f"{len(stale)} quarantined test(s) older than {args.max_quarantine_days} days")
    if undated:
        breaches.append(f"{len(undated)} quarantined test(s) carry no `since:` date")
    unexplained = [g for g in a["gates"] if g["unexplained"]]
    if unexplained:
        breaches.append(f"{len(unexplained)} skipped test(s) record no reason at all")
    if args.json:
        print(json.dumps({**a, "breaches": breaches, "parse_problems": problems}, indent=2))
        return 1 if breaches or a["flaky"] or a["failed"] else 0
    print(f"{a['reports']} report(s) · {a['executed']} executed · {a['skipped']} skipped")
    for p in problems:
        print(f"  unreadable: {p}")
    print(
        f"  pass rate  {a['pass_rate']}%   flake rate (pass-on-retry)  {a['flake_rate']}%   p95 test  {a['p95_test_ms']}ms"
    )
    for s in a["shards"]:
        print(f"    shard {s['shard']}  wall {s['duration_ms']}ms  retries={s['retries_configured']}")
    if a["flaky"]:
        print(
            f"\n  {a['flaky']} test(s) PASSED ONLY ON RETRY. The runner reported these as green:\n  a suite that needs a second attempt did not deterministically pass, and shipping\n  on that number is a vacuous pass. Retries are instrumentation, not treatment."
        )
        for f in a["flakes"]:
            print(f"    {f['test']}  ({f['attempts']} attempts)  {f['file']}")
    if a["failed"]:
        print(f"\n  {a['failed']} test(s) failed outright:")
        for f in a["failures"][:20]:
            print(f"    {f['test']}  {f['file']}")
        if len(a["failures"]) > 20:
            print(f"    … {len(a['failures']) - 20} more")
    if a["signatures"]:
        n_sig = len(a["signatures"])
        print(f"\n  {n_sig} distinct failure signature(s), cite one for a `flake` verdict:")
        for sig, meta in sorted(a["signatures"].items(), key=lambda kv: -kv[1]["count"]):
            print(f"    x{meta['count']}  {sig}")
            print(f"          tests: {', '.join(meta['tests'][:4])}")
    if a["quarantine"]:
        print(f"\n  quarantine register ({len(a['quarantine'])} test(s)):")
        for q in a["quarantine"]:
            age = f"{q['age_days']}d" if q["age_days"] is not None else "UNDATED"
            undated_note = "  cannot be aged" if q["since"] is None else ""
            flag = "  OVER SLA" if q["over_age"] else undated_note
            print(f"    [{q['type']}] {q['test']}  {age}{flag}{project_note(q)}")
            print(f"          {q['reason'] or '(no reason recorded)'}")
        print(
            "    Quarantine is a triage queue, not a trash can. An entry with no `since:` date\n    never ages out, so it is a finding whatever its root cause turns out to be."
        )
    if a["gates"]:
        print(f"\n  configuration gates ({len(a['gates'])} test(s) skipped by a condition):")
        for g in a["gates"][:20]:
            print(f"    [{g['type']}] {g['test']}{project_note(g)}")
            print(f"          {g['reason'] or 'NO REASON RECORDED, so it cannot be reviewed'}")
        if len(a["gates"]) > 20:
            print(f"    … {len(a['gates']) - 20} more")
        print(
            "    A gate states the data or environment it needs, so it does not age out the way\n    a quarantine entry does. It is still coverage you are not getting: a gate that\n    never opens is a test that never runs."
        )
    if args.check:
        if breaches:
            print("\nFAIL:")
            for b in breaches:
                print(f"  {b}")
            return 1
        print("\nevery threshold held.")
        return 0
    return 1 if a["flaky"] or a["failed"] or breaches else 0


if __name__ == "__main__":
    raise SystemExit(main())
