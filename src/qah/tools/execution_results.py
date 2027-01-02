# Written by signet's export_tools.py. Do not edit here.
"""Read a stage-6 execution log into result rows, and check its evidence actually exists."""

from __future__ import annotations
import argparse
import json
import re
import sys
from pathlib import Path
from _common import NOT_APPLICABLE, _split_md_row, parse_testcases, resolve_input, resolve_within, strip_md

LOG_NAME = "test-execution-log.md"
MARKS_NAME = "marks.json"
CASES_NAME = "testcases.md"
RETIRED_FLAGS = ("--write", "--check", "--out")
RETIRED_HINT = 'error: {flag} is retired: test-result.csv was replaced by the sprint workbook in 2.11.0. Record results with:\n  qah tool workbook_build.py <workbook.xlsx> --sprint "<label>" --story <story-dir> --run <run-id> --write'
COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "tc": ("tc", "tc id", "tc_id", "case", "test case"),
    "ac": ("ac_mapping", "ac", "ac mapping", "acs"),
    "status": ("status", "verdict", "result"),
    "actual": ("actual", "actual result", "observed"),
    "evidence": ("evidence", "evidence path", "capture"),
    "rerun": ("re-run", "rerun", "re run", "retry"),
    "incident": ("incident", "defect ref", "defect", "bug"),
}
REQUIRED_COLUMNS = ("tc", "status")
VERDICTS_OWING_EVIDENCE = {"pass", "fail"}
FAILED = {"fail"}
KNOWN_VERDICTS = ("not run", "not-run", "blocked", "passed", "failed", "pass", "fail", "skipped", "deferred", "waived")
TC_ID_RE = re.compile("TC-[A-Za-z0-9._-]+")
QUALIFIER_RE = re.compile("\\s*\\([^)]*\\)\\s*$")
CITATION_SPLIT_RE = re.compile("\\s*(?:\\||,)\\s*")
STAGE7_CONTENT: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "classifies a failure's cause",
        re.compile(
            "^#+ .*\\b(product|test[- ]case)\\s+(finding|defect)s?\\b|\\b(classified|classification)\\b[^.\\n]{0,30}\\b(product|test|env|flake)\\b",
            re.I | re.M,
        ),
    ),
    ("evaluates exit criteria", re.compile("^#+ .*\\bexit\\s+(criteri\\w+|check)\\b", re.I | re.M)),
    ("recommends an action", re.compile("^\\s*\\**recommendation\\**\\s*:|\\brecommend(?:s|ed|ing)?\\b", re.I | re.M)),
    ("decides go/no-go", re.compile("\\bgo\\s*/\\s*no[- ]?go\\b|\\bconditional go\\b", re.I)),
)


def stage7_content(log_text: str) -> list[str]:
    """Judgements found in a stage-6 log, which belong to stage 7."""
    found = []
    seen: set[tuple[int, str]] = set()
    for label, pattern in STAGE7_CONTENT:
        for m in pattern.finditer(log_text):
            line = log_text[: m.start()].count("\n") + 1
            if (line, label) in seen:
                continue
            seen.add((line, label))
            phrase = " ".join(m.group(0).split())[:64]
            found.append(f"line {line}: {label}, {phrase!r}; that is stage 7's call")
    return sorted(found, key=lambda s: int(s.split()[1].rstrip(":")))


def tc_id_of(cell: str) -> str:
    """The case id in a cell that may carry a parenthetical after it."""
    m = TC_ID_RE.search(strip_md(cell))
    return m.group(0) if m else strip_md(cell).strip()


def verdict_of(cell: str) -> str:
    """The verdict a status cell states, ignoring any qualifier after it."""
    text = _norm(cell)
    for v in KNOWN_VERDICTS:
        if text == v or text.startswith(v + " ") or text.startswith(v + "("):
            return {"passed": "pass", "failed": "fail", "not-run": "not run"}.get(v, v)
    return text


def _listed(items: list[str], head: int = 4) -> str:
    """Enumerate a truncated list so the text cannot disagree with its own count."""
    shown = ", ".join(items[:head])
    rest = len(items) - head
    return f"{shown} (+{rest} more)" if rest > 0 else shown


def _norm(cell: str) -> str:
    return strip_md(cell).strip().lower()


def _is_blank(cell: str) -> bool:
    """Whether a cell means "nothing here", including when it says why."""
    text = _norm(cell)
    return text in NOT_APPLICABLE or QUALIFIER_RE.sub("", text) in NOT_APPLICABLE


def split_citations(cell: str) -> list[str]:
    """Split a citation cell on `,` or `|`, but never inside a parenthetical."""
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    for ch in cell.strip():
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        if depth == 0 and ch in ",|":
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    return [part.strip() for part in parts if part.strip()]


def cited_paths(cell: str) -> list[str]:
    """Every path a citation cell names. One cell routinely carries two captures."""
    if _is_blank(cell):
        return []
    return [unquote(part) for part in split_citations(cell)]


def resolve_citation(story: Path, rel: str) -> str | None:
    """The on-disk path a citation means, or None if it resolves to nothing."""
    for candidate in (rel, QUALIFIER_RE.sub("", rel).strip()):
        if not candidate:
            continue
        target = resolve_within(story, candidate)
        if target is not None and target.exists():
            return candidate
    return None


def parse_log(text: str) -> tuple[list[dict[str, str]], list[str]]:
    """Result rows keyed by canonical column name, plus problems found reading the table."""
    rows: list[dict[str, str]] = []
    problems: list[str] = []
    mapping: dict[int, str] | None = None
    width = 0
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped.startswith("|"):
            mapping = None
            continue
        cells = _split_md_row(stripped)
        if not cells:
            continue
        if set("".join(cells)) <= set("-: "):
            continue
        if mapping is None:
            found: dict[int, str] = {}
            for i, cell in enumerate(cells):
                name = _norm(cell)
                for canonical, aliases in COLUMN_ALIASES.items():
                    if name in aliases and canonical not in found.values():
                        found[i] = canonical
            if all((c in found.values() for c in REQUIRED_COLUMNS)):
                mapping, width = (found, len(cells))
            continue
        if len(cells) != width:
            problems.append(
                f"{LOG_NAME}:{lineno}: {len(cells)} cells but the header declares {width} (likely an unescaped '|' inside a cell)"
            )
            continue
        row = {name: strip_md(cells[i]).strip() for i, name in mapping.items()}
        if not row.get("tc") or _is_blank(row["tc"]):
            continue
        rows.append({k: row.get(k, "") for k in COLUMN_ALIASES})
    return (rows, problems)


def read_case_set(story: Path) -> dict[str, dict[str, str]]:
    """Title and AC per case, from the signed-off `testcases.md` that owns those facts."""
    md = story / CASES_NAME
    if not md.exists():
        return {}
    return {
        tc.tc_id: {"Title": strip_md(tc.title), "AC": tc.meta.get("ac", "")}
        for tc in parse_testcases(md.read_text(encoding="utf-8"))
    }


def captures_for(evidence_root: Path, tc: str) -> list[str]:
    """Every capture filed under the case's own folder, in a stable order."""
    case_dir = evidence_root / tc
    if not case_dir.is_dir():
        return []
    return sorted(
        (p.name for p in case_dir.iterdir() if p.is_file() and (not p.name.startswith(".")) and (p.name != MARKS_NAME))
    )


def unquote(cell: str) -> str:
    """A cited path with its wrapping quotes removed."""
    text = cell.strip()
    for q in ('"', "'"):
        if len(text) >= 2 and text.startswith(q) and text.endswith(q):
            return text[1:-1].strip()
    return text


def cited_exists(story: Path, cited: str) -> bool | None:
    """Whether EVERY path a row cites is on disk. None when the row cites no path at all."""
    paths = cited_paths(cited)
    if not paths:
        return None
    return all((resolve_citation(story, rel) is not None for rel in paths))


def missing_citations(story: Path, cited: str) -> list[str]:
    """The cited paths that are not on disk. Named, because one of two is the useful case."""
    return [rel for rel in cited_paths(cited) if resolve_citation(story, rel) is None]


def build(story: Path) -> tuple[list[dict[str, str]], list[str], dict[str, int]]:
    log_text = (story / LOG_NAME).read_text(encoding="utf-8")
    rows, findings = parse_log(log_text)
    findings += stage7_content(log_text)
    cases = read_case_set(story)
    evidence_root = story / "evidence"
    out: list[dict[str, str]] = []
    for row in rows:
        tc = tc_id_of(row["tc"])
        files = captures_for(evidence_root, tc)
        status = verdict_of(row["status"])
        cited = row["evidence"]
        on_disk = cited_exists(story, cited)
        case = cases.get(tc, {})
        resolved = [r for r in (resolve_citation(story, c) for c in cited_paths(cited)) if r]
        elsewhere = [rel for rel in resolved if not rel.startswith(f"evidence/{tc}/")]
        if status in VERDICTS_OWING_EVIDENCE and (not files) and (not elsewhere):
            findings.append(
                f"{tc}: {row['status'] or '(no status)'} with no capture under evidence/{tc}/ and none cited elsewhere: a verdict with no artefact behind it is a claim, not a result"
            )
        if on_disk is False:
            gone = missing_citations(story, cited)
            findings.append(f"{tc}: cites {len(gone)} path(s) not on disk: " + ", ".join((f"'{g}'" for g in gone)))
        if status in FAILED and _is_blank(row["rerun"]):
            findings.append(
                f"{tc}: FAIL with an empty Re-run cell. Stage 6 re-runs every failure once, and whether it reproduced is the one thing stage 7 cannot reconstruct later"
            )
        if cases and tc not in cases:
            findings.append(f"{tc}: has a result row but is not in {CASES_NAME}")
        out.append(
            {
                "TC ID": tc,
                "Title": case.get("Title", ""),
                "AC": case.get("AC", "") or row["ac"],
                "Status": row["status"],
                "Actual": row["actual"],
                "Re-run": row["rerun"],
                "Incident": row["incident"],
                "Evidence Cited": cited,
                "Evidence Files": " | ".join(files),
                "Evidence Path": f"evidence/{tc}/" if files else "",
                "Evidence Elsewhere": " | ".join(elsewhere),
                "Evidence On Disk": "" if on_disk is None else "yes" if on_disk else "NO",
            }
        )
    recorded = {r["TC ID"] for r in out}
    unrecorded = [tc for tc in sorted(cases) if tc not in recorded]
    if unrecorded:
        findings.append(
            f"{len(unrecorded)} case(s) in the set with no row in the log: an unrecorded case is Not Run, and Not Run is a result that has to be written down: {_listed(unrecorded)}"
        )
    if evidence_root.is_dir():
        orphans = sorted((d.name for d in evidence_root.iterdir() if d.is_dir() and d.name not in recorded))
        if orphans:
            findings.append(
                f"{len(orphans)} case(s) have captures under evidence/ but no row in the log: somebody ran them and did not record the result: {_listed(orphans)}"
            )
    counts: dict[str, int] = {}
    for r in out:
        key = verdict_of(r["Status"]) or "(blank)"
        counts[key] = counts.get(key, 0) + 1
    return (out, findings, counts)


def main() -> int:
    for flag in RETIRED_FLAGS:
        if any((a == flag or a.startswith(flag + "=") for a in sys.argv[1:])):
            print(RETIRED_HINT.format(flag=flag), file=sys.stderr)
            return 2
    parser = argparse.ArgumentParser(
        description="Read a stage-6 execution log into result rows and check its evidence."
    )
    parser.add_argument("story", help="story directory, or the path to test-execution-log.md")
    parser.add_argument("--json", action="store_true", help="machine-readable report")
    args = parser.parse_args()
    log_path = resolve_input(args.story, LOG_NAME)
    if log_path is None:
        return 2
    story = log_path.parent
    rows, findings, counts = build(story)
    if not rows:
        print(f"error: no result row parsed from {log_path}", file=sys.stderr)
        return 2
    with_evidence = sum((1 for r in rows if r["Evidence Files"]))
    if args.json:
        print(
            json.dumps(
                {
                    "log": str(log_path),
                    "rows": len(rows),
                    "with_evidence": with_evidence,
                    "status_counts": counts,
                    "findings": findings,
                },
                indent=2,
            )
        )
    else:
        spread = ", ".join((f"{k} {v}" for k, v in sorted(counts.items())))
        print(f"{len(rows)} result rows ({spread}); {with_evidence} carry a capture on disk")
        for f in findings:
            print(f"  {f}")
        if not findings:
            print("no findings: every verdict cites a capture that exists")
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
