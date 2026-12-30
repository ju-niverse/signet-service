from __future__ import annotations

import contextlib
import json
import tempfile
from pathlib import Path, PurePosixPath

from test_qah import ServiceCase

from qah import project
from qah.errors import QahError

STORY = ".qa-kb/acme/portal/quotes/save"


class CheckCase(ServiceCase):
    def setUp(self) -> None:
        super().setUp()
        self.signed_in()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        for name in (
            f"{STORY}/testcases.md",
            f"{STORY}/runs/1/log.md",
            f"{STORY}/runs/1/evidence/response.json",
            f"{STORY}/runs/1/shot.png",
            ".qa-kb/acme/portal/config.yaml",
            ".qa-kb/acme/portal/change-requests/CR-1.md",
            ".qa-kb/acme/portal/quotes/other/testcases.md",
            "tests/a.spec.ts",
            "tests/.auth/user.json",
            "tests/storageState.json",
            "tests/node_modules/x/index.js",
            ".gitignore",
            ".github/workflows/ci.yml",
            ".github/CODEOWNERS",
            ".env",
            "api-token.txt",
        ):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"text of {name}\n", encoding="utf-8")
        cwd = contextlib.chdir(self.root) if hasattr(contextlib, "chdir") else _chdir(self.root)
        cwd.__enter__()
        self.addCleanup(cwd.__exit__, None, None, None)

    def sent(self) -> dict:
        return json.loads(self.fake.requests[-1][3])


@contextlib.contextmanager
def _chdir(path: Path):  # contextlib.chdir arrived in Python 3.11
    import os

    before = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(before)


class SendingTests(CheckCase):
    def test_sends_the_story_and_its_settings_and_nothing_private(self) -> None:
        status, out = self.run_qah("check", "lint", STORY, "--json")
        self.assertEqual((status, out), (0, "ok\n"))
        self.assertEqual(self.sent()["args"], [STORY, "--json"])
        self.assertEqual(
            set(self.sent()["files"]),
            {
                f"{STORY}/testcases.md",
                f"{STORY}/runs/1/log.md",
                ".qa-kb/acme/portal/config.yaml",
                ".qa-kb/acme/portal/change-requests/CR-1.md",
            },
        )

    def test_the_whole_project_still_leaves_private_files_behind(self) -> None:
        self.run_qah("check", "lint", ".")
        sent = " ".join(self.sent()["files"])
        for setting in ("tests/a.spec.ts", ".gitignore", ".github/workflows/ci.yml"):
            self.assertIn(setting, sent)
        for private in ("CODEOWNERS", "evidence", ".png", ".auth", "storageState", "node_modules", ".env", "token"):
            self.assertNotIn(private, sent)

    def test_naming_a_private_file_is_refused_and_nothing_is_sent(self) -> None:
        for name in (".env", "api-token.txt", f"--input={STORY}/runs/1/evidence/response.json"):
            before = len(self.fake.requests)
            status, out = self.run_qah("check", "lint", name)
            self.assertEqual(status, 2, name)
            self.assertIn("not a kind of file", out)
            self.assertEqual(len(self.fake.requests), before)

    def test_links_do_not_carry_other_files_along(self) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".md") as outside:
            (self.root / STORY / "outside.md").symlink_to(outside.name)
            (self.root / STORY / "renamed.md").symlink_to(self.root / ".env")
            self.run_qah("check", "lint", STORY)
        self.assertNotIn("outside", str(self.sent()))
        self.assertNotIn("renamed", str(self.sent()))

    def test_an_absolute_path_is_sent_as_relative_and_one_outside_is_refused(self) -> None:
        self.run_qah("check", "lint", str(self.root / STORY))
        self.assertEqual(self.sent()["args"], [STORY])
        self.assertEqual(self.run_qah("check", "lint", "/")[0], 2)

    def test_list_sends_nothing(self) -> None:
        before = len(self.fake.requests)
        status, out = self.run_qah("check", "--list", "lint", STORY)
        self.assertEqual(status, 0)
        self.assertIn("testcases.md", out)
        self.assertEqual(len(self.fake.requests), before)

    def test_too_much_is_refused_with_advice(self) -> None:
        (self.root / STORY / "big.md").write_text("x" * (project.MAX_BYTES + 1), encoding="utf-8")
        status, out = self.run_qah("check", "lint", STORY)
        self.assertEqual(status, 2)
        self.assertIn("smaller folder", out)


class ResultTests(CheckCase):
    def test_exit_status_is_passed_on_and_an_odd_one_never_reads_as_clean(self) -> None:
        for sent, expected in ((0, 0), (1, 1), (2, 2), (256, 2), (-1, 2)):
            self.fake.check = {"exit": sent}
            self.assertEqual(self.run_qah("check", "lint", STORY)[0], expected)

    def test_a_reply_without_a_status_is_an_error(self) -> None:
        self.fake.check = {"exit": None}
        self.assertEqual(self.run_qah("check", "lint", STORY)[0], 2)

    def test_changed_files_are_written(self) -> None:
        self.fake.check = {"files": {f"{STORY}/test-coverage-matrix.md": "matrix\r\n"}}
        _, out = self.run_qah("check", "lint", STORY, "--write")
        self.assertIn("wrote", out)
        self.assertEqual((self.root / STORY / "test-coverage-matrix.md").read_bytes(), b"matrix\r\n")

    def test_the_service_cannot_write_elsewhere(self) -> None:
        (self.root / "link").symlink_to(tempfile.gettempdir())
        good = f"{STORY}/fine.md"
        for bad in (
            "../x.md",
            "/tmp/x.md",
            ".git/config",
            ".gitignore",
            ".github/workflows/x.yml",
            ".claude/x.json",
            "link/x.md",
            "a.sh",
        ):
            self.fake.check = {"files": {good: "x", bad: "x"}}
            self.assertEqual(self.run_qah("check", "lint", STORY)[0], 2, bad)
            self.assertFalse((self.root / good).exists(), bad)

    def test_control_characters_are_dropped_and_lines_kept(self) -> None:
        self.fake.check = {"stdout": "one\n\x1b[2Jtwo\n"}
        self.assertEqual(self.run_qah("check", "lint", STORY)[1], "one\n[2Jtwo\n")


class RuleTests(ServiceCase):
    def test_ordinary_names_are_not_caught(self) -> None:
        for name in ("authors.md", "tests/author.spec.ts", ".qa-kb/x/risk-register.md"):
            self.assertTrue(project.may_travel(PurePosixPath(name)), name)

    def test_collect_reports_a_missing_absolute_path(self) -> None:
        with self.assertRaises(QahError):
            project.collect(Path("."), ["/no/such/path"])
