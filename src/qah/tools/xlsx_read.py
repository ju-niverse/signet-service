# Written by signet's export_tools.py. Do not edit here.
"""Read an xlsx file and emit a markdown or JSON summary."""

from __future__ import annotations
import argparse
import datetime
import json
import sys
from pathlib import Path
from typing import Any

OPENPYXL_HINT = "error: openpyxl not installed. Run:\n  pipx inject siignet 'openpyxl==3.1.5'"
try:
    from openpyxl import load_workbook
except ImportError:
    load_workbook = None


def _struck_rows(ws: Any) -> set[str]:
    """First non-empty cell of every row whose text is struck through."""
    out: set[str] = set()
    for row in ws.iter_rows(min_row=2):
        struck = [str(c.value)[:60] for c in row if c.value not in (None, "") and c.font is not None and c.font.strike]
        if not struck:
            continue
        out.add(max(struck, key=len))
    return out


def _format_cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime.datetime):
        if value.hour == 0 and value.minute == 0 and (value.second == 0):
            return value.date().isoformat()
        return value.isoformat(sep=" ")
    if isinstance(value, datetime.date):
        return value.isoformat()
    return str(value)


MAX_DECLARED_CELLS = 2000000


def _declared_cells(ws: Any) -> int:
    """Cells the sheet CLAIMS to have. Reported before any of them are read."""
    return max(ws.max_row or 0, 0) * max(ws.max_column or 0, 0)


def _trim_rows_cols(rows: list[tuple[Any, ...]]) -> list[list[str]]:
    formatted = [[_format_cell(c) for c in r] for r in rows]
    while formatted and all((c == "" for c in formatted[-1])):
        formatted.pop()
    if not formatted:
        return []
    max_len = max((len(r) for r in formatted))
    for r in formatted:
        if len(r) < max_len:
            r.extend([""] * (max_len - len(r)))
    last_nonempty = -1
    for idx in range(max_len):
        if any((r[idx] != "" for r in formatted)):
            last_nonempty = idx
    if last_nonempty < 0:
        return []
    return [r[: last_nonempty + 1] for r in formatted]


def _find_header_index(rows: list[list[str]]) -> int:
    for i, r in enumerate(rows):
        nonempty = sum((1 for c in r if c != ""))
        if nonempty >= 2:
            return i
    return 0


def _escape_md(cell: str) -> str:
    return cell.replace("|", "\\|").replace("\n", " ")


def _render_sheet_markdown(name: str, rows: list[list[str]], head: int, cols_max: int) -> str:
    if not rows:
        return f"## Sheet: {name} (empty)\n"
    ncols = min(len(rows[0]), cols_max)
    clipped = [r[:ncols] for r in rows]
    clipped_note = ""
    if len(rows[0]) > cols_max:
        clipped_note = f", clipped to first {cols_max} of {len(rows[0])} columns"
    header_idx = _find_header_index(clipped)
    headers = clipped[header_idx]
    headers = [h if h else f"col{i + 1}" for i, h in enumerate(headers)]
    body_rows = clipped[header_idx + 1 : header_idx + 1 + head]
    remaining = len(clipped) - header_idx - 1 - len(body_rows)
    out: list[str] = []
    out.append(f"## Sheet: {name} ({len(rows)} rows × {len(rows[0])} cols){clipped_note}")
    out.append("| " + " | ".join((_escape_md(h) for h in headers)) + " |")
    out.append("|" + "|".join(["---"] * ncols) + "|")
    for r in body_rows:
        out.append("| " + " | ".join((_escape_md(c) for c in r)) + " |")
    if remaining > 0:
        out.append(f"_… {remaining} more data rows_")
    out.append("")
    return "\n".join(out)


def _build_json(name: str, rows: list[list[str]], head: int, cols_max: int) -> dict[str, Any]:
    if not rows:
        return {"sheet": name, "rows": 0, "cols": 0, "headers": [], "sample": []}
    total_cols = len(rows[0])
    ncols = min(total_cols, cols_max)
    clipped = [r[:ncols] for r in rows]
    header_idx = _find_header_index(clipped)
    headers = clipped[header_idx]
    headers = [h if h else f"col{i + 1}" for i, h in enumerate(headers)]
    body_rows = clipped[header_idx + 1 : header_idx + 1 + head]
    sample = [dict(zip(headers, r, strict=False)) for r in body_rows]
    return {
        "sheet": name,
        "rows": len(rows),
        "cols": total_cols,
        "cols_shown": ncols,
        "headers": headers,
        "sample": sample,
    }


def main() -> int:
    if load_workbook is None:
        print(OPENPYXL_HINT, file=sys.stderr)
        return 3
    parser = argparse.ArgumentParser(description="Read an xlsx and emit markdown/JSON.")
    parser.add_argument("path", help="Path to .xlsx file")
    parser.add_argument("--sheet", help="Only emit this sheet (by name)")
    parser.add_argument("--head", type=int, default=5, help="Sample rows per sheet (default 5)")
    parser.add_argument(
        "--cols-max", type=int, default=40, help="Clip very wide sheets to N leftmost columns (default 40)"
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of markdown")
    parser.add_argument("--list-sheets", action="store_true", help="Print sheet names only (one per line) and exit")
    args = parser.parse_args()
    p = Path(args.path)
    if not p.exists():
        print(f"error: file not found: {p}", file=sys.stderr)
        return 2
    try:
        wb = load_workbook(p, read_only=True, data_only=True)
    except Exception as exc:
        print(
            f"error: workbook appears encrypted or not a readable xlsx ({type(exc).__name__}: {exc})", file=sys.stderr
        )
        return 2
    sheets = wb.sheetnames
    if args.list_sheets:
        for name in sheets:
            print(name)
        return 0
    if args.sheet:
        if args.sheet not in sheets:
            print(f"error: sheet '{args.sheet}' not in workbook. Available: {sheets}", file=sys.stderr)
            return 2
        sheets = [args.sheet]
    json_outputs: list[dict[str, Any]] = []
    md_outputs: list[str] = []
    struck_total = 0
    for name in sheets:
        ws = wb[name]
        declared = _declared_cells(ws)
        if declared > MAX_DECLARED_CELLS:
            print(
                f"error: {name} declares {declared:,} cells ({ws.max_row:,} rows x {ws.max_column:,} columns), over the {MAX_DECLARED_CELLS:,} this reader will materialise.\n       The file is {p.stat().st_size:,} bytes, so the declared dimension is almost certainly wrong rather than the content being that large - a stray value or format applied to a whole column does this.\n       Ask for the sheet re-saved with its real used range, or export the range you need as CSV. Do not summarise a file that could not be read.",
                file=sys.stderr,
            )
            return 2
        raw = list(ws.iter_rows(values_only=True))
        struck = _struck_rows(ws)
        struck_total += len(struck)
        if struck:
            print(
                f"warning: {name}: {len(struck)} row(s) carry STRIKETHROUGH text - formatting that the values do not show: {', '.join(sorted(struck)[:6])}"
                + (" ..." if len(struck) > 6 else ""),
                file=sys.stderr,
            )
        rows = _trim_rows_cols(raw)
        if args.json:
            json_outputs.append(_build_json(name, rows, args.head, args.cols_max))
        else:
            md_outputs.append(_render_sheet_markdown(name, rows, args.head, args.cols_max))
    if args.json:
        print(json.dumps(json_outputs, ensure_ascii=False, indent=2))
    else:
        print("\n".join(md_outputs))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
