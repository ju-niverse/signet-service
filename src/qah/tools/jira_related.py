# Written by signet's export_tools.py. Do not edit here.
"""Extract a ticket's related set from saved Jira JSON, and flag what changes its meaning."""

from __future__ import annotations
import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

CR_TOKEN_RE = re.compile("(?<![A-Za-z])CR(?![A-Za-z])")
CR_PHRASE_RE = re.compile("^\\s*(?:\\[[^\\]]*\\]\\s*)?change[ -]request\\s*(?:[:\\-–—]|\\bto\\b)", re.I)
WS_RE = re.compile("\\s+")


def normalise(summary: str) -> str:
    """Casefolded, whitespace-collapsed summary, for comparing two titles."""
    return WS_RE.sub(" ", (summary or "").strip()).casefold()


def find_issue(blob: object) -> dict[str, Any] | None:
    """The issue object, wherever the saved response wrapped it."""
    if not isinstance(blob, dict):
        return None
    if "fields" in blob and isinstance(blob.get("fields"), dict):
        return blob
    nodes = (blob.get("issues") or {}).get("nodes") if isinstance(blob.get("issues"), dict) else None
    if isinstance(nodes, list) and nodes and isinstance(nodes[0], dict):
        return nodes[0]
    return None


def _row(issue: dict[str, Any], link_type: str, direction: str, origin: str) -> dict[str, Any]:
    """One row in `sources.json:issue_links[]`."""
    fields = issue.get("fields") or {}
    return {
        "type": link_type,
        "direction": direction,
        "key": issue.get("key", ""),
        "summary": (fields.get("summary") or "").strip(),
        "issuetype": (fields.get("issuetype") or {}).get("name") or "",
        "status": (fields.get("status") or {}).get("name") or "",
        "origin": origin,
        "fetched": False,
    }


def related_of(issue: dict[str, Any]) -> list[dict[str, Any]]:
    """Every declared relationship, as one row each, in a stable order."""
    fields = issue.get("fields") or {}
    rows: list[dict[str, Any]] = []
    for link in fields.get("issuelinks") or []:
        link_type = (link.get("type") or {}).get("name") or "linked"
        for side, direction in (("outwardIssue", "outward"), ("inwardIssue", "inward")):
            linked = link.get(side)
            if isinstance(linked, dict):
                rows.append(_row(linked, link_type, direction, "issuelinks"))
    for sub in fields.get("subtasks") or []:
        if isinstance(sub, dict):
            rows.append(_row(sub, "Parent/Child", "outward", "subtasks"))
    merged: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not row["key"]:
            continue
        existing = merged.get(row["key"])
        if existing is None:
            merged[row["key"]] = row
            continue
        origins = set(existing["origin"].split("+")) | {row["origin"]}
        existing["origin"] = "+".join(sorted(origins))
        if existing["type"] != row["type"]:
            existing["type"] = f"{existing['type']} / {row['type']}"
    return sorted(merged.values(), key=lambda r: (r["origin"], r["key"]))


def flags(rows: list[dict[str, Any]]) -> dict[str, list[Any]]:
    """Findings about the SET, which no single row can show."""
    by_summary: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if row["summary"]:
            by_summary.setdefault(normalise(row["summary"]), []).append(row)
    duplicates = [
        {"summary": group[0]["summary"], "keys": [f"{r['key']} ({r['status']})" for r in group]}
        for group in by_summary.values()
        if len(group) > 1
    ]
    change_requests = [r for r in rows if CR_TOKEN_RE.search(r["summary"]) or CR_PHRASE_RE.match(r["summary"])]
    return {"duplicate_summaries": duplicates, "change_requests": change_requests}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("path", help="saved Jira issue JSON (MCP result or REST response)")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument(
        "--stories-only", action="store_true", help="keep only issuetype Story -- the rest stay unfetched"
    )
    args = parser.parse_args()
    path = Path(args.path)
    if not path.is_file():
        print(f"error: file not found: {path}", file=sys.stderr)
        return 2
    try:
        blob = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"error: cannot read {path}: {exc}", file=sys.stderr)
        return 2
    issue = find_issue(blob)
    if issue is None:
        print(f"error: no issue object in {path} - expected `fields` or `issues.nodes[0]`", file=sys.stderr)
        return 2
    rows = related_of(issue)
    if args.stories_only:
        rows = [r for r in rows if r["issuetype"] == "Story"]
    found = flags(rows)
    if args.json:
        print(json.dumps({"key": issue.get("key"), "related": rows, "flags": found}, indent=2))
        return 1 if found["duplicate_summaries"] or found["change_requests"] else 0
    key = issue.get("key", "?")
    print(f"{key}: {len(rows)} related")
    by_origin: dict[str, int] = {}
    by_type: dict[str, int] = {}
    for row in rows:
        by_origin[row["origin"]] = by_origin.get(row["origin"], 0) + 1
        by_type[row["issuetype"] or "?"] = by_type.get(row["issuetype"] or "?", 0) + 1
    if rows:
        print("  by origin: " + " · ".join((f"{k} {v}" for k, v in sorted(by_origin.items()))))
        print("  by type:   " + " · ".join((f"{k} {v}" for k, v in sorted(by_type.items()))))
    for dupe in found["duplicate_summaries"]:
        print(f"  DUPLICATE  {', '.join(dupe['keys'])} share one summary: {dupe['summary'][:62]!r}")
    for cr in found["change_requests"]:
        print(
            f"  CHANGE-REQ {cr['key']} ({cr['status']}) {cr['summary'][:56]!r} - route to the contradiction scan, not the coverage list"
        )
    return 1 if found["duplicate_summaries"] or found["change_requests"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
