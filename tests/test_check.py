from __future__ import annotations

import contextlib
import datetime as dt
import json
import tempfile
from pathlib import Path, PurePosixPath

import openpyxl
from test_qah import ServiceCase

from qah import project, workbook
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

    def test_a_test_report_stays_here_whatever_it_is_called(self) -> None:
        report = {"config": {}, "suites": [{"specs": [{"tests": [{"results": [{"stdout": ["Bearer abc"]}]}]}]}]}
        for name in ("tests/results.json", f"{STORY}/runs/1/output.json", "playwright-report/data/a.json"):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(json.dumps(report), encoding="utf-8")
        (self.root / "tests/data.json").write_text('{"suites": "a word"}', encoding="utf-8")
        self.assertEqual(self.run_qah("check", "lint", ".")[0], 0)
        self.assertNotIn("Bearer", json.dumps(self.sent()))
        self.assertIn("tests/data.json", self.sent()["files"])
        before = len(self.fake.requests)
        status, out = self.run_qah("check", "lint", "tests/results.json")
        self.assertEqual((status, len(self.fake.requests)), (2, before))
        self.assertIn("qah tool suite-health", out)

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


BOOK = {
    "format": 1,
    "recalculate": True,
    "styles": [
        {},
        {"font": {"bold": True}, "fill": {"fill_type": "solid", "fgColor": "171B22"}, "number_format": "0%"},
    ],
    "sheets": [
        {
            "title": "Cases",
            "cells": [[1, 1, "Item", 1], [2, 1, "giá trị", 0], [2, 2, {"date": "2026-01-12T00:00:00"}, 0]],
            "widths": {"A": 16},
            "heights": {"1": 30},
            "freeze": "A2",
            "filter": "A1:B2",
            "gridlines": False,
            "orientation": "landscape",
            "fit_to_page": True,
            "fit_width": 1,
            "fit_height": 0,
            "repeat_rows": "1:1",
            "rules": [],
            "lists": [{"ranges": ["A2:A9"], "type": "list", "formula": '"a,b"', "allow_blank": True}],
        }
    ],
}


class RenderTests(CheckCase):
    def render(self, *args: str) -> tuple[int, str]:
        return self.run_qah("render", "workbook", *args)

    def test_a_workbook_is_built_here_and_only_its_values_go_back(self) -> None:
        self.fake.check = {"files": {"sprint.xlsx": json.dumps(BOOK)}}
        status, out = self.render("sprint.xlsx", "--story", STORY, "--write")
        self.assertEqual(status, 0, out)
        self.assertNotIn("sprint.xlsx", self.sent()["files"])
        sheet = openpyxl.load_workbook(self.root / "sprint.xlsx")["Cases"]
        self.assertEqual((sheet["A2"].value, sheet["B2"].value.day, sheet["A1"].font.bold), ("giá trị", 12, True))
        self.assertEqual((sheet.freeze_panes, sheet.column_dimensions["A"].width), ("A2", 16))

        self.fake.check = {}
        self.render("sprint.xlsx", "--story", STORY)
        sent = json.loads(self.sent()["files"]["sprint.xlsx"])
        expected = [["Item", None], ["giá trị", {"date": "2026-01-12T00:00:00"}]]
        self.assertEqual(sent, {"format": 1, "sheets": [{"title": "Cases", "rows": expected}]})

    def test_evidence_is_named_and_never_sent(self) -> None:
        self.render("sprint.xlsx", "--story", STORY)
        evidence = [f"{STORY}/runs/1/evidence/response.json", f"{STORY}/runs/1/shot.png"]
        self.assertEqual(self.sent()["present"], evidence)
        self.assertNotIn("text of " + evidence[0], str(self.sent()))
        self.run_qah("check", "lint", STORY)
        self.assertEqual(self.sent()["present"], [])

    def test_list_marks_what_is_only_named(self) -> None:
        _, out = self.run_qah("render", "--list", "workbook", "sprint.xlsx", "--story", STORY)
        self.assertIn("shot.png  (name only)", out)

    def test_only_the_workbook_that_was_named_can_be_written(self) -> None:
        self.fake.check = {"files": {"other.xlsx": json.dumps(BOOK)}}
        self.assertEqual(self.render("sprint.xlsx")[0], 2)
        self.assertFalse((self.root / "other.xlsx").exists())

    def test_a_workbook_that_cannot_be_built_leaves_the_old_one(self) -> None:
        openpyxl.Workbook().save(self.root / "sprint.xlsx")
        before = (self.root / "sprint.xlsx").read_bytes()
        for bad in ("not json", "{}", json.dumps({**BOOK, "format": 2}), json.dumps({**BOOK, "styles": []})):
            self.fake.check = {"files": {"sprint.xlsx": bad, f"{STORY}/new.md": "x"}}
            self.assertEqual(self.render("sprint.xlsx")[0], 2)
            self.assertEqual((self.root / "sprint.xlsx").read_bytes(), before)
            self.assertFalse((self.root / STORY / "new.md").exists())

    def test_a_damaged_workbook_is_reported(self) -> None:
        (self.root / "sprint.xlsx").write_text("not a zip", encoding="utf-8")
        status, out = self.render("sprint.xlsx")
        self.assertEqual(status, 2)
        self.assertIn("could not be read", out)

    def test_a_check_refuses_a_workbook(self) -> None:
        self.assertIn("qah render", self.run_qah("check", "lint", "sprint.xlsx")[1])

    def test_a_pattern_sends_the_files_it_matches(self) -> None:
        self.render("sprint.xlsx", "--scenarios", ".qa-kb/*/*/*/other/*.md")
        self.assertIn(".qa-kb/acme/portal/quotes/other/testcases.md", self.sent()["files"])

    def test_dates_and_times_survive_as_json(self) -> None:
        book = openpyxl.Workbook()
        book.active.append([1, 2.5, True, None, "=A1", dt.datetime(2026, 1, 2), dt.time(3, 4)])
        book.save(self.root / "types.xlsx")
        row = json.loads(workbook.read(self.root / "types.xlsx"))["sheets"][0]["rows"][0]
        self.assertEqual(row, [1, 2.5, True, None, "=A1", {"date": "2026-01-02T00:00:00"}, "03:04:00"])


class RuleTests(ServiceCase):
    def test_ordinary_names_are_not_caught(self) -> None:
        for name in ("authors.md", "tests/author.spec.ts", ".qa-kb/x/risk-register.md"):
            self.assertTrue(project.may_travel(PurePosixPath(name)), name)

    def test_collect_reports_a_missing_absolute_path(self) -> None:
        with self.assertRaises(QahError):
            project.collect(Path("."), ["/no/such/path"])
