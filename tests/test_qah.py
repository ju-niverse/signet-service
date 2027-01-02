from __future__ import annotations

import contextlib
import io
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from fake_service import FakeService

from qah import cli, keychain, service, signin
from qah.errors import QahError

SECRETS = ("access-1", "refresh-1", "access-old")


class MemoryKeychain:
    def __init__(self) -> None:
        self.items: dict[str, str] = {}

    def install(self, case: unittest.TestCase) -> None:
        for name, replacement in {
            "load": self.items.get,
            "save": self.items.__setitem__,
            "delete": lambda account: self.items.pop(account, None),
        }.items():
            patcher = mock.patch.object(keychain, name, replacement)
            patcher.start()
            case.addCleanup(patcher.stop)


class ServiceCase(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeService()
        self.addCleanup(self.fake.close)
        self.keychain = MemoryKeychain()
        self.keychain.install(self)
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        env = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": home.name})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("QAH_SERVICE", None)

    def run_qah(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            status = cli.main(list(args))
        for secret in SECRETS:
            self.assertNotIn(secret, out.getvalue())
        return status, out.getvalue()

    def signed_in(self, access: str = "access-1", refresh: str = "refresh-1", expires_in: int = 900) -> None:
        service.remember(self.fake.url)
        service.Session(self.fake.url, "client-1", access, refresh, time.time() + expires_in).save()

    def browser(self, **answer: str):
        """Plays the user's browser: approves, or sends back whatever `answer` says."""

        def open_url(url: str) -> bool:
            query = {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}
            self.fake.challenge = query["code_challenge"]
            reply = {"code": "code-1", "state": query["state"], **answer}
            target = f"{query['redirect_uri']}?{'&'.join(f'{k}={v}' for k, v in reply.items() if v)}"

            def visit() -> None:
                with contextlib.suppress(urllib.error.HTTPError), urllib.request.urlopen(target) as page:
                    page.read()

            threading.Thread(target=visit, daemon=True).start()
            return True

        return mock.patch("webbrowser.open", open_url)


class LoginTests(ServiceCase):
    def test_login_saves_tokens_only_in_the_keychain(self) -> None:
        with self.browser():
            status, out = self.run_qah("login", "--service", self.fake.url)
        self.assertEqual(status, 0, out)
        self.assertIn("alice", out)
        self.assertIn("refresh-1", self.keychain.items[self.fake.url])
        written = "".join(p.read_text() for p in self.home.rglob("*") if p.is_file())
        self.assertIn(self.fake.url, written)
        for secret in SECRETS:
            self.assertNotIn(secret, written)

    def test_refused_account_is_told_why_and_nothing_is_saved(self) -> None:
        with self.browser(code="", error="access_denied", error_description="This+account+is+not+on+the+allowlist"):
            status, out = self.run_qah("login", "--service", self.fake.url)
        self.assertEqual(status, 2)
        self.assertIn("not on the allowlist", out)
        self.assertEqual(self.keychain.items, {})

    def test_callback_with_the_wrong_state_is_ignored(self) -> None:
        with self.browser(state="forged"), mock.patch.object(signin, "WAIT_SECONDS", 0.5):
            status, out = self.run_qah("login", "--service", self.fake.url)
        self.assertEqual(status, 2)
        self.assertIn("timed out", out)
        self.assertFalse([r for r in self.fake.requests if r[1] == "/oauth/token"])

    def test_login_without_an_address_says_what_to_run(self) -> None:
        status, out = self.run_qah("login")
        self.assertEqual(status, 2)
        self.assertIn("qah login --service", out)

    def test_logout_revokes_and_forgets(self) -> None:
        self.signed_in()
        status, _ = self.run_qah("logout")
        self.assertEqual(status, 0)
        self.assertEqual(self.keychain.items, {})
        self.assertIn("token=refresh-1", self.fake.requests[-1][3])

    def test_logout_offline_still_forgets_and_says_the_session_was_not_ended(self) -> None:
        self.signed_in()
        self.fake.close()
        self.fake.server = mock.Mock()
        status, out = self.run_qah("logout")
        self.assertEqual(status, 0)
        self.assertEqual(self.keychain.items, {})
        self.assertIn("could not", out)


class AddressTests(unittest.TestCase):
    def test_plain_http_is_refused_except_on_this_computer(self) -> None:
        self.assertEqual(service.clean_address("https://s.example/"), "https://s.example")
        self.assertEqual(service.clean_address("http://localhost:8787"), "http://localhost:8787")
        for bad in (
            "http://s.example",
            "http://localhost.evil.example",
            "ftp://s.example",
            "s.example",
            "https://user:pw@s.example",
            "https://s.example/path",
            "https://s.example?x=1",
            "https://s.example:port",
            'https://s.example"\n-w',
        ):
            with self.subTest(bad), self.assertRaises(QahError):
                service.clean_address(bad)


class SessionTests(ServiceCase):
    def test_expired_token_is_refreshed_and_saved(self) -> None:
        self.signed_in(access="access-old", expires_in=-1)
        status, out = self.run_qah("doctor")
        self.assertEqual(status, 0, out)
        self.assertIn("access-1", self.keychain.items[self.fake.url])
        self.assertNotIn("Bearer access-old", str(self.fake.requests))

    def test_token_the_service_rejects_is_refreshed_once(self) -> None:
        self.signed_in(access="access-old")
        self.assertEqual(self.run_qah("doctor")[0], 0)

    def test_two_commands_at_once_renew_the_session_once(self) -> None:
        """A renewal replaces the saved token, so a second one started with the old token loses the session."""
        self.signed_in(access="access-old", expires_in=-1)
        real = self.fake.token

        def slow(form: dict[str, str]) -> tuple[int, dict[str, object]]:
            time.sleep(0.2)
            return real(form)

        answers: list[object] = []

        def ask() -> None:
            answers.append(service.call("/v1/version").get("user"))

        with mock.patch.object(self.fake, "token", slow):
            threads = [threading.Thread(target=ask) for _ in range(3)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(answers, ["alice"] * 3)
        self.assertEqual([r[1] for r in self.fake.requests].count("/oauth/token"), 1)

    def test_a_revoked_token_is_renewed_even_if_it_has_not_expired(self) -> None:
        self.signed_in(access="access-old")
        self.assertEqual(service.call("/v1/version")["user"], "alice")
        self.assertEqual([r[1] for r in self.fake.requests].count("/oauth/token"), 1)

    def test_revoked_user_is_told_to_sign_in_again(self) -> None:
        self.signed_in(access="access-old", refresh="access-old")
        status, out = self.run_qah("admin", "users")
        self.assertEqual(status, 2)
        self.assertIn("qah login", out)

    def test_a_redirect_never_carries_the_token_elsewhere(self) -> None:
        self.signed_in()
        other = FakeService()
        self.addCleanup(other.close)
        self.fake.redirect_to = f"{other.url}/v1/version"
        self.assertNotEqual(self.run_qah("doctor")[0], 0)
        self.assertEqual(other.requests, [])


class DoctorTests(ServiceCase):
    def test_healthy(self) -> None:
        self.signed_in()
        status, out = self.run_qah("doctor")
        self.assertEqual(status, 0, out)
        self.assertIn("alice", out)

    def test_each_failure_names_a_fix(self) -> None:
        status, out = self.run_qah("doctor")
        self.assertEqual(status, 1)
        self.assertIn("qah login --service", out)

        service.remember(self.fake.url)
        status, out = self.run_qah("doctor")
        self.assertEqual(status, 1)
        self.assertIn("run: qah login", out)

    def test_old_client_is_told_to_upgrade(self) -> None:
        self.signed_in()
        self.fake.minimum = "999.0.0"
        status, out = self.run_qah("doctor")
        self.assertEqual(status, 1)
        self.assertIn("pipx upgrade", out)

    def test_unreachable_service_is_a_failure(self) -> None:
        self.signed_in()
        with mock.patch.object(service, "TIMEOUT_SECONDS", 0.5):
            self.fake.close()
            self.fake.server = mock.Mock()
            status, out = self.run_qah("doctor")
        self.assertEqual(status, 1)
        self.assertIn("reach", out)


class AdminTests(ServiceCase):
    def test_list_and_allow(self) -> None:
        self.signed_in()
        self.assertIn("alice", self.run_qah("admin", "users")[1])
        status, out = self.run_qah("admin", "allow", "bob")
        self.assertEqual(status, 0)
        self.assertIn("bob", out)

    def test_service_message_reaches_the_user(self) -> None:
        self.signed_in()
        status, out = self.run_qah("admin", "revoke", "nobody")
        self.assertEqual(status, 2)
        self.assertIn("not on the allowlist", out)

    def test_control_characters_in_a_reply_are_not_printed(self) -> None:
        self.signed_in()
        self.fake.replies["/v1/admin/users"] = (403, {"code": "x", "message": "bad\x1b[2Jtext"})
        self.assertNotIn("\x1b", self.run_qah("admin", "users")[1])


if __name__ == "__main__":
    unittest.main()
