"""The shipped `direct` and `verify` procedures: their shape, their prompts and their review bounds."""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery import (brief_evidence, engine_core, engine_reply, engine_session, engine_standards, fail_proof,
                                  issue_setup, outline_record, procedure_check)
from agent_tools.delivery.engine_core import RunGroup, Stop
from agent_tools.delivery.engine_graders import GRADERS, dropped
from tests.engine_round_fixtures import F, G, H
from tests.engine_route_walk import BRIEF_FILLED, UNMEASURED, preflighted
from tests.test_engine_check import PROCEDURES, REPO_ROOT, SHIPPED_INPUTS, UNNAMED, load, save, step
from tests.test_engine_outline_route_steps import BUILD_INPUTS, BUILT as BUILT_SLICE, to_the_implement

TIER = "fast"

SHA = "a" * 40
MARKED = {"verdict": "read", "began_from": SHA}
BRIEFS = ("direct-implement", "outline-slice", "direct-fix-lite", "direct-fix-full", "direct-fix-escalated", "verify-fix",
          "land-ci-fix", "land-sync-fix", "look-fix", "outline", "outline-fix", "outline-revise", "plan", "plan-revise",
          "design-review", "design-rereview", "plan-review", "plan-rereview", "direct-review", "direct-review-lite",
          "direct-rereview-lite", "direct-rereview-full", "direct-rereview-escalated", "land-ci-review",
          "land-sync-review", "land-sync-rereview", "look-review", "verify-fix-review")
NEW_WORDING = re.compile(r"costly-test|decided_in|extends|expensive_reason|cheapest level")
# Project, language and test-tool names; a name that is also an ordinary English word is left out.
LISTED_NAMES = re.compile(
    r"\b(nix|nixos|nix-config|darwin|flake|home-manager|devenv|python|pytest|unittest|pyright|mypy|ruff|bash|zsh|"
    r"javascript|typescript|jest|mocha|vitest|jasmine|cypress|playwright|selenium|npm|pnpm|yarn|java|junit|kotlin|"
    r"ruby|rspec|php|phpunit|perl|rust|cargo|rustc|golang|dotnet|xunit|nunit|mstest|csharp|tox|nox|bats|"
    r"claude|codex|github|fagenorn)\b|\.NET", re.I)
NAMED = [{"severity": "important", "file": "a.py:1", "failing_input": "f('')", "summary": "s", "kind": "other"}]
GRADING = [{"id": "AC1", "met": True, "evidence": "test_x"}]
PREFLIGHT = {"branch": "b", "worktree_path": "/w", "integration_branch": "main", "base": "origin/main", "issue_text": "t", "plan": "",
             "fail_proof": "builder", "published": None}
IMPLEMENTED = {"status": "done", "start_head": SHA, "commit": SHA, "notes": "n", "tests": [],
               "acceptance": [{"id": "AC1", "text": "t", "kind": "code", "result": "r"}],
               "sensitive": False, "ineligible": False}
INDEPENDENT = {"verdict": "pass", "findings": []}


def reported(name: str, outcome: str, result: dict) -> list[dict]:
    return [{"type": "entered", "step": name},
            {"type": "outcome", "step": name, "outcome": outcome, "result": result}]


def lite_review(verdict: str, findings: list[dict]) -> dict:
    return {"verdict": verdict, "findings": findings, "acceptance": GRADING, "escalate": False}


def to_the_lite_group() -> list[dict]:
    return (preflighted(PREFLIGHT) + reported("implement", "done", IMPLEMENTED)
            + reported("prove", "unmeasured", UNMEASURED))


def called(name: str) -> list[dict]:
    """A `call` step's one child run that ended `done`."""
    return reported(name, "done", {"items": [{"end": "done"}]})


def lite_round(review: dict, independent: bool = True) -> list[dict]:
    """A visit of the lite review group: the first one follows the publish call and holds the independent review and
    the early checks; a revisit after an unusable review asks the review alone."""
    events = (called("lite-publish") if independent else []) + [{"type": "entered", "step": "lite-group"}]
    events += reported("lite-review", review["verdict"], review)
    return events + (reported("lite-independent", "pass", INDEPENDENT)
                     + reported("lite-checks", "passed", {"verdict": "passed"}) if independent else [])


def replayed(events: list[dict], rounds=()) -> engine_core.Replay:
    return engine_core.replay(load(PROCEDURES, "direct"),
                              {**SHIPPED_INPUTS, "rounds": list(rounds), "answers": []}, events)


def fix(n: int) -> dict:
    return {"status": "done", "start_head": SHA, "commit": str(n) * 40, "notes": "n", "tests": [], "declines": []}


def fixed_by(reply: dict, route: str = "lite") -> list[dict]:
    """The head recorded before the route's fix starts, then the fix's reply."""
    return reported(f"{route}-mark", "read", MARKED) + reported(f"{route}-fix", "done", reply)


def proved_again() -> list[dict]:
    """The re-push of the lite route's fix and the proof of the fixed head, which a project without tests leaves
    unmeasured."""
    return called("lite-repush") + reported("lite-reprove", "unmeasured", UNMEASURED)


def repushed() -> list[dict]:
    """The re-push, the proof and then the brief check of the lite route's fix, the last step before the re-review."""
    return proved_again() + reported("lite-brief", "filled", BRIEF_FILLED)


def rereview(findings: list[dict]) -> list[dict]:
    return repushed() + reported("lite-rereview", "findings", {"verdict": "findings", "findings": findings})


class DirectProcedureTest(unittest.TestCase):
    def test_a_direct_build_accepted_at_its_first_proof_passes_full_reprove_after_a_review_fix_and_an_erring_reprove_still_stops(self):
        acceptance = [{"test": "checks/check_a.py", "head": SHA}]
        errored = {"verdict": "error", "measured": False, "reason": "checks/check_a.py does not pass with the change",
                   "tests": [], "passing": [], "named": [], "failing": ["checks/check_a.py"]}
        accept = {"status": "accepted", "start_head": SHA, "commit": SHA, "notes": "accepted: it needs a display", "tests": []}
        full = lite_review("findings", NAMED)
        group = (called("full-publish") + [{"type": "entered", "step": "full-group"}]
                 + reported("full-review", "findings", {**full, "acceptance": GRADING})
                 + reported("full-independent", "pass", INDEPENDENT) + reported("full-checks", "passed", {"verdict": "passed"}))

        def reproved(*reprove: list[dict]) -> engine_core.Replay:
            events = (preflighted(PREFLIGHT) + reported("implement", "done", dict(IMPLEMENTED, sensitive=True))
                      + reported("prove", "error", errored) + reported("prove-fix", "accepted", accept) + group
                      + fixed_by(fix(1), "full") + called("full-repush") + [e for one in reprove for e in one])
            return engine_core.replay(load(PROCEDURES, "direct"), {**SHIPPED_INPUTS, "rounds": [], "answers": [],
                                      "stopped": "task", "answered": "task", "accepted": acceptance}, events)

        def edges(replay: engine_core.Replay) -> list[tuple[str, str]]:
            return [(t.step, t.outcome) for t in replay.transitions]

        entered = reproved()
        taken = edges(entered)
        self.assertEqual(taken[taken.index(("prove", "error")):][:5], [
            ("prove", "error"), ("prove-failed", "answer"), ("prove-fix", "accepted"), ("prove-accepted", "accepted"),
            ("implemented", "full")])
        self.assertEqual(edges(entered)[-2:], [("full-fixed", "done"), ("full-repush", "done")])
        self.assertEqual((entered.action.step, dict(entered.action.args)["run.accepted"]), ("full-reprove", acceptance))
        kept = reproved(reported("full-reprove", "unmeasured", UNMEASURED))
        self.assertEqual((edges(kept)[-1], kept.action.step), (("full-reprove", "unmeasured"), "full-brief"))
        stopped = reproved(reported("full-reprove", "error", errored))
        self.assertEqual(edges(stopped)[-1], ("full-reprove", "error"))
        self.assertEqual(stopped.action, Stop("prove-unresolved", "owner-decision", "preflight"))

    def test_the_direct_steps_that_commit_are_the_only_mutating_ones(self):
        self.assertEqual([s["id"] for s in load(PROCEDURES, "direct")["steps"] if s.get("mutates")],
                         ["answer-apply", "implement", "prove-fix", "prove-answer", "lite-fix", "escalated-fix", "full-fix"])
        self.assertEqual([s["id"] for s in load(PROCEDURES, "verify")["steps"] if s.get("mutates")], ["fix"])

    def test_only_the_direct_implementer_steps_name_a_worktree(self):
        named = {"path": "preflight.worktree_path", "branch": "preflight.branch"}
        direct = {s["id"]: s["worktree"] for s in load(PROCEDURES, "direct")["steps"] if "worktree" in s}
        self.assertEqual(direct, {"answer-apply": named, "implement": named, "prove-fix": named, "prove-answer": named, "lite-fix": named,
                                  "escalated-fix": named, "full-fix": named})
        outline = {"outline-build.json": {name: named for name in ("answer-apply", "prove-answer", "prove-fix", "prove-resolve", "lite-fix", "escalated-fix", "full-fix")},
                   "outline-slice.json": {"build": {"path": "slice.worktree_path", "branch": "slice.branch"}}}
        for path in sorted(PROCEDURES.glob("*.json")):
            if path.name in ("direct.json", "command_verdicts.json"):
                continue
            with self.subTest(path.name):
                steps = json.loads(path.read_text(encoding="utf-8")).get("steps", [])
                self.assertEqual({s["id"]: s["worktree"] for s in steps if "worktree" in s},
                                 outline.get(path.name, {}))

    def test_the_direct_implementer_prompts_show_commands_in_the_worktree(self):
        steps = {s["id"]: s for s in load(PROCEDURES, "direct")["steps"]}
        for name in ("implement", "lite-fix", "escalated-fix", "full-fix"):
            with self.subTest(name):
                step = steps[name]
                args = tuple((path, "/srv/p/wt" if path == "preflight.worktree_path" else f"<{path}>")
                             for path in step["in"])
                text = engine_session.render_prompt(
                    (PROCEDURES / step["prompt"]).read_text(encoding="utf-8"), args)
                blocks = re.findall(r"```[^\n]*\n(.*?)```", text, re.DOTALL)
                lines = [line for block in blocks for line in block.splitlines() if line.strip()]
                self.assertTrue(lines)
                self.assertLess(len(text.encode("utf-8")), 8192)
                for line in lines:
                    self.assertIn("/srv/p/wt", line)

    def test_the_implementer_builds_an_approved_plan_and_applies_the_eligibility_check_to_no_planned_issue(self):
        text = (PROCEDURES / "direct-implement.md").read_text(encoding="utf-8")
        planned = text.split("\nBEGIN APPROVED PLAN\n", 1)[0]
        self.assertIn("approved plan", planned)
        self.assertIn("every task", planned)
        self.assertIn("not eligibility", planned)

    def test_the_implementer_is_given_the_plan_the_engine_verified_not_a_comment_it_picks_by_marker(self):
        direct = load(PROCEDURES, "direct")["steps"]
        implement = next(s for s in direct if s["id"] == "implement")
        self.assertIn("run.holder", next(s for s in direct if s["id"] == "preflight")["in"])
        self.assertIn("preflight.plan", implement["in"])
        self.assertNotIn("run.holder", implement["in"])
        template = (PROCEDURES / implement["prompt"]).read_text(encoding="utf-8")
        for plan, block in (("THE PLAN", "BEGIN APPROVED PLAN\nTHE PLAN\nEND APPROVED PLAN"),
                            ("", "BEGIN APPROVED PLAN\n\nEND APPROVED PLAN")):
            text = engine_session.render_prompt(
                template, tuple((path, plan if path == "preflight.plan" else f"<{path}>") for path in implement["in"]))
            self.assertIn(block, text)
        self.assertNotIn(issue_setup.PLAN_MARKER, template)

    def test_the_planner_prompts_ask_for_a_read_only_shell_and_read_the_worktree_by_path(self):
        steps = {s["id"]: s for s in load(PROCEDURES, "deliver")["steps"]}
        for name in ("plan", "plan-revise"):
            with self.subTest(name):
                text = engine_session.render_prompt(
                    (PROCEDURES / steps[name]["prompt"]).read_text(encoding="utf-8"),
                    tuple((path, "/srv/p/wt" if path == "plan-preflight.worktree_path" else f"<{path}>")
                          for path in steps[name]["in"]))
                self.assertIn("shell only to read", text)
                self.assertNotIn("Bash or Read", text)
                self.assertIn("project root", text)  # the session's directory is not the worktree
                self.assertIn("by their absolute path under /srv/p/wt", text)
                self.assertIn(f"at most {issue_setup.PLAN_LIMIT} characters", text)
                self.assertIn("task_numbers", text)
                self.assertIn("evidence an empty string", text)  # a blocked reply fills every required member
        plan = (PROCEDURES / steps["plan"]["prompt"]).read_text(encoding="utf-8")
        gate = next(line for line in plan.splitlines() if "grep or deny gate" in line)
        self.assertIn("Grep tool", gate)

    def test_the_plan_reply_schema_takes_a_blocked_reply_with_empty_members_and_requires_the_task_numbers(self):
        schema = json.loads((PROCEDURES / "plan.reply.json").read_text(encoding="utf-8"))
        blocked = {"status": "blocked", "evidence": "", "tasks": [], "task_numbers": [], "declines": [],
                   "notes": "Which option?", "obsolete_facts": ""}
        self.assertIsNone(engine_reply.reply_problem(schema, blocked))
        self.assertIsNotNone(engine_reply.reply_problem(schema, {k: v for k, v in blocked.items()
                                                                 if k != "task_numbers"}))
        self.assertIsNotNone(engine_reply.reply_problem(schema, dict(blocked, task_numbers=["1"])))

    def test_the_plan_review_reply_names_only_important_and_critical_findings(self):
        schema = json.loads((PROCEDURES / "plan-review.reply.json").read_text(encoding="utf-8"))
        finding = {"severity": "important", "file": "plan.md", "failing_input": "x", "summary": "s", "kind": "other"}
        for severity, admitted in (("important", True), ("critical", True), ("minor", False)):
            with self.subTest(severity):
                reply = {"verdict": "findings", "findings": [dict(finding, severity=severity)]}
                self.assertEqual(engine_reply.reply_problem(schema, reply) is None, admitted)

    def test_the_direct_review_roles(self):
        direct = load(PROCEDURES, "direct")
        roles = {s["id"]: s["role"] for s in direct["steps"] if s["kind"] == "agent"}
        self.assertEqual(roles, {
            "answer-apply": "implementer", "implement": "implementer", "prove-fix": "implementer", "prove-answer": "implementer",
            "lite-fix": "implementer",
            "escalated-fix": "implementer", "full-fix": "implementer", "lite-review": "reviewer-lite", "lite-rereview": "reviewer-lite",
            "escalated-rereview": "reviewer-lite", "full-rereview": "reviewer-lite",
            "full-review": "reviewer", "escalated": "reviewer"})

    def test_every_builder_and_fix_brief_asks_for_failing_evidence_at_the_cheapest_level(self):
        evidence, keep = brief_evidence.EVIDENCE, brief_evidence.KEEP
        builders = ("direct-implement", "outline-slice")
        fixes = ("direct-fix-lite", "direct-fix-full", "direct-fix-escalated", "verify-fix", "land-ci-fix",
                 "land-sync-fix", "look-fix")
        for name in builders + fixes:
            with self.subTest(name):
                text = (PROCEDURES / f"{name}.md").read_text(encoding="utf-8")
                self.assertIn(evidence, text.splitlines())
        for name in fixes:
            with self.subTest(f"{name} keep"):
                text = (PROCEDURES / f"{name}.md").read_text(encoding="utf-8")
                self.assertIn(keep, text.splitlines())
                self.assertIn("named replacement", keep)
                self.assertIn("Never weaken, skip or disable a check to make it pass.", keep)
                self.assertNotRegex(text, r"(?i)weaken, skip or delete a test or")
        sync = (PROCEDURES / "land-sync-fix.md").read_text(encoding="utf-8")
        self.assertIn("run its named replacement in place of the file that held it", sync)
        for name in ("design-review", "design-rereview"):  # a duplicate with extends none is a finding, not a pass
            with self.subTest(f"{name} rubric"):
                text = (PROCEDURES / f"{name}.md").read_text(encoding="utf-8")
                bullet = next(line for line in text.splitlines() if line.startswith("- a part whose `decided_in`"))
                self.assertIn("a test that costs more than the fault needs", bullet)
        skill = REPO_ROOT / "home/common/agent-skills/skills/design/SKILL.md"
        for path in [*PROCEDURES.glob("*.md"), skill]:
            with self.subTest(path.name):
                self.assertNotIn("higher seams", path.read_text(encoding="utf-8"))
        self.assertTrue(any("cheapest level" in line for line in skill.read_text(encoding="utf-8").splitlines()))

    def test_every_builder_and_fixer_step_renders_the_line_that_no_check_rule_is_changed_to_pass(self):
        rule = brief_evidence.RULE
        # An implementer step that merges, marks a branch stale, runs the tests or drafts a toy builds and fixes nothing.
        other = {"land-sync.md", "land-resolve.md", "land-stale.md", "prove-resolve.md", "restack-resolve.md",
                 "toy-draft.md", "verify-retest.md"}
        steps = [(path.name, step) for path in sorted(PROCEDURES.glob("*.json")) if not path.name.endswith(".reply.json")
                 for step in json.loads(path.read_text(encoding="utf-8")).get("steps", [])
                 if step["kind"] == "agent" and step["role"] == "implementer" and step["prompt"] not in other]
        self.assertGreaterEqual(len(steps), 20)
        for procedure, step in steps:
            with self.subTest(f"{procedure} {step['id']}"):
                text = (PROCEDURES / step["prompt"]).read_text(encoding="utf-8")
                args = [(word, "x") for word in re.findall(r"\{\{([^}]+)\}\}", text)]
                self.assertIn(rule, engine_session.render_prompt(text, args).splitlines())
        for needle in ("cap", "pin", "exception", "allowed list", "line count", "drops out of what a check measures",
                       "blocked", "notes", "acceptance criteria", "owner's answer"):
            with self.subTest(needle):
                self.assertIn(needle, rule)

    def test_the_new_brief_wording_names_no_project_language_or_test_tool(self):
        def named(lines):
            return [line for line in lines if LISTED_NAMES.search(line)]

        sentences = set(brief_evidence.SENTENCES)

        def collect(lines):
            return [line for line in lines if line in sentences or NEW_WORDING.search(line)]

        skill = REPO_ROOT / "home/common/agent-skills/skills/design/SKILL.md"
        for name in BRIEFS:
            with self.subTest(name):
                lines = (PROCEDURES / f"{name}.md").read_text(encoding="utf-8").splitlines()
                self.assertTrue(collect(lines))
                self.assertEqual(named(collect(lines)), [])
        with self.subTest("design skill"):
            lines = [line for line in skill.read_text(encoding="utf-8").splitlines() if NEW_WORDING.search(line)]
            self.assertTrue(lines)
            self.assertEqual(named(lines), [])
        with self.subTest("standards section"):
            path = "STANDARDS-PATH-MARKER"
            section = engine_standards.standards_section([path])
            self.assertIn(path, section)
            self.assertEqual(named(section.replace(path, "").splitlines()), [])
            self.assertEqual(engine_standards.standards_section([]), "")
        with self.subTest("render labels"):
            self.assertEqual(named([label for _, label in outline_record.PLAN_FIELD_LABELS]), [])
        with self.subTest("positive control"):  # a brief line of the new wording that names a tool, collected as a real one is
            planted = "Add the case at the cheapest level, to the existing pytest file."
            lines = (PROCEDURES / "direct-implement.md").read_text(encoding="utf-8").splitlines() + [planted]
            self.assertEqual(named(collect(lines)), [planted])

    def test_the_direct_stops_keep_the_programs_names_and_needs(self):
        self.assertEqual(load(PROCEDURES, "direct")["stops"], {
            "setup": {"need": "owner-decision", "reenter": "preflight", "answerable": False},
            "merged-already": {"need": "nothing", "reenter": "preflight"},
            "claim-lost": {"need": "nothing", "reenter": "preflight"},
            "ineligible": {"need": "owner-decision", "reenter": "preflight", "answerable": False},
            "gone": {"need": "owner-decision", "reenter": "implement", "again": ["implement"]},
            "task": {"need": "owner-decision", "reenter": "implement"},
            "test-passes": {"need": "owner-decision", "reenter": "prove-answer"},
            "prove-unresolved": {"need": "owner-decision", "reenter": "preflight"},
            "direct-review": {"need": "owner-decision", "reenter": "preflight"},
            "direct-fix": {"need": "owner-decision", "reenter": "preflight",
                           "again": ["lite-fix", "escalated-fix", "full-fix"]},
            "answer-failed": {"need": "owner-decision", "reenter": "preflight"},
            "codex-unavailable": {"need": "retry", "reenter": "implemented"},
            "lite-round": {"need": "nothing", "reenter": "lite-mark", "round": "lite-rereview.findings"},
            "escalated-round": {"need": "nothing", "reenter": "escalated-mark",
                                "round": "escalated-rereview.findings"},
            "full-round": {"need": "nothing", "reenter": "full-mark", "round": "full-rereview.findings"}})
        self.assertEqual(load(PROCEDURES, "verify")["stops"], {
            "setup": {"need": "owner-decision", "reenter": "preflight", "answerable": False},
            "merged-already": {"need": "nothing", "reenter": "preflight"},
            "claim-lost": {"need": "nothing", "reenter": "preflight"},
            "verify": {"need": "owner-decision", "reenter": "checks", "answerable": False},
            "verify-unrelated": {"need": "owner-decision", "reenter": "checks", "answerable": False},
            "verify-fix": {"need": "owner-decision", "reenter": "checks", "answerable": False},
            "verify-fix-review": {"need": "owner-decision", "reenter": "checks", "answerable": False},
            "verify-round": {"need": "nothing", "reenter": "round", "round": "round.problems"},
            "verify-recheck": {"need": "nothing", "reenter": "checks", "round": "round.problems"}})

    def test_the_route_prompts_differ_only_by_their_producers(self):
        producers = {"lite": ("lite-review", "lite-independent", "lite-fix"),
                     "escalated": ("escalated", "lite-independent", "escalated-fix"),
                     "full": ("full-review", "full-independent", "full-fix")}
        for kind in ("fix", "rereview"):
            texts = set()
            for route, (review, independent, fix) in producers.items():
                text = (PROCEDURES / f"direct-{kind}-{route}.md").read_text(encoding="utf-8")
                texts.add(text.replace(fix, "FIX").replace(independent, "INDEPENDENT").replace(f"{route}-reprove", "REPROVE")
                          .replace(f"{route}-brief", "BRIEF")
                          .replace(review, "REVIEW"))
            self.assertEqual(len(texts), 1, kind)

    def test_every_re_review_prompt_matches_a_brought_back_defect_against_every_earlier_finding_not_the_last_round(self):
        for route in ("lite", "escalated", "full"):
            text = (PROCEDURES / f"direct-rereview-{route}.md").read_text(encoding="utf-8")
            with self.subTest(route=route):
                self.assertIn("A defect the fix brought back from any earlier round, or from the three sources above, "
                              "is not new even when its round is not the last: it names in restates the earlier "
                              "finding it is.", text)
                self.assertIn("a defect that is none of the earlier findings leaves restates out", text)
                self.assertNotIn("a new defect leaves restates out", text)
                self.assertLess(len(text.encode("utf-8")), 8192)

    def test_every_re_review_prompt_carries_the_sentence_that_other_criteria_are_graded_never_findings(self):
        sentence = ("A code criterion that is not met, or has no evidence, is an Important finding; "
                    "criteria of other kinds are graded (give what you observed), never findings.")
        self.assertIn(sentence, (PROCEDURES / "direct-review.md").read_text(encoding="utf-8"))
        for name in ("direct-rereview-full.md", "direct-rereview-lite.md", "direct-rereview-escalated.md"):
            with self.subTest(name=name):
                self.assertIn(sentence, (PROCEDURES / name).read_text(encoding="utf-8"))

    def test_every_fix_and_re_review_prompt_leaves_the_findings_the_engine_dropped_alone(self):
        fix = ("A finding that names only criteria of other kinds than code (evidence, human or note) in its "
               "restates or summary is dropped by the engine: leave it alone, neither fixing nor declining it.")
        rereview = ("A finding of the review that names only criteria of other kinds than code (evidence, human "
                    "or note) in its restates or summary was dropped by the engine: do not report it again.")
        for route in ("full", "lite", "escalated"):
            for name, sentence in ((f"direct-fix-{route}.md", fix), (f"direct-rereview-{route}.md", rereview)):
                with self.subTest(name=name):
                    self.assertIn(sentence, (PROCEDURES / name).read_text(encoding="utf-8"))

    def test_a_re_review_finding_naming_only_an_evidence_criterion_settles_clean_and_rides_on_its_transition(self):
        evidence = {"id": "AC2", "text": "t", "kind": "evidence", "result": "r"}
        implemented = {**IMPLEMENTED, "acceptance": [*IMPLEMENTED["acceptance"], evidence]}
        fix = {"status": "done", "start_head": SHA, "commit": "b" * 40, "notes": "n", "tests": [], "declines": []}
        finding = {**NAMED[0], "summary": "AC2 has no evidence", "kind": "other", "restates": "AC2"}
        events = (preflighted(PREFLIGHT) + reported("implement", "done", implemented)
                  + reported("prove", "unmeasured", UNMEASURED)
                  + lite_round(lite_review("findings", NAMED)) + fixed_by(fix)
                  + repushed()
                  + reported("lite-rereview", "findings", {"verdict": "findings", "findings": [finding]}))

        replay = replayed(events)

        self.assertIsInstance(replay.action, engine_core.Done)
        self.assertIn(engine_core.Transition("lite-settled", "clean", "done"), replay.transitions)
        settled = [t for t in replay.transitions if t.step == "lite-settled"][0]
        self.assertEqual(settled.dropped, ({"finding": "lite-rereview:1", "criteria": ["AC2"]},))

    def test_every_step_whose_grader_drops_findings_reads_the_acceptance(self):
        steps = [s for s in load(PROCEDURES, "direct")["steps"]
                 if s["kind"] == "decide" and GRADERS[s["grader"]].drops is dropped]
        self.assertEqual({s["id"] for s in steps}, {"lite-tally", "escalated-tally", "full-tally",
                                                    "lite-settled", "escalated-settled", "full-settled"})
        for one in steps:
            with self.subTest(step=one["id"]):
                self.assertIn("implement.acceptance", one["in"])

    def test_every_settled_step_reads_the_earlier_findings_its_re_review_may_restate(self):
        direct = load(PROCEDURES, "direct")
        for route in ("lite", "escalated", "full"):
            settled, rereview = step(direct, f"{route}-settled"), step(direct, f"{route}-rereview")
            restatable = [p for p in rereview["in"] if p.endswith(".findings")]
            with self.subTest(route=route):
                self.assertEqual(len(restatable), 2)
                for path in restatable:
                    self.assertIn(path, settled["in"])
                self.assertEqual(settled["in"][0], f"{route}-rereview.verdict")

    def test_a_re_review_holding_new_findings_twice_is_fixed_again_and_a_clean_one_lands(self):
        events = (to_the_lite_group() + lite_round(lite_review("findings", [F]))
                  + fixed_by(fix(1)) + rereview([G]))
        first = replayed(events)
        self.assertEqual(first.action, Stop("lite-round", "nothing", "lite-mark"))
        self.assertIn(("lite-settled", "findings"), [(t.step, t.outcome) for t in first.transitions])

        events += [{"type": "continued", "step": "lite-mark", "visit": 1}]
        one = [{"round": 1, "findings": [G]}]
        self.assertEqual((type(replayed(events, rounds=one).action), replayed(events, rounds=one).action.step),
                         (engine_core.RunCommand, "lite-mark"))
        events += reported("lite-mark", "read", MARKED)
        second = replayed(events, rounds=one)
        self.assertEqual((type(second.action), second.action.step), (engine_core.StartSession, "lite-fix"))
        self.assertIn(("run.rounds", one), second.action.args)

        events += reported("lite-fix", "done", fix(2)) + rereview([H])
        again = replayed(events, rounds=one)
        self.assertEqual(again.action, Stop("lite-round", "nothing", "lite-mark"))
        self.assertEqual([t.outcome for t in again.transitions if t.step == "lite-settled"][-1], "findings")

        visit = engine_core.result_visits(load(PROCEDURES, "direct"), {**SHIPPED_INPUTS, "rounds": one,
                                                                       "answers": []}, events)["lite-mark"]
        events += [{"type": "continued", "step": "lite-mark", "visit": visit}] + reported("lite-mark", "read", MARKED)
        both = one + [{"round": 2, "findings": [H]}]
        third = replayed(events, rounds=both)
        self.assertEqual((type(third.action), third.action.step), (engine_core.StartSession, "lite-fix"))
        self.assertIn(("run.rounds", both), third.action.args)

        events += reported("lite-fix", "done", fix(3)) + repushed() + reported(
            "lite-rereview", "pass", {"verdict": "pass", "findings": []})
        landed = replayed(events, rounds=both)
        self.assertIsInstance(landed.action, engine_core.Done)
        self.assertIn(("lite-settled", "clean"), [(t.step, t.outcome) for t in landed.transitions])

    def test_a_re_review_restating_a_fixed_finding_stops_direct_review_naming_it(self):
        start = (to_the_lite_group() + lite_round(lite_review("findings", [F]))
                 + fixed_by(fix(1)))
        one = [{"round": 1, "findings": [G]}]
        cases = {
            "original": (start + rereview([dict(F, restates="lite-review:1")]), [], "lite-review:1", F),
            "round": (start + rereview([G]) + [{"type": "continued", "step": "lite-mark", "visit": 1}]
                      + fixed_by(fix(2)) + rereview([dict(G, restates="round-1:1")]),
                      one, "round-1:1", G)}
        for name, (events, rounds, ref, finding) in cases.items():
            with self.subTest(name):
                replay = replayed(events, rounds=rounds)
                self.assertEqual((type(replay.action), replay.action.name), (Stop, "direct-review"))
                settled = [t for t in replay.transitions if t.step == "lite-settled"][-1]
                self.assertEqual(settled.named, ({"finding": "lite-rereview:1", "restates": ref,
                                                  "file": finding["file"], "summary": finding["summary"]},))
        with self.subTest("forward reference before its round"):
            replay = replayed(start + rereview([dict(G, restates="round-1:1")]))
            self.assertEqual(replay.action, Stop("lite-round", "nothing", "lite-mark"))

    def test_a_decision_never_sees_a_round_its_own_continue_had_not_recorded_yet(self):
        evidence = {"id": "AC2", "text": "t", "kind": "evidence", "result": "r"}
        implemented = {**IMPLEMENTED, "acceptance": [*IMPLEMENTED["acceptance"], evidence]}
        plain = dict(NAMED[0], summary="AC2 has no evidence")
        code = dict(G, restates="round-1:1")  # a reference to a round that is not recorded when it is graded
        events = (preflighted(PREFLIGHT) + reported("implement", "done", implemented)
                  + reported("prove", "unmeasured", UNMEASURED)
                  + lite_round(lite_review("findings", NAMED)) + fixed_by(fix(1))
                  + rereview([plain, code]) + [{"type": "continued", "step": "lite-mark", "visit": 1}]
                  + reported("lite-mark", "read", MARKED))
        recorded = {"round": 1, "findings": [plain, code], "from": 1, "until": None}

        replay = replayed(events, rounds=[recorded])

        self.assertEqual((type(replay.action), replay.action.step), (engine_core.StartSession, "lite-fix"))
        self.assertIn(("run.rounds", [{"round": 1, "findings": [plain, code]}]), replay.action.args)
        self.assertEqual(replayed(events[:-3], rounds=[recorded]).action, Stop("lite-round", "nothing", "lite-mark"))

    def test_every_route_loops_through_its_own_round_stop(self):
        for name in ("direct", "outline-build"):
            doc = load(PROCEDURES, name)
            for route in ("lite", "escalated", "full"):
                with self.subTest(procedure=name, route=route):
                    self.assertEqual(doc["stops"][f"{route}-round"], {
                        "need": "nothing", "reenter": f"{route}-mark", "round": f"{route}-rereview.findings"})
                    settled = step(doc, f"{route}-settled")
                    self.assertEqual(settled["grader"], "direct-round-settled")
                    self.assertEqual((settled["on"]["findings"], settled["on"]["restated"]),
                                     (f"{route}-round", "direct-review"))
                    self.assertIn("rounds", doc["inputs"])
                    for kind in ("fix", "rereview", "settled"):
                        self.assertIn("run.rounds", step(doc, f"{route}-{kind}")["in"])

    def test_every_fix_and_re_review_step_reads_the_answers_and_shows_them(self):
        answers = [{"stop": "direct-review", "text": "ANSWER-TEXT",
                    "named": [{"finding": "lite-rereview:1", "restates": "round-1:1", "file": "a.py:1",
                               "summary": "NAMED-SUMMARY"}]}]
        for name in ("direct", "outline-build"):
            doc = load(PROCEDURES, name)
            self.assertIn("answers", doc["inputs"])
            for one in doc["steps"]:
                if not re.fullmatch(r"(lite|escalated|full)-(fix|rereview)", one["id"]):
                    continue
                with self.subTest(procedure=name, step=one["id"]):
                    self.assertIn("run.answers", one["in"])
                    text = engine_session.render_prompt(
                        (PROCEDURES / one["prompt"]).read_text(encoding="utf-8"),
                        tuple((path, answers if path == "run.answers" else f"<{path}>") for path in one["in"]))
                    self.assertIn("ANSWER-TEXT", text)
                    self.assertIn("NAMED-SUMMARY", text)
                    self.assertLess(len(text.encode("utf-8")), 8192)

    def test_a_direct_copy_saved_before_rounds_still_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "procedures"
            shutil.copytree(PROCEDURES, copy)
            for name in ("direct", "outline-build"):
                doc = load(copy, name)
                doc["inputs"] = [i for i in doc["inputs"] if i not in ("rounds", "answers")]
                for route in ("lite", "escalated", "full"):
                    doc["stops"].pop(f"{route}-round")
                    for one in doc["steps"]:
                        one["in"] = [p for p in one.get("in", []) if p not in ("run.rounds", "run.answers")]
                    settled = step(doc, f"{route}-settled")
                    settled["grader"] = "direct-settled"
                    settled["on"] = {"clean": "done", "findings": "direct-review",
                                     "unusable": f"{route}-rereview", "exhausted": "direct-review"}
                save(copy, name, doc)
            for prompt in copy.glob("direct-*-*.md"):
                prompt.write_text(prompt.read_text(encoding="utf-8").replace("{{run.rounds}}", "the rounds")
                                  .replace("{{run.answers}}", "the answers"), encoding="utf-8")
            result, breaches = procedure_check.verdict(copy, ())
            self.assertEqual(result.refusals, ())
            self.assertEqual(breaches, ())

    def test_a_blocked_group_reaches_its_tally(self):
        direct = load(PROCEDURES, "direct")
        for route in ("lite", "full"):
            on = step(direct, f"{route}-group")["on"]
            self.assertEqual((on["pass"], on["blocked"], on["exhausted"]),
                             (f"{route}-tally", f"{route}-tally", "direct-review"))

    def test_an_unusable_review_is_asked_once_more_without_the_independent_review(self):
        events = to_the_lite_group() + lite_round(lite_review("pass", UNNAMED["findings"]))
        again = replayed(events)
        self.assertIsInstance(again.action, RunGroup)
        self.assertEqual((again.action.step, tuple(m.step for m in again.action.members)),
                         ("lite-group", ("lite-review",)))
        self.assertIn(("lite-tally", "unusable"), [(t.step, t.outcome) for t in again.transitions])
        second = replayed(events + lite_round(lite_review("pass", UNNAMED["findings"]), independent=False))
        self.assertIsInstance(second.action, Stop)
        self.assertEqual(second.action.name, "direct-review")
        usable = replayed(events + lite_round(lite_review("pass", []), independent=False))
        self.assertIsInstance(usable.action, engine_core.Done)

    def test_an_unfillable_brief_or_a_check_that_could_not_run_stops_direct_fix_before_the_re_review(self):
        for outcome in ("unfillable", "error", "refused"):
            with self.subTest(outcome=outcome):
                replay = replayed(to_the_lite_group() + lite_round(lite_review("findings", NAMED))
                                  + fixed_by(fix(1)) + proved_again()
                                  + reported("lite-brief", outcome, {"verdict": outcome}))

                transitions = [(t.step, t.outcome) for t in replay.transitions]
                self.assertEqual(replay.action, Stop("direct-fix", "owner-decision", "preflight"))
                self.assertIn(("lite-brief", outcome), transitions)
                self.assertNotIn("lite-rereview", {step for step, _ in transitions})

    def test_a_filled_or_empty_brief_goes_on_to_the_re_review(self):
        for outcome in ("filled", "empty"):
            with self.subTest(outcome=outcome):
                replay = replayed(to_the_lite_group() + lite_round(lite_review("findings", NAMED))
                                  + fixed_by(fix(1)) + proved_again()
                                  + reported("lite-brief", outcome, {"verdict": outcome, "diff": "git diff a..b"}))

                self.assertEqual((type(replay.action), replay.action.step), (engine_core.StartSession, "lite-rereview"))

    def test_every_route_records_the_head_before_its_fix_and_checks_its_brief_last_before_the_re_review(self):
        for name in ("direct", "outline-build"):
            steps = {s["id"]: s for s in load(PROCEDURES, name)["steps"]}
            for route in ("lite", "escalated", "full"):
                with self.subTest(procedure=name, route=route):
                    self.assertEqual(steps[f"{route}-tally"]["on"]["findings"], f"{route}-mark")
                    self.assertEqual(load(PROCEDURES, name)["stops"][f"{route}-round"]["reenter"], f"{route}-mark")
                    self.assertEqual(steps[f"{route}-mark"], {
                        "id": f"{route}-mark", "stage": "final review", "kind": "command", "command": "issue-setup",
                        "subcommand": "branch-head", "holds": "run",
                        "in": ["preflight.worktree_path", "preflight.branch"],
                        "on": {"read": f"{route}-fix", "error": "direct-fix", "refused": "direct-fix",
                               "exhausted": "prove-unresolved"}})
                    self.assertEqual(steps[f"{route}-fixed"]["in"], [f"{route}-fix.status"])
                    self.assertEqual(steps[f"{route}-fixed"]["on"]["done"], f"{route}-repush")
                    self.assertEqual(steps[f"{route}-reprove"]["on"]["unmeasured"], f"{route}-brief")
                    self.assertEqual(steps[f"{route}-reprove"]["on"]["passing"], f"{route}-reprove-gate")
                    self.assertEqual(steps[f"{route}-reprove-gate"]["grader"], "prove-gate")
                    self.assertEqual(steps[f"{route}-reprove-gate"]["in"],
                                     [path.replace("prove.", f"{route}-reprove.") for path in steps["prove-gate"]["in"] if path != "prove.test_only"])
                    self.assertEqual(steps[f"{route}-brief"], {
                        "id": f"{route}-brief", "stage": "final review", "kind": "command", "command": "issue-setup",
                        "subcommand": "rereview-brief", "holds": "run",
                        "in": ["preflight.worktree_path", "preflight.branch", f"{route}-mark.began_from",
                               f"{route}-fix.start_head", f"{route}-fix.commit", f"{route}-fix.notes",
                               f"{'full' if route == 'full' else 'lite'}-checks.head"],
                        "on": {"filled": f"{route}-rereview", "empty": f"{route}-rereview", "unfillable": "direct-fix",
                               "error": "direct-fix", "refused": "direct-fix"}})
                    entering = {s["id"] for s in steps.values()
                                if f"{route}-rereview" in s.get("on", {}).values()}
                    self.assertEqual(entering, {f"{route}-brief", f"{route}-settled"})
                    reads = steps[f"{route}-rereview"]["in"]
                    self.assertIn(f"{route}-brief.diff", reads)
                    self.assertFalse({f"{route}-fix.start_head", f"{route}-fix.commit"} & set(reads))
                    prompt = (PROCEDURES / f"direct-rereview-{route}.md").read_text(encoding="utf-8")
                    self.assertIn("{{" + route + "-brief.diff}}", prompt)
                    self.assertNotIn("{{" + route + "-fix.start_head}}", prompt)

    def test_an_unusable_escalated_or_re_review_reply_is_asked_once_more(self):
        unnamed = UNNAMED["findings"]
        escalate = {**lite_review("pass", []), "escalate": True}
        fix = {"status": "done", "start_head": SHA, "commit": "b" * 40, "notes": "n", "tests": [], "declines": []}
        unusable = lite_review("pass", unnamed)
        routes = {
            "escalated": to_the_lite_group() + lite_round(escalate) + reported("escalated", "pass", unusable),
            "lite-rereview": to_the_lite_group() + lite_round(lite_review("findings", NAMED))
            + fixed_by(fix) + repushed()
            + reported("lite-rereview", "pass", unusable),
        }
        for name, events in routes.items():
            with self.subTest(name=name):
                again = replayed(events)
                self.assertEqual((type(again.action), again.action.step), (engine_core.StartSession, name))
                self.assertEqual(again.action.visit, 2)
                usable = replayed(events + reported(name, "pass", lite_review("pass", [])))
                self.assertIsInstance(usable.action, engine_core.Done)
                twice = replayed(events + reported(name, "pass", unusable))
                self.assertEqual((type(twice.action), twice.action.name), (Stop, "direct-review"))

    def test_a_completed_fix_reply_with_no_commit_reaches_the_brief_check_which_names_it(self):
        fix = {"status": "done", "start_head": SHA, "commit": "", "notes": "n", "tests": [], "declines": []}
        events = to_the_lite_group() + lite_round(lite_review("findings", NAMED)) + fixed_by(fix)

        done = replayed(events)

        self.assertEqual((type(done.action), done.action.step), (engine_core.RunCall, "lite-repush"))
        self.assertIn(("lite-fixed", "done"), [(t.step, t.outcome) for t in done.transitions])
        stopped = replayed(events + proved_again() + reported("lite-brief", "unfillable", {"verdict": "unfillable"}))
        self.assertEqual(stopped.action, Stop("direct-fix", "owner-decision", "preflight"))

    def test_a_blocked_fix_stops_direct_fix_before_any_brief_check(self):
        fix = {"status": "blocked", "start_head": SHA, "commit": "", "notes": "n", "tests": [], "declines": []}
        blocked = replayed(to_the_lite_group() + lite_round(lite_review("findings", NAMED))
                           + reported("lite-mark", "read", MARKED) + reported("lite-fix", "blocked", fix))

        self.assertEqual(blocked.action, Stop("direct-fix", "owner-decision", "preflight"))
        steps = [(t.step, t.outcome) for t in blocked.transitions]
        self.assertIn(("lite-fixed", "not-done"), steps)
        self.assertNotIn("lite-brief", [name for name, _ in steps])


EDITED_TEST = "checks/check_farewell.py"
# what fail-proof reports for a build whose tests all fail without the change: it carries `named`, empty
PROVED_BUILD = {"verdict": "proved", "measured": True, "reason": "", "passing": [], "named": [], "test_only": False,
                "tests": [{"name": EDITED_TEST, "passes_with_change": True, "fails_without_change": True, "seconds": 0.5}]}
# what a re-prove of the fixed head reports when the lite fix edited a documented test and it passes again
REPROVE_NAMING = {"verdict": "passing", "measured": True, "reason": "", "passing": [EDITED_TEST], "test_only": False,
                  "named": [{"finding": EDITED_TEST, "restates": "a test that passes without the change"}],
                  "tests": [{"name": EDITED_TEST, "passes_with_change": True, "fails_without_change": False, "seconds": 0.5}]}
DOCUMENTING_ANSWER = {"status": "done", "start_head": SHA, "commit": SHA, "notes": "n", "tests": [],
                      "documents": [{"test": EDITED_TEST, "behaviour": "farewell() already said goodbye"}]}
# what the proof after that answer reports: the test still passes without the change and carries what the answer documented
PROVED_DOCUMENTED = {"verdict": "proved", "measured": True, "reason": "", "passing": [], "named": [], "tests": [
    {"name": EDITED_TEST, "passes_with_change": True, "fails_without_change": False, "seconds": 0.5,
     "documents": DOCUMENTING_ANSWER["documents"][0]["behaviour"]}]}
FOUND = {"severity": "important", "file": "a.py:1", "failing_input": "f('')", "summary": "s", "kind": "other"}


class ReproveNamingTest(unittest.TestCase):
    def walk(self, procedure: str, stopped: str | None, *later: list[dict]) -> engine_core.Replay:
        """`procedure` replayed from its start to the implementer's reply, as a run continued from `stopped`, then over `later`."""
        if procedure == "direct":
            inputs = {**SHIPPED_INPUTS, "rounds": [], "answers": [], "stopped": stopped}
            events = preflighted(PREFLIGHT) + reported("implement", "done", IMPLEMENTED)
        else:
            inputs = {**BUILD_INPUTS, "stopped": stopped}
            events = to_the_implement() + reported("implement", "built", BUILT_SLICE)
        return engine_core.replay(load(PROCEDURES, procedure), inputs, events + [e for one in later for e in one])

    def test_a_reprove_naming_an_edited_documented_test_reaches_prove_gate_and_one_documenting_answer_goes_on_to_review(self):
        for procedure in ("direct", "outline-build"):
            to_the_reprove = (reported("prove", "proved", PROVED_BUILD), lite_round(lite_review("findings", [FOUND])),
                              fixed_by(fix(1)), called("lite-repush"), reported("lite-reprove", "passing", REPROVE_NAMING))
            with self.subTest(procedure=procedure, walk="first"):
                stopped = self.walk(procedure, None, *to_the_reprove)
                self.assertEqual(stopped.action, Stop("test-passes", "owner-decision", "prove-answer"))
                self.assertEqual([(t.step, t.outcome) for t in stopped.transitions][-2:],
                                 [("lite-reprove", "passing"), ("lite-reprove-gate", "stop")])
                self.assertEqual(stopped.transitions[-1].named, tuple(REPROVE_NAMING["named"]))
            with self.subTest(procedure=procedure, walk="continued"):
                continued = self.walk(
                    procedure, "test-passes", *to_the_reprove, reported("prove-answer", "done", DOCUMENTING_ANSWER),
                    reported("prove", "proved", PROVED_DOCUMENTED), called("lite-publish"))
                self.assertEqual([(t.step, t.outcome) for t in continued.transitions][-6:],
                                 [("lite-reprove", "passing"), ("lite-reprove-gate", "answer"), ("prove-answer", "done"),
                                  ("prove", "proved"), ("implemented", "lite"), ("lite-publish", "done")])
                reads = {path: value for member in continued.action.members for path, value in member.args}
                self.assertEqual(continued.action.step, "lite-group")
                self.assertEqual(reads["prove.tests"], PROVED_DOCUMENTED["tests"])

    def test_a_test_only_passing_proof_goes_on_through_prove_answer_without_a_stop_and_any_other_passing_proof_stops(self):
        # fail-proof's report of a change touching only test files: its test passes without the change, nothing being removed
        passing = {**REPROVE_NAMING, "test_only": True}
        for procedure in ("direct", "outline-build"):
            with self.subTest(procedure=procedure, test_only=True):
                asked = self.walk(procedure, None, reported("prove", "passing", passing))
                self.assertEqual((type(asked.action), asked.action.step), (engine_core.StartSession, "prove-answer"))
                self.assertEqual([(t.step, t.outcome) for t in asked.transitions][-2:], [("prove", "passing"), ("prove-gate", "answer")])
                documented = self.walk(procedure, None, reported("prove", "passing", passing),
                                       reported("prove-answer", "done", DOCUMENTING_ANSWER),
                                       reported("prove", "proved", {**PROVED_DOCUMENTED, "test_only": True}))
                self.assertNotIsInstance(documented.action, Stop)
                self.assertEqual([(t.step, t.outcome) for t in documented.transitions][-3:],
                                 [("prove-answer", "done"), ("prove", "proved"), ("implemented", "lite")])
            with self.subTest(procedure=procedure, test_only=False):
                stopped = self.walk(procedure, None, reported("prove", "passing", {**passing, "test_only": False}))
                self.assertEqual(stopped.action, Stop("test-passes", "owner-decision", "prove-answer"))
                self.assertEqual([(t.step, t.outcome) for t in stopped.transitions][-2:], [("prove", "passing"), ("prove-gate", "stop")])

    def test_a_review_fix_adding_a_passing_test_to_a_test_only_change_already_answered_gets_its_own_answer_and_goes_on(self):
        second = "checks/check_goodbye.py"
        answered = {**DOCUMENTING_ANSWER, "documents": [{"test": second, "behaviour": "goodbye() already said farewell"}]}
        reproved = {**PROVED_DOCUMENTED, "tests": [{**PROVED_DOCUMENTED["tests"][0], "name": second, "documents": "g"}]}
        for procedure in ("direct", "outline-build"):
            with self.subTest(procedure=procedure):
                replay = self.walk(
                    procedure, "test-passes", reported("prove", "passing", {**REPROVE_NAMING, "test_only": True}),
                    reported("prove-answer", "done", DOCUMENTING_ANSWER),
                    reported("prove", "proved", {**PROVED_DOCUMENTED, "test_only": True}),
                    lite_round(lite_review("findings", [FOUND])), fixed_by(fix(1)), called("lite-repush"),
                    reported("lite-reprove", "passing", {**REPROVE_NAMING, "test_only": True, "passing": [second]}),
                    reported("prove-answer", "done", answered), reported("prove", "proved", reproved), called("lite-publish"))
                self.assertEqual([(t.step, t.outcome) for t in replay.transitions][-6:],
                                 [("lite-reprove", "passing"), ("lite-reprove-gate", "answer"), ("prove-answer", "done"),
                                  ("prove", "proved"), ("implemented", "lite"), ("lite-publish", "done")])

    def test_a_review_answer_after_an_unmeasured_first_proof_reads_the_flag_the_real_proof_reports(self):
        # the proof the project without a tests declaration really reports: it must carry what `prove-answer` reads
        unmeasured = fail_proof.unmeasured("no tests declaration")
        for procedure in ("direct", "outline-build"):
            with self.subTest(procedure=procedure):
                asked = self.walk(procedure, "test-passes", reported("prove", "unmeasured", unmeasured),
                                  lite_round(lite_review("findings", [FOUND])), fixed_by(fix(1)), called("lite-repush"),
                                  reported("lite-reprove", "passing", REPROVE_NAMING))
                self.assertEqual((type(asked.action), asked.action.step), (engine_core.StartSession, "prove-answer"))
                self.assertIs(dict(asked.action.args)["prove.test_only"], False)


class VerifyProcedureTest(unittest.TestCase):
    def test_a_fix_range_that_could_not_be_read_still_reaches_the_full_review_and_narrows_the_rerun_to_the_failed_checks(self):
        results = [{"id": "lint", "status": "pass"}, {"id": "test", "status": "fail", "named": ["a.json"]}]
        round_read = {"head": SHA, "clean": True, "results": results, "start_head": "", "guards": [], "digest": "d",
                      "problems": [{"id": "test", "status": "fail", "summary": "s", "reran": False}]}
        fix = {"status": "done", "start_head": SHA, "commit": "b" * 40, "notes": "n", "tests": ["t"],
               "outside_diff": [], "unrelated": {"test": "", "evidence": ""}}
        unread = {"start_head": SHA, "commit": "b" * 40, "whitespace_only": False, "changed_paths": [], "notes": "n",
                  "outside_diff": []}
        events = (reported("preflight", "clear", PREFLIGHT) + reported("early", "none", {"verdict": "none"})
                  + reported("checks", "failed", round_read)
                  + reported("round", "fix", round_read) + reported("fix", "done", fix)
                  + reported("ws-check", "unread", unread))

        review = engine_core.replay(load(PROCEDURES, "verify"), SHIPPED_INPUTS, events)

        self.assertEqual((type(review.action), review.action.step), (engine_core.StartSession, "fix-review"))
        passed = {"verdict": "pass", "findings": [], "whitespace_insignificant": True, "whitespace_evidence": "e"}
        narrowed = engine_core.replay(load(PROCEDURES, "verify"), SHIPPED_INPUTS,
                                      events + reported("fix-review", "pass", passed))
        self.assertIn(("narrowing", "rerun-failed-only"), [(t.step, t.outcome) for t in narrowed.transitions])
        self.assertEqual((type(narrowed.action), narrowed.action.step, narrowed.action.command),
                         (engine_core.RunCommand, "rerun", "verified-tree"))
        self.assertIn("b" * 40, [value for _, value in narrowed.action.args])

    def test_no_shipped_procedure_reaches_the_mechanical_fix_lint(self):
        steps = [(path.name, step) for path in sorted(PROCEDURES.glob("*.json"))
                 for step in json.loads(path.read_text("utf-8")).get("steps", [])]
        self.assertTrue(steps)
        self.assertEqual([(name, step["id"]) for name, step in steps if step.get("command") == "mechanical-fix"], [])
        self.assertEqual([(name, step["id"]) for name, step in steps if "mechanical" in step.get("on", {})], [])
        verdicts = json.loads((REPO_ROOT / "python/agent_tools/delivery/command_verdicts.json").read_text("utf-8"))
        self.assertNotIn("mechanical-fix", verdicts)
        self.assertNotIn("mechanical", verdicts["landing"]["subcommands"]["fixed"])
        self.assertNotIn("mechanical", verdicts["verify-rounds"]["subcommands"]["fix-range"])


REVIEWERS_RUN_NO_SUITES = ("Read the diff, the named tests and the evidence the implementer gave; do not run test "
                           "suites or the project's checks, which verify runs; run one named test only when a "
                           "finding depends on it.")
# Reviewer steps that grade a hold, a regrade, a setup check or a toy fixture, not a change: out of this rule's scope.
OTHER_REVIEWS = ("close-measures.md", "hold-draft.md", "hold-regrade.md", "toy-review.md", "toy-review-lite.md")


def review_prompts() -> list[str]:
    used = {s["prompt"] for path in PROCEDURES.glob("*.json") for s in json.loads(path.read_text("utf-8")).get("steps", [])
            if s.get("kind") == "agent" and str(s.get("role", "")).startswith("reviewer")}
    return sorted(used - set(OTHER_REVIEWS))


class ReviewPromptTest(unittest.TestCase):
    def test_the_review_prompts_are_the_ones_the_engine_review_steps_run(self):
        self.assertEqual(len(review_prompts()), 16)
        self.assertIn("land-answer-review.md", review_prompts())
        self.assertIn("design-review.md", review_prompts())

    def test_every_review_prompt_leaves_the_suites_to_verify(self):
        for name in review_prompts():
            with self.subTest(name):
                text = " ".join((PROCEDURES / name).read_text(encoding="utf-8").split())
                self.assertIn(REVIEWERS_RUN_NO_SUITES, text)

    def test_the_proof_prompts_tell_automatic_documentation_from_the_implementers_behaviour(self):
        for name in ("direct-review", "direct-review-lite", "direct-rereview-lite", "direct-rereview-full",
                     "direct-rereview-escalated"):
            with self.subTest(name):
                text = " ".join((PROCEDURES / f"{name}.md").read_text(encoding="utf-8").split())
                self.assertNotIn("and the implementer documented it as covering that existing behaviour", text)
                self.assertIn("recorded automatically", text)
                self.assertIn("the implementer gave", text)

    def test_the_sentence_names_the_one_test_exception(self):
        self.assertIn("run one named test only when a finding depends on it", REVIEWERS_RUN_NO_SUITES)

    def test_a_review_before_the_build_reads_proposed_tests_as_proposals(self):
        for name in ("plan-review", "plan-rereview", "design-review", "design-rereview"):
            with self.subTest(name):
                text = " ".join((PROCEDURES / f"{name}.md").read_text(encoding="utf-8").split())
                self.assertIn("Before the build there is no diff, no implementer evidence and no test run: "
                              "read a test the plan or outline proposes as a proposal", text)
                self.assertLess(text.index("Before the build"), text.index(REVIEWERS_RUN_NO_SUITES))

    def test_the_ci_fix_reviewer_may_run_its_one_named_test_in_the_worktree(self):
        text = " ".join((PROCEDURES / "land-ci-review.md").read_text(encoding="utf-8").split())
        self.assertIn("the one named test the last paragraph allows runs in that worktree", text)

    def test_a_change_reviewer_is_given_the_tests_the_implementer_named(self):
        for path in ("direct.json", "outline-build.json"):
            steps = {s["id"]: s for s in load(PROCEDURES, path[:-5])["steps"]}
            for name in ("lite-review", "full-review", "escalated"):
                with self.subTest(f"{path} {name}"):
                    step = steps[name]
                    self.assertIn("implement.tests", step["in"])
                    text = engine_session.render_prompt(
                        (PROCEDURES / step["prompt"]).read_text(encoding="utf-8"),
                        tuple((p, "NAMED-TESTS" if p == "implement.tests" else f"<{p}>") for p in step["in"]))
                    self.assertIn("NAMED-TESTS", text)


if __name__ == "__main__":
    unittest.main()
