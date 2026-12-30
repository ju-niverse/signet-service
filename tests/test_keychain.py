from __future__ import annotations

import os
import subprocess
import sys
import unittest
import uuid
from unittest import mock

from qah import keychain
from qah.errors import QahError


class KeychainCommandTests(unittest.TestCase):
    def test_secret_goes_through_stdin_and_never_the_command_line(self) -> None:
        for platform in ("darwin", "linux"):
            calls: list[tuple[list[str], str]] = []

            def record(command, *, input="", **_):
                calls.append((command, input))
                return subprocess.CompletedProcess(command, 0, stdout="top-secret", stderr="")

            with (
                self.subTest(platform),
                mock.patch.object(sys, "platform", platform),
                mock.patch("shutil.which", return_value="/usr/bin/tool"),
                mock.patch("subprocess.run", record),
            ):
                keychain.save("https://s.example", "top-secret")
                self.assertNotIn("top-secret", str([command for command, _ in calls]))
                self.assertNotIn(b"top-secret".hex(), str([command for command, _ in calls]))

    def test_missing_linux_tool_is_named(self) -> None:
        with (
            mock.patch.object(sys, "platform", "linux"),
            mock.patch("shutil.which", return_value=None),
            self.assertRaisesRegex(QahError, "libsecret"),
        ):
            keychain.load("https://s.example")

    def test_locked_linux_keyring_is_not_reported_as_signed_out(self) -> None:
        failed = subprocess.CompletedProcess([], 1, stdout="", stderr="Cannot autolaunch D-Bus")
        with (
            mock.patch.object(sys, "platform", "linux"),
            mock.patch("shutil.which", return_value="/usr/bin/secret-tool"),
            mock.patch("subprocess.run", return_value=failed),
            self.assertRaises(QahError),
        ):
            keychain.load("https://s.example")


@unittest.skipUnless(os.environ.get("QAH_REAL_KEYCHAIN"), "set QAH_REAL_KEYCHAIN=1 to use this computer's keychain")
class RealKeychainTests(unittest.TestCase):
    def test_round_trip(self) -> None:
        account = f"https://test-{uuid.uuid4().hex}.example"
        self.addCleanup(keychain.delete, account)
        self.assertIsNone(keychain.load(account))
        for value in ('{"a": "quote \\" and space"}', "x" * 1500):
            keychain.save(account, value)
            self.assertEqual(keychain.load(account), value)
        keychain.delete(account)
        self.assertIsNone(keychain.load(account))


if __name__ == "__main__":
    unittest.main()
