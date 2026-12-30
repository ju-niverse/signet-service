# Written by signet's export_tools.py. Do not edit here.
"""What more than one of the tools needs."""

from __future__ import annotations
import os
import re
from pathlib import Path

ARTIFACT_GRAPH: list[tuple[int, str, list[str]]] = [
    (1, "spec.md", []),
    (1, "sources.json", []),
    (1, "jira-comments.md", []),
    (2, "claims.json", ["spec.md", "jira-comments.md", "sources.json"]),
    (2, "gaps.md", ["spec.md", "sources.json"]),
    (2, "risk-register.md", ["spec.md"]),
    (3, "questions.md", ["gaps.md", "claims.json"]),
    (4, "requirements.md", ["claims.json", "questions.md"]),
    (4, "kb-promotions.md", ["requirements.md"]),
    (5, "rbt-analysis.md", ["requirements.md", "risk-register.md", "kb-promotions.md"]),
    (5, "testcases.md", ["requirements.md", "rbt-analysis.md"]),
    (6, "test-execution-log.md", ["testcases.md"]),
]
HASH_PREFIX_LEN = 16


def inputs_for(artifact_name: str) -> list[str]:
    """Local inputs the named artifact derives from. Unknown artifact -> []."""
    for _stage, name, inputs in ARTIFACT_GRAPH:
        if name == artifact_name:
            return list(inputs)
    return []


def content_hash(path: str | Path) -> str:
    """The canonical artifact hash: sha256 of the whole file, truncated."""
    import hashlib
    from pathlib import Path as _P

    return hashlib.sha256(_P(path).read_bytes()).hexdigest()[:HASH_PREFIX_LEN]


_FM_BLOCK_RE = re.compile("\\A---\\r?\\n.*?\\r?\\n---[ \\t]*\\r?\\n?", re.S)


def strip_frontmatter(text: str) -> str:
    """The artifact's body: everything after a leading YAML frontmatter block."""
    return _FM_BLOCK_RE.sub("", text, count=1)


def body_hash(path: str | Path) -> str:
    """sha256 of the artifact's BODY, ignoring its frontmatter."""
    import hashlib
    from pathlib import Path as _P

    text = _P(path).read_text(encoding="utf-8", errors="replace")
    return hashlib.sha256(strip_frontmatter(text).encode()).hexdigest()[:HASH_PREFIX_LEN]


def resolve_within(root: Path, candidate: str | Path) -> Path | None:
    """`root / candidate` resolved, or None when it escapes `root`."""
    try:
        root = root.resolve()
        q = Path(candidate)
        target = q.resolve() if q.is_absolute() else (root / q).resolve()
    except (OSError, ValueError):
        return None
    if target != root and root not in target.parents:
        return None
    return target


def kb_root_of(path: Path) -> Path | None:
    """Walk up to the .qa-kb root. A story folder lives at <kb>/<epic>/<story>."""
    for parent in [path, *path.parents]:
        if parent.name == ".qa-kb":
            return parent
        if (parent / ".qa-kb").is_dir():
            return parent / ".qa-kb"
    return None


PIPE_BUF_LIMIT = 4096


def write_text_atomic(path: str | Path, text: str) -> None:
    """Write `text` so a concurrent reader sees either the old file or the new one."""
    import tempfile

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_json_atomic(path: str | Path, obj: object) -> None:
    """`write_text_atomic` for JSON, emitting the toolkit's existing byte shape."""
    import json

    write_text_atomic(path, json.dumps(obj, indent=2) + "\n")


def append_jsonl(path: str | Path, obj: object) -> None:
    """Append one JSON object as one line, atomically with respect to other appenders."""
    import json

    line = json.dumps(obj, separators=(",", ":"), ensure_ascii=False) + "\n"
    encoded = line.encode("utf-8")
    if len(encoded) > PIPE_BUF_LIMIT:
        raise ValueError(
            f"event is {len(encoded)} bytes, over the {PIPE_BUF_LIMIT}-byte atomic-append limit. Truncate its free-text fields rather than risking an interleaved line"
        ) from None
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as fh:
        fh.write(line)
