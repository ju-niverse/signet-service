from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from unittest import mock

from test_check import STORY, CheckCase
from test_qah import ServiceCase

from qah import __version__, run

ROOT = Path(__file__).resolve().parent.parent
CARD = {
    "kind": "step",
    "playbook": "0.1.0",
    "stage": 1,
    "name": "Spec ingest",
    "step": {
        "id": "1.rules",
        "title": "The rules",
        "instruction": "Quote,\nnever \x1b[2Jguess.",
        "inputs": ["the ticket"],
        "checks": [],
        "produces": [],
    },
    "steps": ["1.rules", "1.write"],
    "optional": [{"id": "1.publish", "title": "Publish"}],
    "tools": ["Read"],
    "unsigned": [],
    "marker": "abc123",
}


def card(step: str, **changes: object) -> dict:
    return {**CARD, "step": {**CARD["step"], "id": step}, **changes}


class RunTests(CheckCase):
    def answer(self, reply: dict) -> None:
        self.fake.replies["/v1/next"] = (200, reply)

    def begin(self) -> str:
        self.answer(CARD)
        status, out = self.run_qah("start", "https://acme.example/browse/PROJ-1?focused=2")
        self.assertEqual(status, 0, out)
        return out

    def test_start_prints_the_card_and_what_to_run_after_it(self) -> None:
        out = self.begin()
        self.assertEqual(self.sent(), {"stage": 1, "done": [], "files": {}, "advance": False})
        for part in ("Quote,\nnever", "step 1 of 2", "Needs: the ticket", "Bash for `qah` only", "ref abc123"):
            self.assertIn(part, out)
        self.assertIn("qah next --run proj-1 --done 1.rules --story", out)
        self.assertIn("Only if the user asks for it: qah next --run proj-1 --step 1.publish", out)
        self.assertNotIn("\x1b", out)

    def test_a_stage_nobody_signs_is_not_called_signed_off(self) -> None:
        self.begin()
        done = {"kind": "signed", "playbook": "0.1.0", "stage": 7, "name": "Digest", "next": None}
        self.answer({**done, "signed_by_user": False})
        out = self.run_qah("next")[1]
        self.assertNotIn("signed off", out)
        self.assertIn("nobody has signed", out)
        self.answer(done)  # a service that does not say
        self.assertIn("is signed off", self.run_qah("next")[1])

    def test_a_busy_service_is_asked_again(self) -> None:
        self.begin()
        busy = (429, {"code": "rate_limited", "message": "Too many requests."})
        self.fake.queued["/v1/next"] = [busy, busy]
        with mock.patch("qah.service.time.sleep") as pause:
            status, out = self.run_qah("next")
        self.assertEqual((status, pause.call_count), (0, 2), out)
        self.fake.queued["/v1/next"] = [busy] * 20
        with mock.patch("qah.service.time.sleep") as pause:
            status, out = self.run_qah("next")
        self.assertEqual(status, 2, out)
        self.assertIn("Too many requests", out)
        self.assertLessEqual(sum(call.args[0] for call in pause.call_args_list), 70)

    def test_only_names_and_statuses_are_sent(self) -> None:
        folder = self.root / STORY
        (folder / "spec.md").write_text("---\ntitle: x\nstatus: signed-off\n---\nsecret text\n", encoding="utf-8")
        (folder / "claims.json").write_text('{"status": "draft", "quote": "secret text"}', encoding="utf-8")
        (folder / "broken.json").write_text("{", encoding="utf-8")
        (folder / "body.md").write_text("no frontmatter\nstatus: signed-off\n", encoding="utf-8")
        self.begin()
        self.answer(card("1.write"))
        self.assertEqual(self.run_qah("next", "--done", "1.rules", "--story", STORY)[0], 0)
        sent = self.sent()
        self.assertEqual(
            sent["files"],
            {
                "spec.md": "signed-off",
                "claims.json": "draft",
                "body.md": "",
                "broken.json": "",
                "testcases.md": "",
            },
        )
        self.assertEqual((sent["done"], sent["playbook"]), (["1.rules"], "0.1.0"))
        self.assertNotIn("secret", self.fake.requests[-1][3])

    def test_a_step_is_done_in_order_and_next_repeats_the_card(self) -> None:
        self.begin()
        status, out = self.run_qah("next", "--done", "1.write")
        self.assertEqual(status, 2)
        self.assertIn("the current step is 1.rules", out)
        self.run_qah("next")
        self.assertEqual(self.sent()["done"], [])

    def test_looking_at_a_card_does_not_move_the_run(self) -> None:
        self.begin()
        self.answer(card("1.publish"))
        self.assertIn("go back to the run: qah next --run proj-1", self.run_qah("next", "--step", "1.publish")[1])
        self.assertEqual(run.find(self.root, None).current, "1.rules")

    def test_a_gate_says_what_it_waits_for_and_a_sign_off_waits_for_the_user(self) -> None:
        self.begin()
        self.answer(card("1.sign-off", kind="gate", unsigned=["spec.md"]))
        self.assertIn("Waiting for: spec.md", self.run_qah("next", "--done", "1.rules")[1])
        following = {"stage": 2, "name": "Claims", "summary": "Extract the claims."}
        self.answer({"kind": "signed", "playbook": "0.1.0", "stage": 1, "name": "Spec ingest", "next": following})
        out = self.run_qah("next")[1]
        self.assertIn("Only when they say to go on, run: qah next --run proj-1 --advance", out)
        self.answer(card("2.rules", stage=2, name="Claims", steps=["2.rules"]))
        self.run_qah("next", "--advance")
        self.assertTrue(self.sent()["advance"])
        self.assertEqual((run.find(self.root, None).stage, run.find(self.root, None).done), (2, ()))

    def test_a_refusal_changes_nothing(self) -> None:
        self.begin()
        before = run.find(self.root, None)
        self.fake.replies["/v1/next"] = (409, {"code": "not_signed_off", "message": "Go back to it."})
        self.assertIn("Go back to it.", self.run_qah("next", "--done", "1.rules")[1])
        self.assertEqual(run.find(self.root, None), before)

    def test_two_runs_have_to_be_told_apart(self) -> None:
        self.begin()
        self.run_qah("start", "PROJ-2")
        self.assertIn("--run proj-1 or --run proj-2", self.run_qah("next")[1])
        self.assertEqual(self.run_qah("next", "--run", "PROJ-2")[0], 0)
        self.assertIn("already started", self.run_qah("start", "PROJ-2")[1])

    def test_a_story_is_picked_up_where_its_files_say(self) -> None:
        self.answer(card("2.rules", stage=2, steps=["2.rules"]))
        self.run_qah("start", "PROJ-1", "--story", STORY)
        self.assertNotIn("stage", self.sent())
        self.assertEqual(run.find(self.root, None).stage, 2)

    def test_a_story_outside_the_knowledge_base_is_refused(self) -> None:
        self.begin()
        for story in ("tests", "../x", "/tmp", ".qa-kb"):
            self.assertEqual(self.run_qah("next", "--story", story)[0], 2, story)

    def test_a_template_comes_from_the_playbook_of_the_run(self) -> None:
        self.begin()
        self.fake.replies["/v1/template/qa-kb/gaps.md?playbook=0.1.0"] = (200, {"name": "x", "text": "# Gaps\n"})
        self.assertEqual(self.run_qah("template", "qa-kb/gaps.md"), (0, "# Gaps\n"))


class SettingsTests(CheckCase):
    def test_paths_the_settings_mention_are_named_and_not_sent(self) -> None:
        settings = "pause: {flag_file: .qa-kb/LOOP-PAUSED}\nspecs: tests/\nkey: .env\nref: docs/none.md\nup: ../x\n"
        (self.root / ".qa-kb/gate.yaml").write_text(settings, encoding="utf-8")
        self.run_qah("check", "lint", "paused")
        self.assertEqual(self.sent()["present"], ["tests/"])
        (self.root / ".qa-kb/LOOP-PAUSED").write_text("held", encoding="utf-8")
        self.run_qah("check", "lint", "paused")
        self.assertEqual(self.sent()["present"], [".qa-kb/LOOP-PAUSED", "tests/"])

    def test_a_file_the_check_asks_for_can_be_added(self) -> None:
        self.run_qah("check", "--with", "tests/a.spec.ts", "lint", STORY)
        self.assertEqual(self.sent()["args"], [STORY])
        self.assertIn("tests/a.spec.ts", self.sent()["files"])
        self.assertEqual(self.run_qah("check", "--with", ".env", "lint")[0], 2)
        self.assertEqual(self.run_qah("check", "--with", "gone.md", "lint")[0], 2)


class ToolTests(CheckCase):
    def test_a_tool_runs_here_and_sends_nothing(self) -> None:
        spec = self.root / STORY / "spec.md"
        spec.write_text("---\nstatus: draft\n---\nText.\n", encoding="utf-8")
        claims = self.root / STORY / "claims.json"
        claims.write_text('{"status": "draft"}', encoding="utf-8")
        before = len(self.fake.requests)
        self.assertEqual(self.run_qah("tool", "fm-status", str(claims), "--to", "signed-off", "--stamp-inputs")[0], 0)
        self.assertEqual(len(self.fake.requests), before)
        signed = json.loads(claims.read_text(encoding="utf-8"))
        self.assertEqual((signed["status"], list(signed["inputs"])), ("signed-off", ["spec.md"]))

    def test_a_test_run_is_checked_and_packed_without_sending_anything(self) -> None:
        story = self.root / STORY
        capture = story / "evidence/TC-DEMO-001/network.json"
        capture.parent.mkdir(parents=True)
        capture.write_text(json.dumps({"headers": {"Authorization": "Bearer abc", "Accept": "x"}}), encoding="utf-8")
        cases = "| TC ID | Title | AC |\n|---|---|---|\n| TC-DEMO-001 | Saves | AC1 |\n"
        (story / "testcases.md").write_text(f"---\nstatus: signed-off\n---\n{cases}", encoding="utf-8")
        head = "| TC | ac_mapping | Status | Actual | Evidence | Re-run | Incident |\n|---|---|---|---|---|---|---|\n"
        row = "| TC-DEMO-001 | AC1 | PASS | saved | evidence/TC-DEMO-001/network.json | — | — |\n"
        log = story / "test-execution-log.md"
        log.write_text(f"---\nstatus: draft\n---\n{head}{row}", encoding="utf-8")
        report = self.root / "report.json"
        result = {"status": "passed", "duration": 5}
        test = {"status": "expected", "results": [result]}
        suites = [{"title": "s", "specs": [{"title": "saves", "ok": True, "tests": [test]}]}]
        report.write_text(json.dumps({"config": {}, "suites": suites}), encoding="utf-8")

        before = len(self.fake.requests)
        anchor = ("tool", "effort-anchor")
        self.assertEqual(self.run_qah(*anchor, "start", STORY, "--stage", "6", "--at", "2026-01-01T09:00:00Z")[0], 0)
        self.assertEqual(self.run_qah("tool", "execution-results", STORY)[0], 0)
        self.assertEqual(self.run_qah("tool", "result-pack", STORY, "--write")[0], 0)
        self.assertEqual(self.run_qah("tool", "suite-health", "report.json", "--at", "2026-01-01")[0], 0)
        stop = ("stop", STORY, "--stage", "6", "--at", "2026-01-01T10:00:00Z", "--what", "log", "--why", "done")
        self.assertEqual(self.run_qah(*anchor, *stop)[0], 0)
        self.assertEqual(self.run_qah(*anchor, "report", STORY)[0], 0)
        self.assertEqual(len(self.fake.requests), before)
        packed = [p.read_text(encoding="utf-8") for p in (story / "pack").rglob("*.json")]
        self.assertEqual(len(packed), 1)
        self.assertNotIn("Bearer abc", packed[0])

        log.write_text(log.read_text(encoding="utf-8").replace("network.json", "gone.json"), encoding="utf-8")
        self.assertEqual(self.run_qah("tool", "execution-results", STORY)[0], 1)

    def test_the_pack_boxes_the_result_on_a_screenshot(self) -> None:
        story = self.root / STORY
        shot = story / "evidence/TC-DEMO-001/page.png"
        shot.parent.mkdir(parents=True)
        shot.write_bytes(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR\0\0\0\x64\0\0\0\x64")
        head = "| TC | ac_mapping | Status | Actual | Evidence |\n|---|---|---|---|---|\n"
        row = "| TC-DEMO-001 | AC1 | PASS | saved | evidence/TC-DEMO-001/page.png |\n"
        (story / "test-execution-log.md").write_text(head + row, encoding="utf-8")
        self.assertEqual(self.run_qah("tool", "result-pack", STORY, "--write")[0], 1)  # nothing says where to look
        mark = {"box": [10, 20, 30, 40], "shows": "correct", "note": "saved"}
        shot.with_name("marks.json").write_text(json.dumps({"page.png": [mark]}), encoding="utf-8")
        self.assertEqual(self.run_qah("tool", "result-pack", STORY, "--write")[0], 0)
        page = (story / "pack/index.html").read_text(encoding="utf-8")
        self.assertIn("Correct: saved", page)
        self.assertFalse((story / "pack/evidence/TC-DEMO-001/marks.json").exists())

    def test_every_tool_starts(self) -> None:
        folder = ROOT / "src/qah/tools"
        tools = [p for p in folder.glob("*.py") if not p.name.startswith("_")]
        self.assertGreater(len(tools), 3)
        for tool in tools:
            done = subprocess.run([sys.executable, str(tool), "--help"], capture_output=True, text=True)
            self.assertIn(done.returncode, (0, 3), f"{tool.name}: {done.stderr}")  # 3: an optional package is missing


class PackageTests(ServiceCase):
    def test_versions_agree(self) -> None:
        plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(plugin["version"], __version__)

    def test_the_skill_names_only_commands_that_exist(self) -> None:
        text = (ROOT / "skills/qa/SKILL.md").read_text(encoding="utf-8")
        command = [sys.executable, "-m", "qah", "--help"]
        help_text = subprocess.run(command, capture_output=True, text=True, check=True).stdout
        for command in set(re.findall(r"`qah ([a-z]+)", text)):
            self.assertRegex(help_text, rf"(?m)^    {command}\s")
