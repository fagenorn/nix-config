"""An issue that no longer applies is answered by the first working agent, never by a session of setup.

The engine reply rule `nonblank` (`procedure_check`, `engine_session.reading_problem`) makes an answer whose evidence is
blank an answer the engine cannot use: asked once more on the same session, then the step's `no-reply`.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
import unittest
from unittest import mock

from agent_tools.delivery import engine_commands, engine_core, engine_shell
from tests.engine_step_coverage import StepCoverage
from tests.guard_policy_world import REPO_ROOT
from tests.engine_route_walk import BRANCH, PREFLIGHT, preflighted, reported
from tests.test_engine_check import PROCEDURES, SHIPPED_INPUTS, load
from tests.test_engine_deliver_on_dotnet import EngineProject, step
from tests.test_engine_session import (
    after, agent_step, canned_result, copy_roles, install_answers, install_stub, write_procedures,
)

TIER = "integration"

GONE = ("default", "deliver", "direct", "outline")
STEPS = StepCoverage(PROCEDURES, GONE, only=tuple(f"{name}.gone-note" for name in GONE))


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], FirstAgentGoneTest)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], FirstAgentGoneTest)

GONE_REPLY = {"type": "object",
              "properties": {"status": {"enum": ["done-work", "no-longer-applies"]},
                             "obsolete_facts": {"type": "string"}},
              "required": ["status", "obsolete_facts"],
              "additionalProperties": False}


class BlankEvidenceTest(unittest.TestCase):
    def test_a_no_longer_applies_answer_with_blank_facts_is_asked_once_more_then_ends_no_reply_and_posts_no_note(self):
        project = EngineProject(self)
        project.env.pop("CLAUDE_ACCOUNT", None)
        copy_roles(project, "implementer")
        blank = canned_result(structured_output={"status": "no-longer-applies", "obsolete_facts": "  "})
        log = install_stub(project, blank, resumed=blank)
        first = agent_step("draft", "implementer",
                           {"done-work": "done", "no-longer-applies": "gone-note"},
                           nonblank={"no-longer-applies": ["obsolete_facts"]})
        procedures = write_procedures(
            project, [first, step("gone-note", "standin-record", "done")],
            files={"draft.md": "Draft issue {{run.issue}}.\n", "draft.reply.json": json.dumps(GONE_REPLY)})
        with project.inside():
            code, line = engine_shell.deliver(2478, procedures)
        self.assertEqual((code, line["end"]), (engine_shell.EXIT_STOP, "step-failed"))
        launches = [json.loads(text) for text in log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(launches), 2)
        self.assertEqual(after(launches[1]["argv"], "--resume"), after(launches[0]["argv"], "--session-id"))
        (run,) = project.runs()
        events = project.events(run)
        (graded,) = [e for e in events if e["event"] == "outcome_graded"]
        self.assertEqual((graded["step"], graded["outcome"]), ("draft", "no-reply"))
        self.assertEqual(json.loads((run / "results/draft.1.json").read_text(encoding="utf-8")), {})
        self.assertNotIn("gone-note", {e.get("step") for e in events})

    def test_an_outcome_its_refuse_rule_names_with_a_set_input_is_asked_once_more_then_ends_no_reply(self):
        gone = canned_result(structured_output={"status": "no-longer-applies", "obsolete_facts": "already fixed"})
        for refuse, ends, graded_outcome in (({"no-longer-applies": ["run.issue"]}, "step-failed", "no-reply"),
                                             (None, "done", "no-longer-applies")):
            with self.subTest(refuse=refuse):
                project = EngineProject(self)
                project.env.pop("CLAUDE_ACCOUNT", None)
                copy_roles(project, "implementer")
                log = install_stub(project, gone, resumed=gone)
                members = {"refuse": refuse} if refuse else {}
                first = agent_step("draft", "implementer", {"done-work": "done", "no-longer-applies": "gone-note"},
                                   **members)
                procedures = write_procedures(
                    project, [first, step("gone-note", "standin-record", "done")],
                    files={"draft.md": "Draft issue {{run.issue}}.\n", "draft.reply.json": json.dumps(GONE_REPLY)})
                with project.inside():
                    code, line = engine_shell.deliver(2478, procedures)
                launches = [json.loads(text) for text in log.read_text(encoding="utf-8").splitlines()]
                (run,) = project.runs()
                events = project.events(run)
                self.assertEqual(line["end"], ends, line)
                self.assertEqual([e["outcome"] for e in events if e["event"] == "outcome_graded"][0], graded_outcome)
                if refuse is None:
                    self.assertEqual(len(launches), 1)
                    self.assertIn("gone-note", {e.get("step") for e in events})
                    continue
                self.assertEqual(code, engine_shell.EXIT_STOP)
                self.assertEqual(len(launches), 2)
                self.assertEqual(after(launches[1]["argv"], "--resume"), after(launches[0]["argv"], "--session-id"))
                self.assertEqual(json.loads((run / "results/draft.1.json").read_text(encoding="utf-8")), {})
                self.assertNotIn("gone-note", {e.get("step") for e in events})
                problems = [json.loads(path.read_text(encoding="utf-8"))["problem"]
                            for path in sorted((run / "sessions").glob("draft.1*.json"))]
                self.assertEqual(problems, ["reply.status 'no-longer-applies' is refused: run.issue is set"] * 2)

    def test_no_longer_applies_facts_naming_no_real_commit_or_file_are_asked_once_more_and_a_real_commit_posts_the_note(self):
        grounded = {"no-longer-applies": {"member": "obsolete_facts", "worktree": "run.repo_root", "branch": "branch.branch"}}
        for label, facts, launched, posts in (
                ("made-up sha and missing path", "src/missing/nothing.py already has it; commit deadbee1234 did it.", 2, False),
                ("a commit of origin", "COMMIT", 1, True), ("a file at the tip of origin", "FILE", 1, True)):
            with self.subTest(label):
                project = EngineProject(self)
                project.env.pop("CLAUDE_ACCOUNT", None)
                copy_roles(project, "implementer")
                project.git("update-ref", "refs/remotes/origin/issue-7-topic", "HEAD")  # the branch `standin-branch` names
                if facts == "COMMIT":
                    facts = f"already landed by commit {project.git('rev-parse', '--short=10', 'HEAD').stdout.strip()}."
                if facts == "FILE":
                    facts = f"`{project.git('ls-files').stdout.split()[0]}:3` already has it."
                gone = canned_result(structured_output={"status": "no-longer-applies", "obsolete_facts": facts})
                log = install_stub(project, gone, resumed=gone)
                first = agent_step("draft", "implementer", {"done-work": "done", "no-longer-applies": "gone-note"},
                                   **{"in": ["run.issue", "run.repo_root", "branch.branch"],
                                      "nonblank": {"no-longer-applies": ["obsolete_facts"]}, "grounded": grounded})
                read = {"id": "branch", "stage": "setup", "kind": "command", "command": "standin-branch", "holds": "run",
                        "on": {"ok": "draft", "failed": "needs-owner", "refused": "needs-owner"}}
                note = step("gone-note", "standin-record", "gone", failed="needs-owner")  # only a posted note ends at `gone`
                procedures = project.procedures(
                    [read, first, note], inputs=("issue", "repo_root"),
                    stops={"needs-owner": {"need": "owner-decision", "reenter": "branch"},
                           "gone": {"need": "owner-decision", "reenter": "branch"},
                           "step-failed": {"need": "retry", "reenter": "branch"}})
                for name, text in {"draft.md": "Draft issue {{run.issue}}.\n", "draft.reply.json": json.dumps(GONE_REPLY)}.items():
                    (procedures / name).write_text(text, encoding="utf-8")
                real, asked = engine_commands.run, []

                def counting(table, name, *rest, **named):
                    asked.append(name)
                    return real(table, name, *rest, **named)

                with project.inside(), mock.patch.object(engine_commands, "run", counting):
                    code, line = engine_shell.deliver(2524, procedures)
                self.assertEqual(asked.count("grounded-facts"), 1)  # one reading of Git per reply text, whoever asks
                self.assertEqual(code, engine_shell.EXIT_STOP)
                launches = [json.loads(text) for text in log.read_text(encoding="utf-8").splitlines()]
                self.assertEqual(len(launches), launched)
                (run,) = project.runs()
                events = project.events(run)
                self.assertEqual("gone-note" in {e.get("step") for e in events}, posts)
                if posts:
                    self.assertEqual((line["end"], line["need"]), ("gone", "owner-decision"))
                    self.assertEqual(len(project.record.read_text(encoding="utf-8").splitlines()), 1)  # the note command ran once
                    continue
                self.assertEqual(line["end"], "step-failed")
                self.assertEqual(after(launches[1]["argv"], "--resume"), after(launches[0]["argv"], "--session-id"))
                (graded,) = [e for e in events if e["event"] == "outcome_graded" and e["step"] == "draft"]
                self.assertEqual(graded["outcome"], "no-reply")
                problems = [json.loads(path.read_text(encoding="utf-8"))["problem"]
                            for path in sorted((run / "sessions").glob("draft.1*.json"))]
                self.assertEqual(problems, ["reply.obsolete_facts names neither a commit of origin/issue-7-topic "
                                            "nor a file at its tip"] * 2)


ANSWERS = {("resolve-project", "resolve"): {"verdict": "ok", "capabilities": {}},
           ("issue-setup", "preflight"): {"verdict": "clear", "base": "0" * 40, "issue_text": "t",
                                          "branch": "issue-2478-x", "worktree_path": "/w", "merged_refs": []},
           ("issue-setup", "worktree-check"): {"verdict": "absent"},
           ("forge-claim", "acquire"): {"verdict": "acquired"},
           ("forge-claim", "renew"): {"verdict": "renewed"},
           ("issue-setup", "worktree"): {"verdict": "made"},
           ("look-approval", "marked"): {"verdict": "unmarked"}}


class SetupNoSessionTest(unittest.TestCase):
    def test_the_shipped_setup_has_no_agent_step_and_a_fixture_run_through_it_launches_no_session(self):
        document = json.loads((PROCEDURES / "setup.json").read_text(encoding="utf-8"))
        self.assertEqual([s["id"] for s in document["steps"] if s["kind"] == "agent"], [])
        project = EngineProject(self)
        project.env.pop("CLAUDE_ACCOUNT", None)
        launches = install_stub(project, canned_result())
        asked = []

        def answer(table, command, subcommand, args, **_):
            asked.append((command, subcommand))
            return engine_commands.Ran(*engine_commands.grade(json.dumps(ANSWERS[command, subcommand]).encode(), 0),
                                       0, 0.0)

        with project.inside(), mock.patch.object(engine_commands, "run", answer):
            code, line = engine_shell.deliver(2478, PROCEDURES, entry="setup")
        self.assertEqual((code, line["end"]), (engine_shell.EXIT_DONE, "done"), line)
        (run,) = project.runs()
        self.assertEqual([(e["step"], e["outcome"]) for e in project.events(run) if e["event"] == "outcome_graded"],
                         [("contract", "ok"), ("preflight", "clear"), ("existing", "absent"),
                          ("acquire", "acquired"), ("worktree", "made"), ("look", "unmarked")])
        self.assertEqual([e for e in project.events(run) if e["event"] == "session_starting"], [])
        self.assertFalse(launches.exists() and launches.read_text(encoding="utf-8").strip())

    def test_no_verify_check_judges_the_removed_applies_step(self):
        checks = REPO_ROOT / "home/common/verify-pending/checks"
        self.assertFalse((checks / "engine-applies-in-bound").exists())
        self.assertIsNone(importlib.util.find_spec("agent_tools.verification.engine_applies_check"))
        naming = [p.name for p in sorted(checks.iterdir())
                  if p.is_file() and re.search(r"\bapplies\b", p.read_text(encoding="utf-8"))]
        self.assertEqual(naming, [])


class GoneStopAnswerTest(unittest.TestCase):
    """The stop after a no-longer-applies note takes an answer: the first agent step runs again with it (issue 2524)."""

    OUTLINE = {"approach": "a", "rejected": "r", "slices": [], "criteria": [], "risks": [], "questions": []}
    COMMANDS = {**ANSWERS,
                ("issue-setup", "criteria-form"): {"verdict": "clear"},
                ("issue-setup", "read"): {"verdict": "read", "body": "t", "marked": False, "lane_paths": {}},
                ("issue-setup", "plan-preflight"): {"verdict": "clear", "issue_text": "t", "worktree_path": "",
                                                    "branch": "issue-2478-x", "integration_branch": "main", "routed": [],
                                                    "route_detail": "", "adopted": None},
                ("issue-setup", "note"): {"verdict": "posted"},
                ("grounded-facts", None): {"verdict": "grounded"}}

    def test_an_answer_at_the_gone_stop_relaunches_the_outline_planner_with_it_and_enters_outline_mapped(self):
        project = EngineProject(self)
        project.env.pop("CLAUDE_ACCOUNT", None)
        copy_roles(project, "implementer", "planner", "reviewer", "reviewer-lite")
        project.git("update-ref", "refs/remotes/origin/main", "HEAD")
        landed = project.git("ls-files").stdout.split()[0]
        commands = {**self.COMMANDS, ("issue-setup", "plan-preflight"): {
            **self.COMMANDS["issue-setup", "plan-preflight"], "worktree_path": str(project.root)}}
        replies = []
        for name, reply in (("gone", {"status": "no-longer-applies", "obsolete_facts": f"`{landed}:3` already has it.",
                                      "approach": "", "rejected": "", "slices": [], "criteria": [], "risks": [], "questions": []}),
                            ("planned", {"status": "planned", "obsolete_facts": "", **self.OUTLINE})):
            replies.append(project.tmp / f"{name}.json")
            replies[-1].write_bytes(canned_result(structured_output=reply))
        log = install_answers(project, [{"stdout": str(path), "exit": 0, "account": None} for path in replies])

        def answer(table, command, subcommand, args, **_):
            return engine_commands.Ran(*engine_commands.grade(json.dumps(commands[command, subcommand]).encode(), 0), 0, 0.0)

        with project.inside(), mock.patch.object(engine_commands, "run", answer):
            code, line = engine_shell.deliver(2478, PROCEDURES, entry="outline")
            self.assertEqual((code, line["end"], line["need"]), (engine_shell.EXIT_STOP, "gone", "owner-decision"), line)
            self.assertNotIn("answerable", line)  # the stop takes an answer: only a refused one records `answerable: false`
            self.assertEqual(len(log.read_text(encoding="utf-8").splitlines()), 1)
            code, line = engine_shell.deliver(2478, PROCEDURES, entry="outline", answer="it does apply")
        (run,) = [r for r in project.runs() if any(e["event"] == "stop_reached" for e in project.events(r))]  # not setup's child
        launches = [json.loads(text) for text in log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(launches), 3, line)  # outline twice, then outline-fix: the mapping judged the plan unmapped
        prompts = [p.read_text(encoding="utf-8") for p in sorted((run / "sessions").glob("outline.*.prompt.md"))]
        self.assertEqual(len(prompts), 2)
        # outline.md holds {{run.answers}}, so the standing answer rides there (engine_rounds.with_standing), not in an
        # appended BEGIN/END OWNER ANSWER section: the second launch's brief names it, the first launch's does not
        self.assertNotIn("it does apply", prompts[0])
        self.assertIn('{"named":[],"stop":"gone","text":"it does apply"}', prompts[1])
        events = project.events(run)
        stop = max(i for i, e in enumerate(events) if e["event"] == "stop_reached" and e["stop"] == "gone")
        after_stop = events[stop:]
        self.assertEqual([e["answer"] for e in after_stop if e["event"] == "run_continued"], ["it does apply"])
        walked = [e["step"] for e in after_stop if e["event"] in ("step_entered", "transition_taken")]
        self.assertEqual(walked[:4], ["outline", "outline", "outline-mapped", "outline-proven"])  # entered, then taken
        self.assertNotIn("plan-preflight", walked)

    def test_an_answer_at_the_gone_stop_of_a_standard_run_launches_its_own_planner_next(self):
        # the planner's second reply is `blocked`, a stop of its own: the run ends right after the launch under test
        planned = {"deliver": {"status": "blocked", "evidence": "", "tasks": [], "task_numbers": [], "notes": "",
                               "declines": [], "obsolete_facts": ""},
                   "default": {"status": "blocked", "obsolete_facts": "", **self.OUTLINE}}
        gone = {"deliver": {"status": "no-longer-applies", "evidence": "", "tasks": [], "task_numbers": [], "notes": "",
                            "declines": []},
                "default": {"status": "no-longer-applies", "approach": "", "rejected": "", "slices": [], "criteria": [],
                            "risks": [], "questions": []}}
        for entry, planner in (("deliver", "plan"), ("default", "outline")):
            with self.subTest(entry):
                project = EngineProject(self)
                project.env.pop("CLAUDE_ACCOUNT", None)
                copy_roles(project, "implementer", "planner", "reviewer", "reviewer-lite")
                project.git("update-ref", "refs/remotes/origin/main", "HEAD")
                landed = project.git("ls-files").stdout.split()[0]
                commands = {**self.COMMANDS, ("issue-setup", "stack-sync"): {"verdict": "free"},
                            ("issue-setup", "plan-preflight"): {
                                **self.COMMANDS["issue-setup", "plan-preflight"], "worktree_path": str(project.root)}}
                replies = []
                for name, reply in (("gone", {**gone[entry], "obsolete_facts": f"`{landed}:3` already has it."}),
                                    ("blocked", planned[entry])):
                    replies.append(project.tmp / f"{name}.json")
                    replies[-1].write_bytes(canned_result(structured_output=reply))
                log = install_answers(project, [{"stdout": str(path), "exit": 0, "account": None} for path in replies])

                def answer(table, command, subcommand, args, **_):
                    return engine_commands.Ran(*engine_commands.grade(json.dumps(commands[command, subcommand]).encode(), 0), 0, 0.0)

                with project.inside(), mock.patch.object(engine_commands, "run", answer):
                    code, line = engine_shell.deliver(2478, PROCEDURES, entry=entry)
                    self.assertEqual((code, line["end"], line["need"]), (engine_shell.EXIT_STOP, "gone", "owner-decision"), line)
                    code, line = engine_shell.deliver(2478, PROCEDURES, entry=entry, answer="it does apply")
                (run,) = [r for r in project.runs() if any(e["event"] == "stop_reached" for e in project.events(r))]
                events = project.events(run)
                stop = max(i for i, e in enumerate(events) if e["event"] == "stop_reached" and e["stop"] == "gone")
                walked = [e["step"] for e in events[stop:] if e["event"] == "step_entered"]
                agents = [step_id for step_id in walked if step_id in ("plan", "outline", "plan-review", "outline-fix")]
                self.assertEqual(agents[:1], [planner], walked)  # the first agent launched after the answer is the planner
                self.assertEqual(walked[:1], [planner], walked)  # and nothing, the route it left included, runs before it
                self.assertEqual(len([e for e in events[stop:] if e["event"] == "run_continued"]), 1)
                self.assertEqual(len(log.read_text(encoding="utf-8").splitlines()), 2)  # the planner twice, no other agent between
                prompts = [p.read_text(encoding="utf-8") for p in sorted((run / "sessions").glob(f"{planner}.*.prompt.md"))]
                self.assertEqual(len(prompts), 2)
                self.assertNotIn("it does apply", prompts[0])
                self.assertIn("it does apply", prompts[1])


FACTS = "src/greet.py:4 already returns the greeting; fixed by commit abc1234."


class FirstAgentGoneTest(unittest.TestCase):
    def run(self, result=None):
        STEPS.select(self.id())  # the runner runs only the tests it selected: select on the coverage of this module
        return super().run(result)

    def judged(self, name: str, replay: engine_core.Replay) -> None:
        self.addCleanup(lambda: STEPS.record({(name, t.step) for t in replay.transitions}))

    def test_the_direct_lane_implementer_answering_no_longer_applies_posts_its_facts_and_stops_for_the_owner(self):
        procedure = load(PROCEDURES, "direct")
        gone = {"status": "no-longer-applies", "obsolete_facts": FACTS}
        inputs = {**SHIPPED_INPUTS, "rounds": [], "answers": []}
        events = preflighted(PREFLIGHT) + reported("implement", "no-longer-applies", gone)
        replay = engine_core.replay(procedure, inputs, events)
        self.assertIsInstance(replay.action, engine_core.RunCommand)
        self.assertEqual((replay.action.step, replay.action.command, replay.action.subcommand),
                         ("gone-note", "issue-setup", "note"))
        self.assertIn(("implement.obsolete_facts", FACTS), replay.action.args)
        replay = engine_core.replay(procedure, inputs, events + reported("gone-note", "posted", {"verdict": "posted"}))
        self.judged("direct", replay)
        self.assertEqual(replay.action, engine_core.Stop("gone", "owner-decision", "implement"))
        walked = {t.step for t in replay.transitions}
        self.assertEqual(walked & {"prove", "lite-group", "lite-publish", "lite-checks", "implemented"}, set())

    def test_the_outline_planner_answering_no_longer_applies_posts_its_facts_and_stops_for_the_owner(self):
        started = {"items": [{"end": "done"}], "merged_refs": [], "branch": BRANCH, "worktree_path": "/w"}
        cleared = {"issue_text": "t", "worktree_path": "/w", "branch": BRANCH, "integration_branch": "main",
                   "routed": [], "route_detail": "", "adopted": None}
        reply = {"status": "no-longer-applies", "obsolete_facts": FACTS}
        through = [("criteria", "clear"), ("start", "done", started), ("issue", "read", {"body": "t", "marked": False, "lane_paths": {}})]
        # the stop's re-entry step and its `again` list: a standard run comes back to its own planner, outline at once, the
        # default through the route it left and the outline planner it declares again
        for name, route, reenter, again in (("outline", [], "outline", []),
                                            ("default", [("stack-sync-plan", "free", {"verdict": "free"})], "route", ["outline"])):
            with self.subTest(name):
                procedure = load(PROCEDURES, name)
                inputs = {**SHIPPED_INPUTS, "rounds": [], "answers": []}
                events = [event for walked in (*through, *route, ("plan-preflight", "clear", cleared))
                          for event in reported(*walked)] + reported("outline", "no-longer-applies", reply)
                replay = engine_core.replay(procedure, inputs, events)
                self.assertIsInstance(replay.action, engine_core.RunCommand)
                self.assertEqual((replay.action.step, replay.action.command, replay.action.subcommand),
                                 ("gone-note", "issue-setup", "note"))
                self.assertIn(("outline.obsolete_facts", FACTS), replay.action.args)
                replay = engine_core.replay(procedure, inputs,
                                            events + reported("gone-note", "posted", {"verdict": "posted"}))
                self.judged(name, replay)
                self.assertEqual(replay.action, engine_core.Stop("gone", "owner-decision", reenter))
                self.assertEqual(procedure["stops"]["gone"].get("again", []), again)
                walked = {t.step for t in replay.transitions}
                self.assertEqual(walked & {"outline-mapped", "outline-proven", "outline-tested", "outline-read",
                                           "design-review", "build", "lite-group", "checks"}, set())

    def test_the_blueprint_planner_answering_no_longer_applies_posts_its_facts_and_stops_for_the_owner(self):
        procedure = load(PROCEDURES, "deliver")
        started = {"items": [{"end": "done"}], "merged_refs": [], "branch": BRANCH, "worktree_path": "/w"}
        cleared = {"issue_text": "t", "worktree_path": "/w", "branch": BRANCH, "integration_branch": "main",
                   "routed": [], "route_detail": "", "adopted": None}
        reply = {"status": "no-longer-applies", "obsolete_facts": FACTS}
        inputs = {**SHIPPED_INPUTS, "rounds": [], "answers": []}
        events = [event for walked in (("start", "done", started),
                                       ("issue", "read", {"body": "t", "marked": False, "lane_paths": {}}),
                                       ("plan-preflight", "clear", cleared))
                  for event in reported(*walked)] + reported("plan", "no-longer-applies", reply)
        replay = engine_core.replay(procedure, inputs, events)
        self.assertIsInstance(replay.action, engine_core.RunCommand)
        self.assertEqual((replay.action.step, replay.action.command, replay.action.subcommand),
                         ("gone-note", "issue-setup", "note"))
        self.assertIn(("plan.obsolete_facts", FACTS), replay.action.args)
        replay = engine_core.replay(procedure, inputs, events + reported("gone-note", "posted", {"verdict": "posted"}))
        self.judged("deliver", replay)
        self.assertEqual(replay.action, engine_core.Stop("gone", "owner-decision", "direct-lane"))
        self.assertEqual(procedure["stops"]["gone"]["again"], ["plan"])  # the blueprint planner is still the step it comes back to
        walked = {t.step for t in replay.transitions}
        self.assertEqual(walked & {"plan-tested", "plan-review", "build", "lite-group", "checks"}, set())
        (plan,) = [s for s in procedure["steps"] if s["id"] == "plan"]
        self.assertEqual(plan["nonblank"], {"no-longer-applies": ["obsolete_facts"]})

    def test_every_shipped_agent_step_that_maps_no_longer_applies_refuses_blank_facts(self):
        for name in GONE:
            for item in load(PROCEDURES, name)["steps"]:
                if item["kind"] == "agent" and "no-longer-applies" in item.get("on", {}):
                    with self.subTest(f"{name}.{item['id']}"):
                        self.assertEqual(item.get("nonblank"), {"no-longer-applies": ["obsolete_facts"]})
                        (worktree, branch) = (("preflight.worktree_path", "preflight.integration_branch") if name == "direct"
                                              else ("plan-preflight.worktree_path", "plan-preflight.integration_branch"))
                        self.assertEqual(item.get("grounded"), {"no-longer-applies": {
                            "member": "obsolete_facts", "worktree": worktree, "branch": branch}})


if __name__ == "__main__":
    unittest.main()
