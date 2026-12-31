"""Command line for the signet service.

Examples:
  qah login --service https://<address>
  qah doctor
  qah init                                    # set up the project in this folder
  qah start PROJ-123                          # the first card of the pipeline
  qah next --done 1.rules                     # the card after it
  qah epic start PROJ-10 --stories PROJ-1 PROJ-2   # several stories together
  qah report PROJ-10                          # where they stand, as a table and a page
  qah check <name> <story-folder>
  qah check --list <name> <story-folder>      # show what would be sent, send nothing
  qah render workbook sprint.xlsx --sprint "Sprint 1" --story <story-folder> --write
  qah admin allow <github-username>

Exit codes:
  0  done, or healthy
  1  doctor or a check found a problem
  2  the command could not be carried out
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from qah import __version__, doctor, epic, epic_file, guard, project, report, run, service, setup, signin
from qah.errors import QahError, printable, printable_lines

INTERRUPTED = 130
TOOLS = Path(__file__).parent / "tools"
RENDERED_BY = {"workbook": "workbook-build", "signoff-rtm": "signoff-rtm", "velocity": "velocity"}
CHECK_NAME_RE = re.compile(r"[a-z][a-z0-9_-]{0,63}")


def _login(args: argparse.Namespace) -> int:
    address = service.clean_address(args.service) if args.service else service.current_address()
    user = signin.login(address, open_browser=not args.no_browser)
    print(f"Signed in to {address} as {user}.")
    return 0


def _logout(_: argparse.Namespace) -> int:
    if signin.logout(service.current_address()):
        print("Signed out.")
    else:
        print("Signed out on this computer. The service could not be told, so the session there was not ended.")
    return 0


def _doctor(_: argparse.Namespace) -> int:
    checks = doctor.run()
    for check in checks:
        print(f"{'ok  ' if check.ok else 'FAIL'}  {check.name}: {check.detail}")
    return 0 if all(check.ok for check in checks) else 1


def _send(helper: str, args: argparse.Namespace, *, rendering: bool) -> int:
    root = Path.cwd()
    chosen = project.collect(root, args.arguments, rendering=rendering, extra=tuple(args.also))
    if args.list:
        named = [f"{name}  (name only)" for name in chosen.present]
        print("\n".join([*chosen.files, *named]) or "No files would be sent.")
        return 0
    body = {"args": chosen.arguments, "files": chosen.files, "present": chosen.present}
    reply = service.call(f"/v1/check/{helper}", body)
    status, produced = int(reply["exit"]), dict(reply["files"])
    written = project.write_back(root, produced, chosen.workbooks)
    sys.stdout.write(printable_lines(reply["stdout"]))
    sys.stderr.write(printable_lines(reply["stderr"]))
    for name in written:
        print(f"wrote {name}", file=sys.stderr)
    # Anything outside the contract must not read as a pass: a shell keeps only the low byte.
    return status if status in {0, 1, 2} else 2


def _check(args: argparse.Namespace) -> int:
    if not CHECK_NAME_RE.fullmatch(args.name):
        raise QahError("a check name has only lowercase letters, digits and dashes")
    return _send(args.name.replace("_", "-"), args, rendering=False)


def _render(args: argparse.Namespace) -> int:
    return _send(RENDERED_BY[args.kind], args, rendering=True)


def _init(args: argparse.Namespace) -> int:
    print(setup.init(Path.cwd(), {q.option: getattr(args, q.option) for q in setup.QUESTIONS}))
    return 0


def _start(args: argparse.Namespace) -> int:
    print(run.start(Path.cwd(), args.ticket, args.story))
    return 0


def _next(args: argparse.Namespace) -> int:
    root = Path.cwd()
    current = run.find(root, args.run_name)
    print(run.proceed(root, current, done=args.done, story=args.story, advance=args.advance, step=args.step))
    return 0


def _epic(args: argparse.Namespace) -> int:
    root = Path.cwd()
    if args.action == "start":
        print(epic.start(root, args.epic, args.stories, args.scope))
        return 0
    current = epic_file.load(root, args.epic)
    if args.action == "next":
        print(epic.proceed(root, current, done=args.done, advance=args.advance))
    elif args.action == "hold":
        print(epic.hold(root, current, args.story, args.why))
    elif args.action == "resume":
        print(epic.resume(root, current, args.story))
    elif args.action == "note":
        print(epic.note(root, current, args.story, args.text))
    else:
        lines, complete = epic.sign_off(root, current, args.leave_out, args.source)
        print(lines)
        return 0 if complete else 1
    return 0


def _report(args: argparse.Namespace) -> int:
    print(report.make(Path.cwd(), args.name))
    return 0


def _gate(args: argparse.Namespace) -> int:
    root = Path.cwd()
    if args.hook:
        verdicts = [guard.from_hook(sys.stdin.read())]
    elif args.reingest:
        target = run.allow_reingest(root, run.find(root, args.run_name), args.reingest)
        verdicts = [guard.judge(root, Path(target), args.reingest)]
    elif args.paths:
        verdicts = [guard.judge(root, Path(path)) for path in args.paths]
    else:
        raise QahError("name the files to be written")
    refused = [verdict.reason for verdict in verdicts if not verdict.allowed]
    for reason in refused:
        print(reason, file=sys.stderr)
    return 1 if refused else 0


def _template(args: argparse.Namespace) -> int:
    """From the run's own playbook, so an artifact keeps one shape for the whole run."""
    try:
        version = run.find(Path.cwd(), args.run_name).playbook
    except QahError:
        if args.run_name:
            raise
        version = None
    query = f"?{urlencode({'playbook': version})}" if version else ""
    sys.stdout.write(printable_lines(service.call(f"/v1/template/{quote(args.name)}{query}")["text"]))
    return 0


def _tool_names() -> list[str]:
    return sorted(p.stem.replace("_", "-") for p in TOOLS.glob("*.py") if not p.stem.startswith("_"))


def _tool(args: argparse.Namespace) -> int:
    script = TOOLS / f"{args.name.replace('-', '_')}.py"
    return subprocess.run([sys.executable, str(script), *args.arguments], check=False).returncode


def _users(_: argparse.Namespace) -> int:
    users = service.call("/v1/admin/users").get("users", [])
    for user in users:
        print(f"{printable(user['login'])}  id {printable(user['id'])}  added {printable(user['added'])[:10]}")
    if not users:
        print("Nobody is on the allowlist. The operator always has access.")
    return 0


def _allow(args: argparse.Namespace) -> int:
    user = service.call("/v1/admin/allow", {"login": args.username})["allowed"]
    print(f"Allowed {printable(user['login'])} (GitHub id {printable(user['id'])}).")
    return 0


def _revoke(args: argparse.Namespace) -> int:
    user = service.call("/v1/admin/revoke", {"login": args.username})["revoked"]
    print(f"Revoked {printable(user['login'])}. It can take about a minute to apply everywhere.")
    return 0


def _epic_parser(commands: Any) -> None:
    group = commands.add_parser("epic", help="work through several stories of one epic together")
    actions = group.add_subparsers(required=True, metavar="action", dest="action")
    texts = {
        "start": "start stages 1 to 3 for the stories of an epic",
        "next": "the current card for every story, or the one after it",
        "hold": "leave a story behind that cannot go on",
        "resume": "take a held story along again",
        "note": "keep a remark about a story for the report",
        "sign-off": "record the user's sign-off in each story",
    }
    made = {name: actions.add_parser(name, help=text) for name, text in texts.items()}
    for action in made.values():
        action.add_argument("epic", help="the epic's key, such as PROJ-10")
        action.set_defaults(run=_epic)
    made["start"].add_argument("--stories", nargs="+", required=True, metavar="TICKET")
    made["start"].add_argument("--scope", metavar="FOLDER", help="the folder in .qa-kb/ that holds the config.yaml")
    made["next"].add_argument("--done", metavar="STEP", help="the step just finished for every story not on hold")
    made["next"].add_argument("--advance", action="store_true", help="the user said to go on to the next stage")
    for name in ("hold", "resume", "note"):
        made[name].add_argument("story", help="the story's key")
    made["hold"].add_argument("--why", required=True, metavar="REASON")
    made["note"].add_argument("text")
    made["sign-off"].add_argument("--except", dest="leave_out", nargs="+", default=[], metavar="TICKET")
    made["sign-off"].add_argument("--source", required=True, help="where the user said so: in-chat:YYYY-MM-DD")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="qah", description="Client for the signet service.")
    parser.add_argument("--version", action="version", version=f"qah {__version__}")
    commands = parser.add_subparsers(required=True, metavar="command")

    login = commands.add_parser("login", help="sign in with GitHub through the browser")
    login.add_argument("--service", metavar="URL", help="the service address; remembered after the first sign-in")
    login.add_argument("--no-browser", action="store_true", help="only print the address to visit")
    login.set_defaults(run=_login)
    commands.add_parser("logout", help="end the session").set_defaults(run=_logout)
    commands.add_parser("doctor", help="check the setup and say how to fix it").set_defaults(run=_doctor)

    fresh = commands.add_parser("init", help="set up the project in this folder")
    for question in setup.QUESTIONS:
        fresh.add_argument(f"--{question.option}", metavar="TEXT", help=f"{question.ask}, such as {question.example}")
    fresh.set_defaults(run=_init)
    begin = commands.add_parser("start", help="start the pipeline on a ticket")
    begin.add_argument("ticket", help="a key such as PROJ-123, or its link")
    begin.add_argument("--story", metavar="FOLDER", help="pick up a story folder that already exists")
    begin.set_defaults(run=_start)
    proceed = commands.add_parser("next", help="the current card, or the one after it")
    proceed.add_argument("--run", dest="run_name", metavar="NAME", help="which run, when there is more than one")
    proceed.add_argument("--done", metavar="STEP", help="the step that was just finished")
    proceed.add_argument("--story", metavar="FOLDER", help="the story folder, once it is settled")
    proceed.add_argument("--advance", action="store_true", help="the user said to go on to the next stage")
    proceed.add_argument("--step", metavar="STEP", help="show one card of this stage without moving on")
    proceed.set_defaults(run=_next)
    _epic_parser(commands)
    shown = commands.add_parser("report", help="a short table and a page of where the work stands; nothing is sent")
    shown.add_argument("name", help="an epic or a story that was started")
    shown.set_defaults(run=_report)
    gate = commands.add_parser("gate", help="may these files be written, by the project's policy")
    gate.add_argument("paths", nargs="*", metavar="FILE")
    gate.add_argument("--hook", action="store_true", help="read one tool call from Claude Code on standard input")
    gate.add_argument("--reingest", metavar="ESCALATION", help="the answered escalation for replacing spec.md")
    gate.add_argument("--run", dest="run_name", metavar="NAME", help="which run, when there is more than one")
    gate.set_defaults(run=_gate)
    template = commands.add_parser("template", help="print the layout of an artifact")
    template.add_argument("name")
    template.add_argument("--run", dest="run_name", metavar="NAME", help="which run, when there is more than one")
    template.set_defaults(run=_template)
    tool = commands.add_parser("tool", help="run a tool on this computer; nothing is sent")
    tool.add_argument("name", choices=_tool_names())
    tool.add_argument("arguments", nargs=argparse.REMAINDER)
    tool.set_defaults(run=_tool)

    check = commands.add_parser("check", help="send files to a check and print its result")
    check.add_argument("--list", action="store_true", help="show which files would be sent, and send nothing")
    check.add_argument("--with", dest="also", action="append", default=[], metavar="PATH", help="also send this file")
    check.add_argument("name", help="the check to run")
    check.add_argument("arguments", nargs=argparse.REMAINDER, help="paths and options for the check")
    check.set_defaults(run=_check)

    render = commands.add_parser("render", help="fill or check a sprint workbook on this computer")
    render.add_argument("--list", action="store_true", help="show what would be sent, and send nothing")
    render.add_argument("--with", dest="also", action="append", default=[], metavar="PATH", help="also send this file")
    render.add_argument("kind", choices=sorted(RENDERED_BY), help="what to fill")
    render.add_argument("arguments", nargs=argparse.REMAINDER, help="the workbook, then paths and options")
    render.set_defaults(run=_render)

    admin = commands.add_parser("admin", help="manage access (operator only)")
    actions = admin.add_subparsers(required=True, metavar="action")
    actions.add_parser("users", help="list who has access").set_defaults(run=_users)
    for name, text, handler in (("allow", "give access", _allow), ("revoke", "remove access", _revoke)):
        action = actions.add_parser(name, help=text)
        action.add_argument("username", help="GitHub username")
        action.set_defaults(run=handler)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return int(args.run(args))
    except QahError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except (KeyError, TypeError):
        print("error: the service sent a reply this version does not understand; run: qah doctor", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return INTERRUPTED
