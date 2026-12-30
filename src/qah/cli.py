"""Command line for the signet service.

Examples:
  qah login --service https://<address>
  qah doctor
  qah admin allow <github-username>

Exit codes:
  0  done, or healthy
  1  doctor found a problem
  2  the command could not be carried out
"""

from __future__ import annotations

import argparse
import sys

from qah import __version__, doctor, service, signin
from qah.errors import QahError, printable

INTERRUPTED = 130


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

    admin = commands.add_parser("admin", help="manage access (operator only)")
    actions = admin.add_subparsers(required=True, metavar="action")
    actions.add_parser("users", help="list who has access").set_defaults(run=_users)
    for name, text, run in (("allow", "give access", _allow), ("revoke", "remove access", _revoke)):
        action = actions.add_parser(name, help=text)
        action.add_argument("username", help="GitHub username")
        action.set_defaults(run=run)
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
