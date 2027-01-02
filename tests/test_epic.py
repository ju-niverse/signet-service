"""Several stories of one epic, worked through together and signed off one by one."""

from __future__ import annotations

import json
from unittest import mock

from test_check import CheckCase

from qah import report, run, service

STEPS = {1: ("1.story", "1.write"), 2: ("2.claims",), 3: ("3.write",)}
GATES = {1: ("spec.md",), 2: ("claims.json", "gaps.md"), 3: ("questions.md",)}
EPIC = ".qa-kb/portal/proj-10"


def answer(body: dict) -> dict:
    """The service's rules, small: stage 2 may open on drafts, stage 3 may not."""
    stage, files = body.get("stage", 1), body["files"]
    done = body["done"]

    def reply(at: int, step: str, kind: str = "step", unsigned: tuple[str, ...] = ()) -> dict:
        card = {"id": step, "title": f"Title {step}", "instruction": f"Do {step}.", "inputs": [], "checks": []}
        return {
            **{"kind": kind, "playbook": "1", "stage": at, "name": f"Stage {at}", "steps": list(STEPS[at])},
            **{"step": {**card, "produces": []}, "optional": [], "tools": ["Read"], "unsigned": list(unsigned)},
            "marker": "m",
        }

    for step in STEPS[stage]:
        if step not in done:
            return reply(stage, step)
    if stage == 1 and body.get("ahead") and "spec.md" in files:
        return reply(2, STEPS[2][0])
    wanted = [f for s in range(1, stage + 1) for f in GATES[s]]
    if unsigned := tuple(f for f in wanted if files.get(f) != "signed-off"):
        return reply(stage, f"{stage}.sign-off", "gate", unsigned)
    if body["advance"] and stage < 3:
        return reply(stage + 1, STEPS[stage + 1][0])
    return {"kind": "signed", "playbook": "1", "stage": stage, "name": f"Stage {stage}", "next": None}


class EpicCase(CheckCase):
    def setUp(self) -> None:
        super().setUp()
        (self.root / ".qa-kb/acme/portal/config.yaml").unlink()
        (self.root / ".qa-kb/portal").mkdir()
        (self.root / ".qa-kb/portal/config.yaml").write_text("kind: platform\n", encoding="utf-8")
        self.bodies: list[dict] = []

        def call(path: str, body: dict | None = None) -> dict:
            self.assertEqual(path, "/v1/next")
            self.bodies.append(json.loads(json.dumps(body)))
            return answer(self.bodies[-1])

        patch = mock.patch.object(service, "call", call)
        patch.start()
        self.addCleanup(patch.stop)

    def epic(self, *args: str, expect: int = 0) -> str:
        status, out = self.run_qah("epic", *args)
        self.assertEqual(status, expect, out)
        return out

    def begin(self) -> str:
        return self.epic("start", "PROJ-10", "--stories", "PROJ-1", "PROJ-2", "PROJ-3")

    def write(self, story: str, **files: str) -> None:
        folder = self.root / EPIC / story
        folder.mkdir(parents=True, exist_ok=True)
        for name, text in files.items():
            stem, _, suffix = name.rpartition("_")
            (folder / f"{stem}.{suffix}").write_text(text, encoding="utf-8")

    def drafted(self, *stories: str) -> None:
        """Stages 1 and 2 done for each, as drafts."""
        self.begin()
        self.epic("next", "PROJ-10", "--done", "1.story")
        for story in stories:
            self.write(story, spec_md=f"---\nstatus: draft\ntitle: The {story}\n---\nx\n")
        for story in {"proj-1", "proj-2", "proj-3"} - set(stories):
            self.epic("hold", "PROJ-10", story, "--why", "The ticket has no acceptance criteria")
        self.epic("next", "PROJ-10", "--done", "1.write")
        for story in stories:
            self.write(story, claims_json='{"status": "draft"}', gaps_md="---\nstatus: draft\n---\n")
        self.gate = self.epic("next", "PROJ-10", "--done", "2.claims")


class WalkTests(EpicCase):
    def test_one_card_serves_every_story(self) -> None:
        out = self.begin()
        self.assertEqual(out.count("Do 1.story."), 1)
        for part in ("PROJ-1", "PROJ-2", "PROJ-3", f"{EPIC}/proj-2", "qah epic next proj-10 --done 1.story"):
            self.assertIn(part, out)
        self.assertEqual(len(self.bodies), 3)
        self.assertTrue(all(body["ahead"] for body in self.bodies))
        out = self.epic("next", "PROJ-10", "--done", "1.story")
        self.assertEqual(out.count("Do 1.write."), 1)

    def test_it_stops_once_for_both_stages(self) -> None:
        self.drafted("proj-1", "proj-2", "proj-3")
        self.assertIn("qah epic sign-off proj-10", self.gate)
        self.assertNotIn("Do 2.sign-off", self.gate)
        self.assertIn("reports/proj-10.html", self.gate)
        self.assertEqual({run.find(self.root, f"PROJ-{n}").stage for n in (1, 2, 3)}, {2})

    def test_a_story_that_cannot_go_on_does_not_stop_the_others(self) -> None:
        self.drafted("proj-1", "proj-2")
        self.assertIn("The ticket has no acceptance criteria", self.gate)
        self.assertEqual(run.find(self.root, "PROJ-3").current, "1.write")
        self.assertIn("proj-3", self.epic("resume", "PROJ-10", "PROJ-3"))
        self.assertIn("Do 1.write.", self.epic("next", "PROJ-10"))

    def test_a_sign_off_is_recorded_in_each_story_except_those_named(self) -> None:
        self.drafted("proj-1", "proj-2", "proj-3")
        out = self.epic("sign-off", "PROJ-10", "--except", "PROJ-2", "--source", "in-chat:2026-01-05")
        for story, status in (("proj-1", "signed-off"), ("proj-2", "draft"), ("proj-3", "signed-off")):
            folder = self.root / EPIC / story
            self.assertEqual(set(run.statuses(folder).values()), {status}, out)
        self.assertIn("in-chat:2026-01-05", (self.root / EPIC / "proj-1/spec.md").read_text(encoding="utf-8"))
        self.epic("next", "PROJ-10", "--advance")
        self.assertEqual([run.find(self.root, f"PROJ-{n}").stage for n in (1, 2, 3)], [3, 2, 3])

    def test_nothing_is_signed_off_before_its_gate_or_without_saying_who(self) -> None:
        self.begin()
        self.write("proj-1", spec_md="---\nstatus: draft\n---\nx\n")
        self.assertIn("not at a sign-off", self.epic("sign-off", "PROJ-10", "--source", "in-chat:2026-01-05", expect=1))
        self.assertIn("draft", (self.root / EPIC / "proj-1/spec.md").read_text(encoding="utf-8"))
        self.assertIn("in-chat:", self.epic("sign-off", "PROJ-10", "--source", "me", expect=2))
        wrong = ("--except", "PROJ-9", "--source", "in-chat:2026-01-05")
        self.assertIn("PROJ-9", self.epic("sign-off", "PROJ-10", *wrong, expect=2))

    def test_the_stages_after_the_questions_are_done_one_story_at_a_time(self) -> None:
        self.drafted("proj-1", "proj-2", "proj-3")
        self.epic("sign-off", "PROJ-10", "--source", "in-chat:2026-01-05")
        self.epic("next", "PROJ-10", "--advance")
        for n in (1, 2, 3):
            self.write(f"proj-{n}", questions_md="---\nstatus: draft\n---\n")
        self.epic("next", "PROJ-10", "--done", "3.write")
        self.epic("sign-off", "PROJ-10", "--source", "in-chat:2026-01-05")
        out = self.epic("next", "PROJ-10", "--advance")
        self.assertIn("qah next --run <story> --advance", out)
        self.assertIn("one story at a time: PROJ-1, PROJ-2, PROJ-3", out)
        self.assertEqual({run.find(self.root, f"PROJ-{n}").stage for n in (1, 2, 3)}, {3})

    def test_a_blocking_question_or_a_missing_file_holds_the_sign_off(self) -> None:
        self.drafted("proj-1", "proj-2", "proj-3")
        self.epic("sign-off", "PROJ-10", "--source", "in-chat:2026-01-05")
        self.epic("next", "PROJ-10", "--advance")
        self.write("proj-1", questions_md="---\nstatus: draft\n---\n")
        self.write("proj-2", questions_md=QUESTIONS)
        out = self.epic("next", "PROJ-10", "--done", "3.write")
        self.assertIn("To be signed off: PROJ-1.", out)
        self.assertIn("Waiting for answers: PROJ-2.", out)
        self.assertIn("PROJ-3: questions.md is not there", out)
        out = self.epic("sign-off", "PROJ-10", "--source", "in-chat:2026-01-05", expect=1)
        self.assertIn("PROJ-2: 1 blocking question", out)
        self.assertIn("status: draft", (self.root / EPIC / "proj-2/questions.md").read_text(encoding="utf-8"))
        self.assertIn("signed-off", (self.root / EPIC / "proj-1/questions.md").read_text(encoding="utf-8"))

    def test_a_break_in_the_middle_can_be_repeated(self) -> None:
        self.begin()
        calls = iter([None, None])
        real = service.call

        def fails_later(path: str, body: dict | None = None) -> dict:
            if next(calls, "stop") == "stop":
                raise service.QahError("Too many requests.")
            return real(path, body)

        with mock.patch.object(service, "call", fails_later):
            self.assertIn("PROJ-3", self.epic("next", "PROJ-10", "--done", "1.story", expect=2))
        self.epic("next", "PROJ-10", "--done", "1.story")
        self.assertEqual({run.find(self.root, f"PROJ-{n}").current for n in (1, 2, 3)}, {"1.write"})

    def test_a_wrong_start_changes_nothing(self) -> None:
        before = sorted(self.root.rglob("*"))
        self.epic("start", "PROJ-10", "--stories", "PROJ-1", "proj-1", expect=2)
        self.epic("start", "PROJ-10", "--stories", "PROJ-1", "--scope", "../x", expect=2)
        self.epic("start", "PROJ-10", "--stories", "PROJ-10", expect=2)
        self.assertEqual(sorted(self.root.rglob("*")), before)
        self.begin()
        self.assertIn("already started", self.epic("start", "PROJ-10", "--stories", "PROJ-4", expect=2))


GAPS = """---
status: draft
---
| id | claim_ref | status | evidence |
|---|---|---|---|
| g-1 | AC1 | ambiguous | two <b>readings</b> of `a file` b |
| g-2 | AC1 | confirmed | agrees |
"""
QUESTIONS = """---
status: draft
---

## Q-1 · item_ref: `AC1`

**status:** escalated  **blocker:** true  **stale:** false

### Q4 · WHAT is the exact expected outcome?
- answer: `UNKNOWN`
- question: Who pays <script>alert(1)</script>?
- escalate_to: `Ada Example` (`a1`)

### Q5 · WHAT data is needed?
- answer: `UNKNOWN`
- question: Which order can we use?
- escalate_to: null

## Q-2 · item_ref: `AC2`

**status:** partial  **blocker:** false  **stale:** false

### Q8 · WHAT is the teardown?
- answer: `UNKNOWN`
- question: Which order can we use?
- escalate_to: null
"""


class ReportTests(EpicCase):
    def page(self) -> str:
        return (self.root / ".qa-kb/reports/proj-10.html").read_text(encoding="utf-8")

    def test_the_table_is_short_and_says_what_needs_the_user(self) -> None:
        self.drafted("proj-1", "proj-2")
        self.write("proj-2", questions_md=QUESTIONS)
        status, out = self.run_qah("report", "PROJ-10")
        self.assertEqual(status, 0, out)
        rows = [line for line in out.splitlines() if line.startswith("| PROJ-")]
        self.assertEqual(len(rows), 3)
        self.assertIn("PROJ-1 | 2. Claims | Read and sign off", next(r for r in rows if "PROJ-1 " in r))
        self.assertIn("1 blocking question", next(r for r in rows if "PROJ-2 " in r))
        self.assertIn("The ticket has no acceptance criteria", next(r for r in rows if "PROJ-3 " in r))

    def test_a_question_the_user_deferred_is_not_asked_again(self) -> None:
        accepted = "---\naccept_gaps:\n  - item: Q-1\n    rationale: later\n---\n"
        self.drafted("proj-1", "proj-2", "proj-3")
        self.write("proj-2", questions_md=QUESTIONS)
        self.write("proj-2", **{"accepted-gaps_md": accepted})
        status, out = self.run_qah("report", "PROJ-10")
        self.assertEqual(status, 0, out)
        row = next(line for line in out.splitlines() if "PROJ-2 " in line or "PROJ-2," in line)
        self.assertNotIn("question", row)
        page = self.page()
        self.assertNotIn("one message per person", page)
        self.assertIn("Deferred questions", page)
        self.assertEqual(page.count("Which order can we use?"), 1)

    def test_a_deferred_question_is_matched_by_its_words_when_no_item_is_named(self) -> None:
        table = "---\naccept_gaps: []\n---\n| Question | Items |\n|---|---|\n| Which order can we use? | Q-2 |\n"
        self.drafted("proj-1", "proj-2", "proj-3")
        self.write("proj-2", questions_md=QUESTIONS)
        self.write("proj-2", **{"accepted-gaps_md": table})
        story = report.read_story(self.root, run.find(self.root, "PROJ-2"))
        self.assertEqual(story.blocking, 1)
        self.assertEqual([a.text for a in story.asked if a.deferred], ["Which order can we use?"] * 2)
        self.assertNotIn("other open question", "; ".join(story.needs()))

    def test_a_remark_is_something_to_read(self) -> None:
        self.drafted("proj-1", "proj-2", "proj-3")
        self.epic("note", "PROJ-10", "PROJ-1", "AC 2 contradicts PROJ-2")
        self.assertIn("| PROJ-1 | 2. Claims | 1 remark; ", self.run_qah("report", "PROJ-10")[1])

    def test_stories_that_stand_alike_share_a_row(self) -> None:
        self.drafted("proj-1", "proj-2", "proj-3")
        self.assertIn("| PROJ-1, PROJ-2, PROJ-3 | 2. Claims |", self.run_qah("report", "PROJ-10")[1])

    def test_the_page_holds_the_detail_and_runs_nothing(self) -> None:
        self.drafted("proj-1", "proj-2")
        self.write("proj-2", questions_md=QUESTIONS)
        self.write(
            "proj-1",
            gaps_md=GAPS,
        )
        self.epic("note", "PROJ-10", "PROJ-1", "AC 2 contradicts PROJ-2")
        self.run_qah("report", "PROJ-10")
        page = self.page()
        for part in ("The proj-1", "Ada Example", "AC 2 contradicts PROJ-2", "ambiguous", "default-src 'none'"):
            self.assertIn(part, page)
        self.assertLess(page.index("AC 2 contradicts PROJ-2"), page.index("Each story"))
        self.assertIn("(blocking)", page)
        self.assertNotIn("Which order can we use? (blocking)", page)
        self.assertNotIn("blanks to fill", page)
        self.assertEqual(page.count("Which order can we use?"), 1)
        self.assertIn("of a file b", page)
        self.assertNotIn("<script", page)
        self.assertNotIn("<b>readings", page)
        self.assertNotIn("g-2", page)
        self.assertNotRegex(page, r"(?:src|href)=\"https?:")

    def test_nothing_is_sent_for_a_report(self) -> None:
        self.drafted("proj-1", "proj-2", "proj-3")
        before = len(self.bodies)
        self.run_qah("report", "PROJ-10")
        self.assertEqual(len(self.bodies), before)
        self.assertNotIn("The proj-1", json.dumps(self.bodies))

    def test_a_single_story_has_a_report_too(self) -> None:
        self.drafted("proj-1", "proj-2", "proj-3")
        self.assertEqual(self.run_qah("report", "PROJ-1")[0], 0)
        self.assertTrue((self.root / ".qa-kb/reports/proj-1.html").is_file())
        self.assertEqual(self.run_qah("report", "PROJ-77")[0], 2)

    def test_blanks_and_cases_are_counted_from_the_cases_alone(self) -> None:
        cases = "---\nneeds_data_count: 1\n---\n## TC-1 — a\n- x: <NEEDS_DATA>\n## TC-2 — b\n"
        self.drafted("proj-1", "proj-2", "proj-3")
        self.write("proj-1", testcases_md=cases)
        story = report.read_story(self.root, run.find(self.root, "PROJ-1"))
        self.assertEqual((story.cases, story.blanks), (2, 1))
