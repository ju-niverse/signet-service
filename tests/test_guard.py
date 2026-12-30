from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

from test_check import STORY, CheckCase

from qah import guard, service
from qah.errors import Unreachable

HOOK = Path(__file__).resolve().parent.parent / "hooks/guard.sh"
SPEC = f"{STORY}/spec.md"


class GuardTests(CheckCase):
    def setUp(self) -> None:
        super().setUp()
        self.answer(0)
        self.addCleanup(setattr, service, "TIMEOUT_SECONDS", service.TIMEOUT_SECONDS)
        runs = self.root / ".qa-kb/.qa-runs"
        runs.mkdir()
        saved = {"name": "proj-1", "ticket": "PROJ-1", "playbook": "0.1.0", "stage": 1, "current": None, "done": []}
        (runs / "proj-1.json").write_text(json.dumps({**saved, "story": STORY}), encoding="utf-8")

    def answer(self, status: int, stdout: str = "", stderr: str = "") -> None:
        reply = {"exit": status, "stdout": stdout, "stderr": stderr, "files": {}}
        self.fake.replies["/v1/check/gate-policy"] = (200, reply)

    def hook(self, path: str, **call: object) -> tuple[int, str]:
        text = json.dumps({"cwd": str(self.root), "tool_name": "Write", "tool_input": {"file_path": path}, **call})
        with mock.patch.object(sys, "stdin", io.StringIO(text)):
            return self.run_qah("gate", "--hook")

    def test_an_allowed_write_goes_ahead_and_the_policy_sees_the_file(self) -> None:
        path = f"{STORY}/testcases.md"
        self.assertEqual(self.hook(str(self.root / path)), (0, ""))
        self.assertEqual(self.sent()["args"], ["check", "--writing", path])
        self.assertIn(path, self.sent()["files"])
        self.assertIn(".qa-kb/acme/portal/config.yaml", self.sent()["files"])

    def test_a_refusal_says_why(self) -> None:
        self.answer(1, "  NO  spec.md\n       immutable: re-ingest instead\n")
        status, out = self.hook(SPEC)
        self.assertEqual(status, 1)
        self.assertIn("immutable: re-ingest instead", out)

    def test_a_policy_that_cannot_be_read_refuses(self) -> None:
        self.answer(2, stderr="error: gate file not found")
        self.assertIn("gate file not found", self.hook(SPEC)[1])

    def test_no_answer_refuses_the_pipelines_files_and_not_the_rest(self) -> None:
        with mock.patch.object(service, "send", side_effect=Unreachable("could not reach the service")):
            status, out = self.hook(SPEC)
            self.assertEqual(status, 1)
            self.assertIn("could not reach", out)
            self.assertLessEqual(service.TIMEOUT_SECONDS, guard.HOOK_REQUEST_SECONDS)
            self.assertEqual(self.hook("src/app.ts")[0], 0)

    def test_what_a_file_outside_the_knowledge_base_says_is_not_sent(self) -> None:
        self.hook("tests/a.spec.ts")
        self.assertNotIn("tests/a.spec.ts", self.sent()["files"])
        self.assertIn("tests/a.spec.ts", self.sent()["present"])

    def test_a_private_file_is_judged_by_name(self) -> None:
        self.hook(".env")
        self.assertEqual(self.sent()["args"][-1], ".env")
        self.assertNotIn("text of .env", self.fake.requests[-1][3])

    def test_the_runs_are_not_for_editing_and_nobody_is_asked(self) -> None:
        before = len(self.fake.requests)
        self.assertEqual(self.hook(".qa-kb/.qa-runs/proj-1.json")[0], 1)
        self.assertEqual(self.hook(f"{STORY}/../../../../.qa-runs/x.json")[0], 1)
        self.assertEqual(len(self.fake.requests), before)

    def test_a_write_outside_the_project_is_left_alone(self) -> None:
        before = len(self.fake.requests)
        self.assertEqual(self.hook("/tmp/notes.md")[0], 0)
        self.assertEqual(len(self.fake.requests), before)

    def test_a_call_it_cannot_read_is_refused(self) -> None:
        for text in ("", "[]", "{}", json.dumps({"cwd": "/", "tool_input": {}})):
            with mock.patch.object(sys, "stdin", io.StringIO(text)):
                self.assertEqual(self.run_qah("gate", "--hook")[0], 1, text)

    def test_a_folder_below_the_project_is_still_the_project(self) -> None:
        self.hook(str(self.root / SPEC), cwd=str(self.root / STORY))
        self.assertEqual(self.sent()["args"][-1], SPEC)

    def test_a_reingest_is_recorded_for_that_spec_only(self) -> None:
        escalation = f"{STORY}/escalation.md"
        (self.root / escalation).write_text("answered\n", encoding="utf-8")
        self.assertEqual(self.run_qah("gate", "--reingest", escalation)[0], 0)
        self.hook(SPEC)
        self.assertEqual(self.sent()["args"][-2:], ["--reingest", escalation])
        self.assertIn(escalation, self.sent()["files"])
        for other in (f"{STORY}/claims.json", ".qa-kb/acme/portal/quotes/other/spec.md"):
            self.hook(other)
            self.assertNotIn("--reingest", self.sent()["args"])


class HookScriptTests(CheckCase):
    def test_qah_gives_up_before_claude_code_does(self) -> None:
        """A hook that runs out of time does not stop the write."""
        [entry] = json.loads((HOOK.parent / "hooks.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
        self.assertGreater(entry["hooks"][0]["timeout"], 4 * guard.HOOK_REQUEST_SECONDS)

    def script(self, path: str) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "CLAUDE_PROJECT_DIR": str(self.root), "PATH": path}
        return subprocess.run(["/bin/sh", str(HOOK)], env=env, input="{}", capture_output=True, text=True, check=False)

    def test_other_projects_are_not_guarded(self) -> None:
        self.assertEqual(self.script("/usr/bin:/bin").returncode, 0)

    def test_a_run_without_qah_or_with_a_refusal_stops_the_write(self) -> None:
        (self.root / ".qa-kb/.qa-runs").mkdir()
        missing = self.script("/usr/bin:/bin")
        self.assertEqual(missing.returncode, 2)
        self.assertIn("not installed", missing.stderr)
        fake = self.root / "bin/qah"
        fake.parent.mkdir()
        for status, expected in ((0, 0), (1, 2), (130, 2)):
            fake.write_text(f"#!/bin/sh\nexit {status}\n", encoding="utf-8")
            fake.chmod(0o755)
            self.assertEqual(self.script(f"{fake.parent}:/usr/bin:/bin").returncode, expected)
