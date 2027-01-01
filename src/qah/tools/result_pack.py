# Written by signet's export_tools.py. Do not edit here.
"""Build a self-contained result pack a reviewer can read without this repository."""

from __future__ import annotations
import argparse
import html
import json
import re
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import evidence_marks
import execution_results
from _common import copy_file_atomic, resolve_input, resolve_within, write_text_atomic

PACK_DIRNAME = "pack"
PAGE_NAME = "index.html"
RETIRED_FILES = ("test-result.csv",)
PALETTE: dict[str, str] = {
    "void": "oklch(8%    0.010 265)",
    "paper": "oklch(13%   0.014 265)",
    "surface": "oklch(17%   0.016 265)",
    "sunk": "oklch(10.5% 0.012 265)",
    "ink": "oklch(96%   0.006 262)",
    "ink-soft": "oklch(80%   0.010 263)",
    "ink-faint": "oklch(62%   0.012 264)",
    "rule": "oklch(26%   0.014 265)",
    "rule-firm": "oklch(38%   0.016 265)",
    "accent": "oklch(76%   0.17   50)",
    "accent-wash": "oklch(76%   0.17   50 / 0.13)",
    "v-pass": "oklch(76%   0.13  165)",
    "v-fail": "oklch(70%   0.15   22)",
    "v-model": "oklch(84%   0.10   95)",
    "v-skip": "oklch(62%   0.010 264)",
}
FAMILIES = {
    "f-body": "ui-sans-serif, -apple-system, system-ui, sans-serif",
    "f-mono": "ui-monospace, SFMono-Regular, Menlo, monospace",
}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}
VERDICT_CLASS = {"pass": "v-pass", "fail": "v-fail", "blocked": "v-model", "not run": "v-skip"}


def page_css() -> str:
    tokens = "\n".join((f"    --{k}: {v};" for k, v in PALETTE.items()))
    fams = "\n".join((f"    --{k}: {v};" for k, v in FAMILIES.items()))
    return f":root {{\n{tokens}\n{fams}\n}}\n* {{ box-sizing: border-box; }}\nbody {{\n    margin: 0; padding: 2.5rem 1.5rem 5rem;\n    background: var(--void); color: var(--ink);\n    font-family: var(--f-body); line-height: 1.5;\n}}\nmain {{ max-width: 78rem; margin: 0 auto; }}\nh1 {{ font-size: 1.6rem; margin: 0 0 .4rem; letter-spacing: -.01em; }}\nh2 {{ font-size: 1.1rem; margin: 2.5rem 0 .75rem; color: var(--ink-soft); }}\n.sub {{ color: var(--ink-faint); margin: 0 0 2rem; font-size: .9rem; }}\n.counts {{ display: flex; flex-wrap: wrap; gap: .5rem; margin: 0 0 2rem; padding: 0; list-style: none; }}\n.counts li {{\n    background: var(--surface); border: 1px solid var(--rule);\n    border-radius: 6px; padding: .35rem .7rem; font-size: .85rem;\n}}\n.counts b {{ font-family: var(--f-mono); font-weight: 600; }}\n.scroll {{ overflow-x: auto; border: 1px solid var(--rule); border-radius: 8px; background: var(--paper); }}\ntable {{ border-collapse: collapse; width: 100%; font-size: .85rem; }}\nth, td {{ text-align: left; padding: .55rem .7rem; border-bottom: 1px solid var(--rule); vertical-align: top; }}\nth {{ background: var(--sunk); color: var(--ink-soft); font-weight: 600; white-space: nowrap; }}\ntbody tr:last-child td {{ border-bottom: 0; }}\ntd.tc {{ font-family: var(--f-mono); white-space: nowrap; }}\n.pill {{\n    display: inline-block; padding: .1rem .5rem; border-radius: 999px;\n    font-size: .75rem; font-weight: 600; color: var(--void); white-space: nowrap;\n}}\n.v-pass {{ background: var(--v-pass); }}\n.v-fail {{ background: var(--v-fail); }}\n.v-model {{ background: var(--v-model); }}\n.v-skip {{ background: var(--v-skip); }}\n.findings {{ border: 1px solid var(--v-fail); border-radius: 8px; padding: 1rem 1.25rem; background: var(--paper); }}\n.findings ul {{ margin: .5rem 0 0; padding-left: 1.1rem; }}\n.findings li {{ margin: .3rem 0; font-size: .88rem; }}\n.ok {{ color: var(--v-pass); }}\nfigure {{ margin: 0 0 1.25rem; }}\nfigure img {{\n    max-width: 100%; height: auto; display: block;\n    border: 1px solid var(--rule-firm); border-radius: 6px; background: var(--sunk);\n}}\n{evidence_marks.CSS}\nfigcaption {{ color: var(--ink-faint); font-size: .8rem; margin-top: .4rem; font-family: var(--f-mono); }}\ndetails {{ border: 1px solid var(--rule); border-radius: 8px; background: var(--paper); margin: 0 0 .6rem; }}\nsummary {{ cursor: pointer; padding: .7rem 1rem; display: flex; gap: .8rem; align-items: baseline; flex-wrap: wrap; }}\nsummary::marker {{ color: var(--ink-faint); }}\n.ev-tc {{ font-family: var(--f-mono); font-weight: 600; }}\n.ev-what {{ color: var(--ink-soft); font-size: .88rem; flex: 1 1 20rem; }}\n.ev-n {{ color: var(--ink-faint); font-size: .78rem; }}\n.ev-body {{ padding: 0 1rem 1rem; }}\n.none {{ color: var(--ink-faint); font-style: italic; font-size: .85rem; }}\na {{ color: var(--accent); }}\nfooter {{ margin-top: 3rem; padding-top: 1rem; border-top: 1px solid var(--rule); color: var(--ink-faint); font-size: .8rem; }}"


def verdict_pill(status: str) -> str:
    cls = VERDICT_CLASS.get(status.strip().lower(), "v-skip")
    return f"""<span class="pill {cls}">{html.escape(status.strip() or "—")}</span>"""


def result_table(rows: list[dict[str, str]]) -> str:
    cols = ("TC ID", "Title", "AC", "Status", "Actual", "Re-run", "Incident")
    head = "".join((f"<th>{html.escape(c)}</th>" for c in cols))
    body = []
    for r in rows:
        cells = [f"""<td class="tc">{html.escape(r["TC ID"])}</td>"""]
        for c in cols[1:]:
            if c == "Status":
                cells.append(f"<td>{verdict_pill(r[c])}</td>")
            else:
                cells.append(f"<td>{html.escape(r.get(c, '') or '—')}</td>")
        body.append("<tr>" + "".join(cells) + "</tr>")
    return (
        '<div class="scroll"><table><thead><tr>'
        + head
        + "</tr></thead><tbody>"
        + "".join(body)
        + "</tbody></table></div>"
    )


def evidence_section(story: Path, rows: list[dict[str, str]]) -> str:
    """One entry per case, embedding EVERY capture it has rather than a representative one."""
    out = []
    for r in rows:
        tc = r["TC ID"]
        own = [f"evidence/{tc}/{f}" for f in (r["Evidence Files"] or "").split(" | ") if f]
        borrowed = [f for f in (r.get("Evidence Elsewhere") or "").split(" | ") if f]
        files = own + borrowed
        n = f'<span class="ev-n">{len(files)} captures</span>' if len(files) > 1 else ""
        if files:
            figs = []
            for src in files:
                name = Path(src).name
                note = "" if src in own else f" &#183; filed under {html.escape(Path(src).parent.name)}"
                if Path(name).suffix.lower() in IMAGE_SUFFIXES:
                    marks = evidence_marks.read_marks((story / src).parent)[0].get(name, [])
                    media = f'<div class="shot"><img src="{html.escape(src)}" alt="{html.escape(tc)}: {html.escape(name)}" loading="lazy">{evidence_marks.overlay(story / src, marks)}</div>'
                else:
                    media = f'<a href="{html.escape(src)}">{html.escape(name)}</a>'
                figs.append(
                    f"<figure>{media}<figcaption>{html.escape(tc)} &#183; {html.escape(name)}{note}</figcaption></figure>"
                )
            body = "".join(figs)
        else:
            body = '<p class="none">No capture filed for this case.</p>'
        out.append(
            f"""<details><summary><span class="ev-tc">{html.escape(tc)}</span><span class="ev-what">{html.escape(r.get("Title") or r.get("Actual") or "")}</span>{n}</summary><div class="ev-body">{body}</div></details>"""
        )
    return "".join(out)


def render(story: Path, rows: list[dict[str, str]], findings: list[str], counts: dict[str, int]) -> str:
    story_name = story.name
    tally = "".join((f"<li>{html.escape(k)} <b>{v}</b></li>" for k, v in sorted(counts.items())))
    with_ev = sum((1 for r in rows if r["Evidence Files"]))
    if findings:
        items = "".join((f"<li>{html.escape(f)}</li>" for f in findings))
        finding_block = f'<div class="findings"><strong>{len(findings)} finding(s)</strong><ul>{items}</ul></div>'
    else:
        finding_block = '<p class="ok">No findings: every verdict cites a capture that exists.</p>'
    return f'<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n<meta name="viewport" content="width=device-width, initial-scale=1">\n<title>Result pack: {html.escape(story_name)}</title>\n<style>\n{page_css()}\n</style>\n</head>\n<body>\n<main>\n<h1>Result pack: {html.escape(story_name)}</h1>\n<p class="sub">{len(rows)} cases · {with_ev} carry a capture on disk. Every figure below comes from\n<code>test-execution-log.md</code> and the evidence folder; nothing here was retyped.</p>\n<ul class="counts">{tally}</ul>\n\n<h2>Checks</h2>\n{finding_block}\n\n<h2>Results</h2>\n{result_table(rows)}\n\n<h2>Evidence</h2>\n{evidence_section(story, rows)}\n\n<footer>Generated by <code>result_pack.py</code>. This pack is self-contained: every path is\nrelative, so zipping the directory keeps each citation resolving. It was not published anywhere.</footer>\n</main>\n</body>\n</html>\n'


def readme(story_name: str, rows: list[dict[str, str]], findings: list[str]) -> str:
    with_ev = sum((1 for r in rows if r["Evidence Files"]))
    verdict = (
        f"{len(findings)} finding(s). See `index.html`."
        if findings
        else "No findings: every verdict cites a capture that exists."
    )
    return f"# Result pack: {story_name}\n\nSelf-contained: the result table and every capture it cites, so this folder can be handed on\nwithout the repository. Zip it and the relative paths still resolve.\n\n| File | What it is |\n| --- | --- |\n| `index.html` | the report: results, the checks, and the captures per case |\n| `evidence/<TC-ID>/` | the captures, one folder per case |\n\nThe cases and their results across the sprint live in the sprint workbook\n(`sprints/<sprint>/workbook.xlsx`), not here. This pack is generated, so regenerate rather than\nedit:\n\n```sh\nqah tool result_pack.py <story-dir> --write\n```\n\n{len(rows)} cases, {with_ev} carrying a capture. {verdict}\n\n## This pack was not published\n\nIt is built here and published, if at all, by a person who has opened it. A story report carries\nlive figures and screenshots of real screens, and `disclosure_check.py` clears the repository\nrather than a report: it cannot see a leak that carries no forbidden token, which is the shape of\na page of rated figures. Reasoning:\n`docs/decisions/implemented/process/2026-08-28-story-report-artifacts.md`.\n"


def pack_files(story: Path, rows: list[dict[str, str]], findings: list[str], counts: dict[str, int]) -> dict[str, str]:
    """Every text file the pack contains, keyed by its path relative to the pack root."""
    name = story.name
    return {PAGE_NAME: render(story, rows, findings, counts), "README.md": readme(name, rows, findings)}


def captures(story: Path, rows: list[dict[str, str]]) -> list[tuple[Path, str]]:
    """(source, relative-destination) for every capture the rows cite."""
    out = []
    for r in rows:
        tc = r["TC ID"]
        for name in (r["Evidence Files"] or "").split(" | "):
            if name:
                out.append((story / "evidence" / tc / name, f"evidence/{tc}/{name}"))
        for rel in (r.get("Evidence Elsewhere") or "").split(" | "):
            if rel:
                out.append((story / rel, rel))
    return sorted(set(out))


SECRET_HEADER_RE = re.compile(
    "(authorization|cookie|set-cookie|proxy-authorization|x-api-key|api-key|x-auth-token|x-[\\w-]*token|bearer)", re.I
)
SECRET_PARAM_RE = re.compile(
    "^(access[_-]?token|id[_-]?token|refresh[_-]?token|token|api[_-]?key|apikey|key|secret|client[_-]?secret|password|passwd|pwd|sig|signature|auth|session|sid)$",
    re.I,
)
REDACTED = "[REDACTED BY result_pack]"


def _redact_url(value: str) -> tuple[str, int]:
    """Blank any credential-bearing query parameter, keeping the rest of the URL readable."""
    if "?" not in value or "://" not in value:
        return (value, 0)
    try:
        parts = urlsplit(value)
    except ValueError:
        return (value, 0)
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    if not pairs:
        return (value, 0)
    n = 0
    out = []
    for k, v in pairs:
        if v and SECRET_PARAM_RE.match(k):
            out.append((k, REDACTED))
            n += 1
        else:
            out.append((k, v))
    if not n:
        return (value, 0)
    return (urlunsplit(parts._replace(query=urlencode(out))), n)


def _redact(value: object) -> tuple[object, int]:
    """Walk a parsed capture, blanking credential VALUES. Returns (new, redactions)."""
    if isinstance(value, dict):
        name = value.get("name")
        if isinstance(name, str) and SECRET_HEADER_RE.search(name) and ("value" in value):
            return ({**{k: v for k, v in value.items() if k != "value"}, "value": REDACTED}, 1)
        out: dict[object, object] = {}
        n = 0
        for k, v in value.items():
            if isinstance(k, str) and SECRET_HEADER_RE.search(k):
                out[k], hit = (REDACTED, 1)
            else:
                out[k], hit = _redact(v)
            n += hit
        return (out, n)
    if isinstance(value, list):
        items, n = ([], 0)
        for v in value:
            item, hit = _redact(v)
            items.append(item)
            n += hit
        return (items, n)
    if isinstance(value, str):
        return _redact_url(value)
    return (value, 0)


def copy_capture(src: Path, dest: Path) -> str:
    """Copy one capture into the pack. Returns what happened, for the caller to report."""
    try:
        raw = src.read_text(encoding="utf-8")
    except (UnicodeDecodeError, ValueError):
        copy_file_atomic(src, dest)
        return "binary"
    try:
        doc = json.loads(raw)
    except json.JSONDecodeError:
        copy_file_atomic(src, dest)
        return "unredactable" if SECRET_HEADER_RE.search(raw) else "clean"
    cleaned, n = _redact(doc)
    if not n:
        copy_file_atomic(src, dest)
        return "clean"
    write_text_atomic(dest, json.dumps(cleaned, indent=2, ensure_ascii=False) + "\n")
    return "redacted"


def main() -> int:
    parser = argparse.ArgumentParser(description="Build a self-contained stage-6 result pack.")
    parser.add_argument("story", help="story directory, or the path to test-execution-log.md")
    parser.add_argument("--out", help=f"pack directory (default: <story>/{PACK_DIRNAME})")
    parser.add_argument("--write", action="store_true", help="write the pack")
    parser.add_argument("--check", action="store_true", help="compare against the pack on disk")
    args = parser.parse_args()
    log_path = resolve_input(args.story, execution_results.LOG_NAME)
    if log_path is None:
        return 2
    story = log_path.parent
    rows, findings, counts = execution_results.build(story)
    if not rows:
        print(f"error: no result row parsed from {log_path}", file=sys.stderr)
        return 2
    findings = [*findings, *evidence_marks.story_findings(story, rows)]
    pack = Path(args.out) if args.out else story / PACK_DIRNAME
    files = pack_files(story, rows, findings, counts)
    shots = captures(story, rows)
    stale: list[str] = []
    redacted: list[str] = []
    unredactable: list[str] = []
    if args.check:
        if not pack.is_dir():
            print(f"error: no pack at {pack}. Run with --write", file=sys.stderr)
            return 2
        for rel, text in files.items():
            target = pack / rel
            if not target.is_file():
                stale.append(f"{rel} is missing from the pack")
            elif target.read_text(encoding="utf-8") != text:
                stale.append(f"{rel} no longer matches the story")
        for _src, rel in shots:
            if not (pack / rel).is_file():
                stale.append(f"{rel} is cited but absent from the pack")
        stale += [
            f"{rel} is retired (the sprint workbook replaced it). Run with --write to remove it"
            for rel in RETIRED_FILES
            if (pack / rel).is_file()
        ]
    elif args.write:
        pack.mkdir(parents=True, exist_ok=True)
        for rel in RETIRED_FILES:
            if (pack / rel).is_file():
                (pack / rel).unlink()
                print(f"removed {rel}: retired, the sprint workbook replaced it")
        for rel, text in files.items():
            write_text_atomic(pack / rel, text)
        for src, rel in shots:
            dest = resolve_within(pack, rel)
            if dest is None:
                stale.append(f"{rel} would be written outside the pack, so it was not copied")
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            if src.is_file():
                outcome = copy_capture(src, dest)
                if outcome == "redacted":
                    redacted.append(rel)
                elif outcome == "unredactable":
                    unredactable.append(rel)
            else:
                stale.append(f"{rel} could not be copied: the source is absent")
    total = sum((1 for src, _ in shots if src.is_file()))
    print(f"{len(rows)} cases · {total} capture(s) · {len(files)} generated file(s) → {pack}")
    if args.write:
        print(f"wrote {pack}")
    if args.check:
        print("STALE: the pack no longer matches the story" if stale else "in sync: the pack matches the story")
    for rel in redacted:
        print(f"  redacted credential value(s) in {rel}: the pack is a distribution artifact")
    for rel in unredactable:
        stale.append(
            f"{rel} carries something credential-shaped and will not parse, so it was copied UNREDACTED. Read it before the pack leaves this machine, or redact it at source"
        )
    for s in stale:
        print(f"  {s}")
    for f in findings:
        print(f"  {f}")
    if not findings and (not stale):
        print("no findings: every verdict cites a capture that exists")
    return 1 if findings or stale else 0


if __name__ == "__main__":
    raise SystemExit(main())
