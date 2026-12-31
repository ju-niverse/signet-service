from __future__ import annotations

import os
import shutil
from unittest import mock

from test_check import CheckCase

SCOPE = """kind: platform
project:
  key: REPLACE_ME_PROJECT_KEY # yours
  name: REPLACE_ME_PROJECT_NAME # its name
atlassian:
  host: REPLACE_ME_SITE.atlassian.net # your site
jira:
  bug_project: REPLACE_ME_PROJECT_KEY
"""
ANSWERS = ("--product", "portal", "--key", "PROJ", "--name", "Acme: Health #1", "--jira", "acme.atlassian.net")


class InitTests(CheckCase):
    def setUp(self) -> None:
        super().setUp()
        self.fresh = self.root / "fresh"
        self.fresh.mkdir()
        os.chdir(self.fresh)
        self.offer("scope", SCOPE)
        self.offer("repo", "shape: platform\n")
        self.offer("gate", "version: 1\n")

    def offer(self, name: str, text: str) -> None:
        self.fake.replies[f"/v1/template/project/{name}.yaml"] = (200, {"name": name, "text": text})

    def test_writes_the_settings_and_sends_no_answer(self) -> None:
        status, out = self.run_qah("init", *ANSWERS)
        self.assertEqual(status, 0, out)
        kb = self.fresh / ".qa-kb"
        self.assertEqual(
            sorted(p.relative_to(kb).as_posix() for p in kb.rglob("*") if p.is_file()),
            [".gitignore", "gate.yaml", "portal/config.yaml", "repo.yaml"],
        )
        settings = (kb / "portal/config.yaml").read_text(encoding="utf-8")
        for line in ('key: "PROJ"', 'name: "Acme: Health #1"', 'host: "acme.atlassian.net"', 'bug_project: "PROJ"'):
            self.assertIn(line, settings)
        self.assertNotIn("REPLACE_ME", settings)
        self.assertIn("evidence/", (kb / ".gitignore").read_text(encoding="utf-8"))
        self.assertIn("qah start PROJ-", out)
        self.assertNotRegex(str([(path, body) for _, path, _, body in self.fake.requests]), r"(?i)acme|proj-|portal")

    def test_a_project_without_jira_is_set_up_and_told_what_to_do(self) -> None:
        for word in ("none", "None"):
            status, out = self.run_qah("init", *ANSWERS[:-1], word)
            self.assertEqual(status, 0, out)
            settings = (self.fresh / ".qa-kb/portal/config.yaml").read_text(encoding="utf-8")
            self.assertIn("host: null #", settings)
            self.assertIn('key: "PROJ"', settings)
            self.assertNotIn("REPLACE_ME", settings)
            self.assertIn("no Jira connection", out)
            self.assertIn("export", out)
            shutil.rmtree(self.fresh / ".qa-kb")

    def test_a_project_that_is_set_up_is_left_alone(self) -> None:
        os.chdir(self.root)
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        status, out = self.run_qah("init", *ANSWERS)
        self.assertEqual(status, 2)
        self.assertIn("already has a .qa-kb", out)
        self.assertEqual({p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}, before)

    def test_a_failure_leaves_nothing_behind(self) -> None:
        self.fake.replies["/v1/template/project/gate.yaml"] = (404, {"code": "no", "message": "No such template."})
        self.assertEqual(self.run_qah("init", *ANSWERS)[0], 2)
        self.offer("gate", "key: REPLACE_ME_NEW\n")  # a newer service asks for more than this version can answer
        self.assertIn("pipx upgrade siignet", self.run_qah("init", *ANSWERS)[1])
        with mock.patch("pathlib.Path.rename", side_effect=PermissionError(13, "Permission denied")):
            self.offer("gate", "version: 1\n")
            self.assertIn("could not be written", self.run_qah("init", *ANSWERS)[1])
        self.assertEqual(list(self.fresh.iterdir()), [])

    def test_answers_that_cannot_be_used_are_refused(self) -> None:
        for option, wrong in (
            ("--product", "../x"),
            ("--product", "tickets"),
            ("--product", "_shared"),
            ("--key", "PROJ-1"),
            ("--name", 'a" b'),
            ("--name", "a\nb: c"),
            ("--jira", "https://user@acme.example/x y"),
        ):
            at = ANSWERS.index(option) + 1
            status, out = self.run_qah("init", *ANSWERS[:at], wrong, *ANSWERS[at + 1 :])
            self.assertEqual((status, option in out), (2, True), (wrong, out))
        self.assertEqual(list(self.fresh.iterdir()), [])

    def test_a_link_and_a_lowercase_key_are_understood(self) -> None:
        self.run_qah(
            "init", *ANSWERS[:2], "--key", "proj", *ANSWERS[4:6], "--jira", "https://Acme.atlassian.net/browse/X-1"
        )
        settings = (self.fresh / ".qa-kb/portal/config.yaml").read_text(encoding="utf-8")
        self.assertIn('key: "PROJ"', settings)
        self.assertIn('host: "acme.atlassian.net"', settings)

    def test_a_terminal_is_asked_for_what_is_missing(self) -> None:
        with mock.patch("sys.stdin.isatty", return_value=True), mock.patch("builtins.input", side_effect=["", "PROJ"]):
            status, out = self.run_qah("init", *ANSWERS[:2], *ANSWERS[4:])
        self.assertEqual(status, 0, out)

    def test_without_a_terminal_every_missing_answer_is_named(self) -> None:
        with mock.patch("sys.stdin.isatty", return_value=False):
            status, out = self.run_qah("init", "--product", "portal")
        self.assertEqual(status, 2)
        for option in ("--key", "--name", "--jira"):
            self.assertIn(option, out)
        self.assertEqual(self.fake.requests, [])

    def test_start_points_to_init(self) -> None:
        self.assertIn("qah init", self.run_qah("start", "PROJ-1")[1])
