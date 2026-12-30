# Written by signet's export_tools.py. Do not edit here.
"""Flip the `status` field in YAML frontmatter (.md) or top-level JSON keys (.json), and stamp the artifact's provenance at the same moment."""

from __future__ import annotations
import argparse
import json
import re
import sys
from pathlib import Path
from _common import body_hash, content_hash, inputs_for, write_text_atomic

INPUTS_BLOCK_RE = re.compile("^inputs:\\s*\\n(?:[ \\t]+\\S.*\\n?)*", re.M)


def build_inputs(target: Path) -> tuple[dict[str, str], dict[str, str], list[str]]:
    """Hash each local input the artifact derives from."""
    names = inputs_for(target.name)
    found, bodies, missing = ({}, {}, [])
    for name in names:
        src = target.parent / name
        if not src.exists():
            missing.append(name)
            continue
        found[name] = content_hash(src)
        bodies[name] = body_hash(src)
    return (found, bodies, missing)


def stamp_md(text: str, hashes: dict[str, str], backfilled: bool = False, bodies: dict[str, str] | None = None) -> str:
    m = re.match("^---\\n(.*?\\n)---", text, re.S)
    if not m:
        raise ValueError("no YAML frontmatter to stamp")
    fm = INPUTS_BLOCK_RE.sub("", m.group(1))
    fm = re.sub("^inputs_body:\\n(?:[ \\t]+\\S.*\\n)*", "", fm, flags=re.M)
    fm = re.sub("^backfilled:.*\\n", "", fm, flags=re.M)
    block = "inputs:\n" + "".join((f"  {k}: {v}\n" for k, v in sorted(hashes.items())))
    if bodies:
        block += "inputs_body:\n" + "".join((f"  {k}: {v}\n" for k, v in sorted(bodies.items())))
    if backfilled:
        block += "backfilled: true\n"
    return text[: m.start(1)] + fm.rstrip("\n") + "\n" + block + text[m.end(1) :]


def stamp_json(
    text: str, hashes: dict[str, str], backfilled: bool = False, bodies: dict[str, str] | None = None
) -> str:
    data = json.loads(text)
    data["inputs"] = dict(sorted(hashes.items()))
    if bodies:
        data["inputs_body"] = dict(sorted(bodies.items()))
    if backfilled:
        data["backfilled"] = True
    else:
        data.pop("backfilled", None)
    return json.dumps(data, indent=2) + "\n"


YAML_FM_RE = re.compile("^---\\n(.*?)\\n---\\n", re.DOTALL)
YAML_STATUS_RE = re.compile("^(\\s*status:\\s*)(\\S+)(.*)$", re.M)
YAML_SIGNOFF_RE = re.compile("^(\\s*sign_off_source:\\s*)(\\S+)(.*)$", re.M)


def flip_md(text: str, target: str, sign_off_source: str | None, require_from: str | None) -> tuple[str, str]:
    m = YAML_FM_RE.match(text)
    if not m:
        raise ValueError("no YAML frontmatter found at start of file (expected '---' fence)")
    fm = m.group(1)
    sm = YAML_STATUS_RE.search(fm)
    if not sm:
        raise ValueError("frontmatter has no `status:` field")
    current = sm.group(2)
    if require_from is not None and current != require_from:
        raise ValueError(f"--require-from {require_from!r} but current status is {current!r}")
    if current == target and (sign_off_source is None or _md_signoff_matches(fm, sign_off_source)):
        return (text, current)
    new_fm = YAML_STATUS_RE.sub(f"\\g<1>{target}\\g<3>", fm, count=1)
    if sign_off_source is not None:
        if YAML_SIGNOFF_RE.search(new_fm):
            new_fm = YAML_SIGNOFF_RE.sub(f"\\g<1>{sign_off_source}\\g<3>", new_fm, count=1)
        else:
            new_fm = re.sub(
                "^(\\s*status:\\s*\\S+.*)$", f"\\1\\nsign_off_source: {sign_off_source}", new_fm, count=1, flags=re.M
            )
    new_text = text[: m.start(1)] + new_fm + text[m.end(1) :]
    return (new_text, current)


def _md_signoff_matches(fm: str, expected: str) -> bool:
    sm = YAML_SIGNOFF_RE.search(fm)
    return sm is not None and sm.group(2) == expected


def flip_json(text: str, target: str, sign_off_source: str | None, require_from: str | None) -> tuple[str, str]:
    obj = json.loads(text)
    if "status" not in obj:
        raise ValueError("JSON has no top-level `status` key")
    current = obj["status"]
    if require_from is not None and current != require_from:
        raise ValueError(f"--require-from {require_from!r} but current status is {current!r}")
    if current == target and (sign_off_source is None or obj.get("sign_off_source") == sign_off_source):
        return (text, current)
    obj["status"] = target
    if sign_off_source is not None:
        obj["sign_off_source"] = sign_off_source
    return (json.dumps(obj, indent=2) + "\n", current)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("path", help="Path to .md (with YAML frontmatter) or .json")
    ap.add_argument("--to", required=True, help="Target status value (e.g. signed-off)")
    ap.add_argument("--sign-off-source", help="Optional sign_off_source value to set")
    ap.add_argument("--require-from", help="Reject if current status != this value")
    ap.add_argument(
        "--stamp-inputs", action="store_true", help="Record the sha256 of each local input, from the shared graph"
    )
    ap.add_argument("--backfilled", action="store_true", help="Mark the stamp retroactive: weaker than real provenance")
    ap.add_argument("--dry-run", action="store_true", help="Print planned change; do not write")
    args = ap.parse_args()
    p = Path(args.path)
    if not p.exists():
        print(f"error: file not found: {p}", file=sys.stderr)
        return 2
    text = p.read_text(encoding="utf-8")
    try:
        if p.suffix == ".json":
            new_text, prior = flip_json(text, args.to, args.sign_off_source, args.require_from)
        else:
            new_text, prior = flip_md(text, args.to, args.sign_off_source, args.require_from)
    except (ValueError, json.JSONDecodeError) as e:
        print(f"error: {p}: {e}", file=sys.stderr)
        return 1
    stamped, note = (new_text, "")
    if args.stamp_inputs:
        hashes, bodies, missing = build_inputs(p)
        if not hashes and (not missing):
            note = " · no inputs in the graph for this artifact (root or untracked)"
        else:
            try:
                stamped = (
                    stamp_json(new_text, hashes, args.backfilled, bodies)
                    if p.suffix == ".json"
                    else stamp_md(new_text, hashes, args.backfilled, bodies)
                )
            except (ValueError, json.JSONDecodeError) as e:
                print(f"error: {p}: cannot stamp provenance: {e}", file=sys.stderr)
                return 1
            note = f" · stamped {len(hashes)} input(s)"
            if args.backfilled:
                note += " (backfilled: records agreement now, not derivation)"
            if missing:
                note += f" · MISSING on disk: {', '.join(missing)}"
    if stamped == text:
        print(f"ok: {p} status already {args.to!r}, provenance unchanged (no-op)")
        return 0
    if args.dry_run:
        print(
            f"would flip {p}: status {prior!r} → {args.to!r}"
            + (f" + sign_off_source = {args.sign_off_source!r}" if args.sign_off_source else "")
            + note
        )
        return 0
    write_text_atomic(p, stamped)
    print(
        f"flipped {p}: status {prior!r} → {args.to!r}"
        + (f" + sign_off_source = {args.sign_off_source!r}" if args.sign_off_source else "")
        + note
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
