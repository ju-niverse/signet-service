# Written by signet's export_tools.py. Do not edit here.
"""What more than one of the tools needs."""

from __future__ import annotations
import os
import re
from pathlib import Path
from typing import Any

YamlScalar = str | int | bool | list["YamlScalar"] | None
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


def strip_yaml_comment(value: str) -> str:
    """Drop a trailing ` #` comment that is not inside quotes."""
    out, quote = ([], None)
    for i, ch in enumerate(value):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 or value[i - 1] in " \t"):
            break
        out.append(ch)
    return "".join(out).strip()


def yaml_scalar(value: str) -> YamlScalar:
    value = strip_yaml_comment(value)
    if len(value) >= 2 and value[0] == value[-1] and (value[0] in "\"'"):
        return value[1:-1]
    if value.lower() in ("null", "~", ""):
        return None
    if value.lower() in ("true", "false"):
        return value.lower() == "true"
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        return [] if not inner else [yaml_scalar(p) for p in inner.split(",")]
    if re.fullmatch("-?\\d+", value):
        return int(value)
    return value


def parse_profile(text: str) -> tuple[dict[str, Any], list[str]]:
    """Return (data, unparsed_lines). Nesting deeper than one level is reported."""
    data: dict[str, Any] = {}
    unparsed: list[str] = []
    section: str | None = None
    for lineno, raw in enumerate(text.splitlines(), start=1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip())
        line = raw.strip()
        if line.startswith("- "):
            unparsed.append(f"line {lineno}: block list items are not supported (use an inline list): {line}")
            continue
        if ":" not in line:
            unparsed.append(f"line {lineno}: not a key: value pair, {line}")
            continue
        key, _, rest = line.partition(":")
        key = key.strip()
        rest = rest.strip()
        if indent == 0:
            if rest in ("", "#") or strip_yaml_comment(rest) == "":
                section = key
                data.setdefault(key, {})
            else:
                section = None
                data[key] = yaml_scalar(rest)
        else:
            if section is None:
                unparsed.append(f"line {lineno}: indented key with no parent: {key}")
                continue
            if not isinstance(data.get(section), dict):
                data[section] = {}
            if strip_yaml_comment(rest) == "" and rest not in ("null", "~"):
                unparsed.append(f"line {lineno}: nesting deeper than one level is not supported: {section}.{key}")
                continue
            data[section][key] = yaml_scalar(rest)
    return (data, unparsed)


ENTRY_BLOCK_RE_TPLS = (
    "(^---[ \\t]*\\nentry_id:\\s*{entry_id}\\s*\\n(?:(?!---[ \\t]*$)[^\\n]*\\n)*?---[ \\t]*$)",
    "(```yaml\\s*\\nentry_id:\\s*{entry_id}\\s*\\n(?:[^\\n]*\\n)*?```)",
)


def profile_get(data: dict[str, Any], dotted: str) -> Any:
    """Read a `section.key` (or bare `key`) from a profile in either shape."""
    if dotted in data:
        return data[dotted]
    section, _, key = dotted.partition(".")
    if not key:
        return data.get(section)
    block = data.get(section)
    return block.get(key) if isinstance(block, dict) else None


def kb_root_of(path: Path) -> Path | None:
    """Walk up to the .qa-kb root. A story folder lives at <kb>/<epic>/<story>."""
    for parent in [path, *path.parents]:
        if parent.name == ".qa-kb":
            return parent
        if (parent / ".qa-kb").is_dir():
            return parent / ".qa-kb"
    return None


PIPE_BUF_LIMIT = 4096
LOCK_DIR = ".locks"
DEFAULT_LOCK_TIMEOUT_S = 30.0
DEFAULT_LEASE_S = 900.0


def session_id() -> str:
    """A stable-enough identifier for whoever is writing."""
    for var in ("CLAUDE_SESSION_ID", "GITHUB_RUN_ID"):
        value = os.environ.get(var)
        if value:
            return value[:32]
    return f"pid-{os.getpid()}"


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


def read_json(path: str | Path) -> object:
    """Parse a JSON file, or return None if it is absent or unreadable."""
    import json

    p = Path(path)
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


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


def read_jsonl(path: str | Path) -> tuple[list[Any], list[str]]:
    """(events, problems) from a JSONL file. A bad line is REPORTED, never skipped."""
    import json

    p = Path(path)
    if not p.exists():
        return ([], [])
    events: list[Any] = []
    problems: list[str] = []
    try:
        raw = p.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return ([], [f"{p}: cannot read ({exc})"])
    for n, line in enumerate(raw.splitlines(), 1):
        if not line.strip():
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError as exc:
            problems.append(f"{p}:{n}: not valid JSON ({exc.msg}), one event lost")
    return (events, problems)


class LockTimeout(Exception):
    """Could not acquire a lock within the timeout. Carries the holder for the diagnostic."""

    def __init__(self, name: str, holder: dict[str, Any] | None, waited_s: float) -> None:
        self.name, self.holder, self.waited_s = (name, holder, waited_s)
        who = "an unreadable lock file"
        if holder:
            who = f"pid {holder.get('pid')} on {holder.get('host')} (session {holder.get('session')}, purpose {holder.get('purpose')!r}, acquired {holder.get('acquired_at')})"
        super().__init__(f"lock {name!r} is held by {who}; waited {waited_s:.1f}s. Nothing was written.")


def _lock_holder_is_gone(holder: dict[str, Any], this_host: str) -> tuple[bool, str]:
    """(reclaimable, why) for an existing lock."""
    import time

    if holder.get("host") == this_host:
        pid = holder.get("pid")
        if not isinstance(pid, int):
            return (True, "lock file records no usable pid")
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return (True, f"holder pid {pid} on this host is gone")
        except PermissionError:
            return (False, f"holder pid {pid} exists (owned by another user)")
        return (False, f"holder pid {pid} is alive")
    expires = holder.get("lease_expires_at")
    if not isinstance(expires, (int, float)):
        return (False, "holder is on another host and records no lease")
    if time.time() > expires:
        return (
            True,
            f"holder is on another host ({holder.get('host')}) and its lease expired {time.time() - expires:.0f}s ago. Reclaiming, though it may still be running",
        )
    return (False, f"holder is on another host, lease valid for {expires - time.time():.0f}s")


class kb_lock:
    """Exclusive advisory lock over one shared name under `<kb_root>/.locks/`."""

    def __init__(
        self,
        kb_root: str | Path,
        name: str,
        *,
        purpose: str,
        timeout_s: float = DEFAULT_LOCK_TIMEOUT_S,
        lease_s: float = DEFAULT_LEASE_S,
    ) -> None:
        self.name = name
        self.path = Path(kb_root) / LOCK_DIR / f"{name}.lock"
        self.purpose, self.timeout_s, self.lease_s = (purpose, timeout_s, lease_s)
        self._token: str | None = None

    def __enter__(self) -> kb_lock:
        import json
        import socket
        import time
        import uuid

        host = socket.gethostname()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        token = uuid.uuid4().hex
        deadline = time.time() + self.timeout_s
        delay, holder = (0.05, None)
        while True:
            payload = {
                "token": token,
                "pid": os.getpid(),
                "host": host,
                "session": session_id(),
                "purpose": self.purpose,
                "acquired_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "lease_expires_at": time.time() + self.lease_s,
            }
            try:
                fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 420)
            except FileExistsError:
                holder = read_json(self.path)
                if isinstance(holder, dict):
                    gone, why = _lock_holder_is_gone(holder, host)
                    if gone:
                        import sys

                        print(f"note: reclaiming stale lock {self.name!r}: {why}", file=sys.stderr)
                        try:
                            os.unlink(str(self.path))
                        except FileNotFoundError:
                            pass
                        continue
                if time.time() >= deadline:
                    raise LockTimeout(self.name, holder if isinstance(holder, dict) else None, self.timeout_s) from None
                time.sleep(delay)
                delay = min(delay * 2, 1.0)
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
            self._token = token
            return self

    def __exit__(self, *exc: object) -> None:
        if self._token is None:
            return
        current = read_json(self.path)
        if isinstance(current, dict) and current.get("token") == self._token:
            try:
                os.unlink(str(self.path))
            except FileNotFoundError:
                pass
        self._token = None
