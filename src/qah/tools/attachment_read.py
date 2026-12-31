# Written by signet's export_tools.py. Do not edit here.
"""Read a spec attachment into Markdown, whatever format it arrived in."""

from __future__ import annotations
import argparse
import importlib.util
import re
import subprocess
import sys
from pathlib import Path
from _common import write_text_atomic

SPREADSHEET = {".xlsx", ".xlsm", ".xls"}
MARKITDOWN = {".docx", ".pdf", ".pptx", ".html", ".htm", ".epub"}
PLAIN = {".csv", ".md", ".txt", ".json", ".xml"}
MARKITDOWN_DEPS = {
    ".docx": "mammoth",
    ".pdf": "pdfminer",
    ".pptx": "pptx",
    ".xlsx": "openpyxl",
    ".epub": "bs4",
    ".html": "bs4",
    ".htm": "bs4",
}
INSTALL = "pipx inject siignet 'markitdown[docx,pdf,pptx]==0.1.7'"
OLD_OFFICE = {".doc": ".docx", ".ppt": ".pptx"}
HTML_HEAD_RE = re.compile(b"\\s*(?:<\\?xml[^>]*>\\s*)?(?:<!--.*?-->\\s*)*<(?:!doctype html|html)\\b", re.I | re.S)
HEAD_BYTES = 4096
VENV_CANDIDATES = (".venv/bin/python", "venv/bin/python")
PROJECT_MARKERS = (".git", ".qa-kb", "pyproject.toml")


def project_root() -> Path:
    """The nearest ancestor holding a project marker, else the working directory."""
    here = Path.cwd().resolve()
    for base in (here, *here.parents):
        if any(((base / m).exists() for m in PROJECT_MARKERS)):
            return base
    return here


def _venv_pythons() -> list[str]:
    """Candidate interpreters between the working directory and the project root."""
    root = project_root()
    here = Path.cwd().resolve()
    out = []
    for base in (here, *here.parents):
        for cand in VENV_CANDIDATES:
            exe = base / cand
            if exe.is_file():
                out.append(str(exe))
        if base == root:
            break
    return out


def _importable_here(dep: str | None) -> bool:
    """Can THIS interpreter convert the format, without running anything?"""
    for mod in ("markitdown", *([dep] if dep else [])):
        try:
            if importlib.util.find_spec(mod) is None:
                return False
        except (ImportError, ValueError):
            return False
    return True


def find_python_for(ext: str) -> tuple[str | None, str | None]:
    """An interpreter that can actually convert `ext`, plus the dep it needed."""
    dep = MARKITDOWN_DEPS.get(ext.lower())
    imports = "import markitdown" + (f", {dep}" if dep else "")

    def can_convert(exe: str) -> bool:
        try:
            proc = subprocess.run([exe, "-c", imports], capture_output=True, text=True)
        except OSError:
            return False
        return proc.returncode == 0

    if _importable_here(dep):
        return (sys.executable, dep)
    for exe in _venv_pythons():
        if can_convert(exe):
            return (exe, dep)
    return (None, dep)


def read_spreadsheet(path: Path, extra: list[str]) -> tuple[int, str]:
    script = Path(__file__).resolve().parent / "xlsx_read.py"
    if not script.exists():
        return (1, "error: xlsx_read.py not alongside this script")
    proc = subprocess.run([sys.executable, str(script), str(path), *extra], capture_output=True, text=True)
    return (proc.returncode, proc.stdout or proc.stderr)


def format_of(path: Path) -> str:
    """The extension, except that Jira's "Export Word" writes HTML and names it `.doc`."""
    suffix = path.suffix.lower()
    if suffix != ".doc":
        return suffix
    with path.open("rb") as file:
        head = file.read(HEAD_BYTES).removeprefix(b"\xef\xbb\xbf")
    return ".html" if HTML_HEAD_RE.match(head) else suffix


def read_markitdown(path: Path) -> tuple[int, str]:
    kind = format_of(path)
    if kind in OLD_OFFICE:
        return (
            1,
            f"error: {path.name} is in the old {kind} format, which nothing here reads.\n       Ask for it saved as {OLD_OFFICE[kind]} or PDF.",
        )
    exe, dep = find_python_for(kind)
    if not exe:
        need = f"markitdown + {dep}" if dep else "markitdown"
        return (
            1,
            f"error: {kind} needs {need}, not importable from {sys.executable} or a local venv.\n       install:  {INSTALL}\n       or ask the QA running the pipeline to paste the content as Markdown. That is a normal request, not a failure.",
        )
    code = "import sys\nfrom markitdown import MarkItDown\nsys.stdout.reconfigure(encoding='utf-8')\nwith open(sys.argv[1], 'rb') as file:\n    print(MarkItDown().convert_stream(file, file_extension=sys.argv[2]).text_content)\n"
    proc = subprocess.run([exe, "-c", code, str(path), kind], capture_output=True, text=True, encoding="utf-8")
    if proc.returncode != 0:
        err = (proc.stderr or "").strip()
        detail = "\n".join((f"       {ln}" for ln in err.splitlines()[-12:])) or "       (no stderr)"
        return (1, f"error: markitdown could not read {path.name}:\n{detail}")
    return (0, proc.stdout)


def main() -> int:
    ap = argparse.ArgumentParser(description="Read a spec attachment into Markdown.")
    ap.add_argument("path", nargs="?", help="attachment to read")
    ap.add_argument("--out", help="write to this file instead of stdout")
    ap.add_argument("--probe", action="store_true", help="report which readers are available")
    args, passthrough = ap.parse_known_args()
    args.extra = passthrough
    if args.probe:
        xr = (Path(__file__).resolve().parent / "xlsx_read.py").exists()
        print(f"  spreadsheets (.xlsx/.xlsm/.xls) : {('xlsx_read.py' if xr else 'UNAVAILABLE')}")
        missing = False
        for label, ext in (
            ("documents (.docx)", ".docx"),
            ("PDF (.pdf)", ".pdf"),
            ("slides (.pptx)", ".pptx"),
            ("web (.html/.epub)", ".html"),
        ):
            exe, dep = find_python_for(ext)
            if exe:
                print(f"  {label:<31} : {exe}  [{dep} present]")
            else:
                missing = True
                print(f"  {label:<31} : UNAVAILABLE, run {INSTALL}")
        print("  plain (.csv/.md/.txt)           : always")
        if missing:
            print(
                "\n  note: an UNAVAILABLE format is a blocker for any spec that depends on\n  such an attachment. Ask the QA to supply the content, do not summarise\n  a file you could not read."
            )
        return 0
    if not args.path:
        print("error: give a path, or --probe", file=sys.stderr)
        return 2
    path = Path(args.path)
    if not path.exists():
        print(
            f"error: file not found: {path}\n       If the ticket references it but it is not downloadable, ask the QA running the pipeline to supply it. Do not summarise from the filename.",
            file=sys.stderr,
        )
        return 2
    suffix = path.suffix.lower()
    if suffix in SPREADSHEET:
        code, text = read_spreadsheet(path, args.extra)
    elif suffix in PLAIN:
        code, text = (0, path.read_text(encoding="utf-8", errors="replace"))
    else:
        if suffix not in MARKITDOWN | OLD_OFFICE.keys():
            print(f"note: {suffix or 'no extension'} is not a known type, trying markitdown", file=sys.stderr)
        code, text = read_markitdown(path)
    if code != 0:
        print(text, file=sys.stderr)
        return 1
    if args.out:
        write_text_atomic(Path(args.out), text)
        print(f"ok: wrote {args.out} ({len(text.splitlines())} lines from {path.name})")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
