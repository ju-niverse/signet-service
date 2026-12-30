# Written by signet's export_tools.py. Do not edit here.
"""Convert a saved `getJiraIssue` MCP tool-result file (with HTML-format fields) into verbatim Markdown (comments, description, or both) and emit a small metadata summary (parent, labels, components, priority, links, attachments, comment count). Uses Microsoft `markitdown` for HTML → Markdown so we don't hand-roll an Atlassian Document Format walker."""

from __future__ import annotations
import argparse
import io
import json
import sys
from pathlib import Path
from typing import Any
from _common import write_json_atomic, write_text_atomic

try:
    from markitdown import MarkItDown
except ImportError:
    print("error: markitdown not installed. Run:\n  pipx inject siignet 'markitdown[html]'", file=sys.stderr)
    raise SystemExit(3) from None
_MD = MarkItDown()


def html_to_md(html: str) -> str:
    """Convert an HTML string to Markdown via markitdown."""
    if not html or not isinstance(html, str):
        return ""
    stream = io.BytesIO(html.encode("utf-8"))
    result = _MD.convert_stream(stream, file_extension=".html")
    return str(result.text_content).strip()


def _first_node(payload: dict[str, Any]) -> dict[str, Any]:
    nodes = (payload.get("issues") or {}).get("nodes") or []
    if not nodes:
        raise ValueError("payload has no `issues.nodes[0]`, so not a getJiraIssue response?")
    first = nodes[0]
    if not isinstance(first, dict):
        raise ValueError("`issues.nodes[0]` is not an object, so not a getJiraIssue response?")
    return first


def render_comments(payload: dict[str, Any], key: str) -> str:
    node = _first_node(payload)
    fields = node.get("fields") or {}
    comments_obj = fields.get("comment") or {}
    comments = comments_obj.get("comments") or []
    out = [f"# {key}: Jira Comments (verbatim)\n", f"Total comments: {len(comments)}\n", "---\n"]
    for i, c in enumerate(comments, 1):
        author = (c.get("author") or {}).get("displayName") or "unknown"
        created = c.get("created", "")
        body = c.get("body") or ""
        body_md = html_to_md(body) if isinstance(body, str) else ""
        out.append(f"\n## Comment {i} · {author} · {created}\n\n{body_md}\n\n---\n")
    return "".join(out)


def render_description(payload: dict[str, Any], key: str) -> str:
    node = _first_node(payload)
    fields = node.get("fields") or {}
    desc = fields.get("description") or ""
    desc_md = html_to_md(desc) if isinstance(desc, str) else ""
    summary = fields.get("summary") or ""
    return f"# {key}: {summary}\n\n{desc_md}\n"


def build_summary(payload: dict[str, Any]) -> dict[str, Any]:
    node = _first_node(payload)
    f = node.get("fields") or {}
    parent = (f.get("parent") or {}).get("key")
    issue_links = []
    for link in f.get("issuelinks") or []:
        issue_links.append(
            {
                "type": (link.get("type") or {}).get("name"),
                "inward": (link.get("inwardIssue") or {}).get("key"),
                "outward": (link.get("outwardIssue") or {}).get("key"),
            }
        )
    attachments = [
        {"filename": a.get("filename"), "size": a.get("size"), "mimeType": a.get("mimeType")}
        for a in f.get("attachment") or []
    ]
    return {
        "key": node.get("key"),
        "summary": f.get("summary"),
        "issuetype": (f.get("issuetype") or {}).get("name"),
        "status": (f.get("status") or {}).get("name"),
        "parent": parent,
        "labels": f.get("labels") or [],
        "components": [c.get("name") for c in f.get("components") or []],
        "priority": (f.get("priority") or {}).get("name"),
        "fix_versions": [v.get("name") for v in f.get("fixVersions") or []],
        "issue_links": issue_links,
        "attachments": attachments,
        "comment_count": (f.get("comment") or {}).get("total") or len((f.get("comment") or {}).get("comments") or []),
        "updated": f.get("updated"),
        "url": node.get("webUrl"),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("path", help="Path to saved getJiraIssue JSON tool-result file")
    ap.add_argument("--comments-out", help="Write jira-comments.md to this path")
    ap.add_argument("--description-out", help="Write description.md to this path")
    ap.add_argument("--summary-out", help="Write summary.json to this path")
    args = ap.parse_args()
    if not (args.comments_out or args.description_out or args.summary_out):
        ap.error("at least one of --comments-out / --description-out / --summary-out is required")
    p = Path(args.path)
    if not p.exists():
        print(f"error: file not found: {p}", file=sys.stderr)
        return 2
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        print(f"error: not valid JSON: {e}", file=sys.stderr)
        return 1
    try:
        node = _first_node(payload)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    key = node.get("key", "<unknown>")
    if args.comments_out:
        write_text_atomic(Path(args.comments_out), render_comments(payload, key))
        print(f"wrote {args.comments_out}")
    if args.description_out:
        write_text_atomic(Path(args.description_out), render_description(payload, key))
        print(f"wrote {args.description_out}")
    if args.summary_out:
        write_json_atomic(Path(args.summary_out), build_summary(payload))
        print(f"wrote {args.summary_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
