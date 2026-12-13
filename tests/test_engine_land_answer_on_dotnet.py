"""A granted answer at a landing stop runs one fix round, then the checks, the review and the gate, and lands (issue 2573).

The delivery runs the stubbed world (`tests/engine_stubbed_world.py`): its pull request is closed before the run, so the
land attempt stops at `land`. The pull request is opened again and the owner's continue with `--answer` and `--grant owner`
enters the `land-answer` round (`deliver`'s `answer-round`), whose `answer-fix` reads the answer; `deliver` then runs the
verification, the look gate and the land gate again, and a new land attempt takes the lock and merges."""

from __future__ import annotations

import fcntl
import json
import os
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import lock_child
from tests.engine_fixture import AdoptedFixtures
from tests.engine_land_support import Landing
from tests.engine_look_support import FIXED, PASSING, assert_in_order
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_stubbed_scenario import Scenario
from tests.engine_stubbed_world import GREEN, REPO_ROOT, StubbedRun
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # the whole-delivery case builds a repository and runs the engine as a child process

FIXTURES = AdoptedFixtures()
STEPS = StepCoverage(PROCEDURES, ("land-answer",), only=("answer-placed", "pull", "free", "answer-fix", "answer-fixed",
                                                         "answer-review", "answer-graded"))
ANSWER = "Greet in French as the fix did, and go on.\n"
OTHER_SHA = "c0ffee" * 6 + "c0ff"  # the head of the second pull request, whose holder asks for the land lock during the round

# A `gh` that answers as the fake forge's own (renamed beside it), except that the first `pr merge` files the stop request of the
# delivery's root run and waits there for the engine to end it: the land attempt holds the lock and its landing call is pending.
REQUESTING_GH = """#!{python}
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, {source!r})
if sys.argv[1:3] != ["pr", "merge"] or os.path.exists({flag!r}):
    sys.exit(subprocess.run([{real!r}, *sys.argv[1:]]).returncode)
open({flag!r}, "w").close()
from agent_tools.delivery import engine_ledger, engine_stop
for directory in sorted(engine_ledger.runs_root().iterdir()):
    if (directory / "run.json").is_file() and "parent" not in json.loads((directory / "run.json").read_text("utf-8")):
        holder = engine_ledger.read_holder(directory)
        if holder is not None:
            engine_stop.write_request(directory, holder)
time.sleep(300)
"""


def setUpModule() -> None:
    install_platform_manifest_in_environ()
    unittest.addModuleCleanup(FIXTURES.close)


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Scenario)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Scenario)


class LandAnswerTest(Landing):
    def test_a_granted_answer_at_a_landing_stop_runs_one_fix_round_then_the_checks_review_and_gate_and_lands(self):
        run = self.stubbed(forge_events=("close-pull",), replies={"answer-fix": FIXED, "answer-review": PASSING})
        self.finish(run, "land", "owner-decision")
        run.reopen_pull(1)
        answer = Path(run.tmp) / "answer.txt"
        answer.write_text(ANSWER, encoding="utf-8")

        done = run.deliver(answer=answer, grant="owner")

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.line(done)["end"], "done")
        root = run.runs()[0]
        calls = [e["step"] for e in run.events(root) if e["event"] == "step_entered"]
        self.assertEqual(calls.count("answer-round"), 1)
        round_run = self.child(run, "land-answer")
        assert_in_order(self, run.transitions(round_run), ("answer-placed", "placed"), ("pull", "open"),
                        ("free", "released"), ("answer-fix", "done"), ("answer-fixed", "committed"),
                        ("answer-review", "pass"), ("answer-graded", "clear"))
        self.assertEqual(self.keys(run).count("answer-fix"), 1)
        prompt = (round_run / "sessions/answer-fix.1.prompt.md").read_text("utf-8")
        self.assertIn("BEGIN OWNER ANSWER", prompt)
        self.assertIn(ANSWER.strip(), prompt)
        self.assertLess(self.keys(run).index("answer-fix"), self.keys(run).index("answer-review"))
        walk = run.transitions(root)
        assert_in_order(self, walk, ("answer-round", "done"), ("verification", "done"))
        self.assertEqual([step for step, _ in walk[walk.index(("answer-round", "done")):]
                          if step in ("look-gate", "land-gate", "landing")], ["look-gate", "land-gate", "landing"])
        self.assertEqual([p["state"] for p in run.pulls()], ["MERGED"])
        self.assertEqual(run.lock_refs(), {})
        self.assertIn("Bonjour", self.main_file(run, "fixture/greet_fr.py"))
        continued = [e for e in run.events(root) if e["event"] == "run_continued" and "grant" in e]
        self.assertEqual([(e["step"], e["grant"]) for e in continued], [("answer-round", {"by": "owner"})])
        status = json.loads(run.status().stdout)
        self.assertEqual([(g["by"], g["stop"]) for g in status["grants"]], [("owner", "land")])

    def request_after_the_lock(self, run: StubbedRun) -> None:
        """Make the delivery stop by request at its first merge, with the land lock held."""
        front = run.tmp / "pulls-bin" / "gh"
        real = front.with_name("gh-forge")
        front.rename(real)
        front.write_text(REQUESTING_GH.format(python=sys.executable, source=str(REPO_ROOT / "python"),
                                              flag=str(run.tmp / "requested"),
                                              real=str(real)), encoding="utf-8")
        front.chmod(0o755)

    def open_second_pull(self, run: StubbedRun) -> None:
        """Add a second open pull request headed at `OTHER_SHA` to the fake forge, handing it no lock."""
        with open(f"{run.pulls_state}.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = json.loads(run.pulls_state.read_text(encoding="utf-8"))
            number = state["next"]
            state["next"] += 1
            state["pulls"].append({"number": number, "state": "OPEN", "baseRefName": "main", "headRefName": "second-pull",
                                   "headRefOid": OTHER_SHA, "fixedHead": OTHER_SHA, "title": "A second pull request",
                                   "body": "", "url": f"https://github.com/{state['slug']}/pull/{number}"})
            scratch = Path(f"{run.pulls_state}.tmp")
            scratch.write_text(json.dumps(state), encoding="utf-8")
            os.replace(scratch, run.pulls_state)

    def other_holder(self, run: StubbedRun, action: str) -> str:
        """The verdict of the land lock's `action` for the second pull request, asked as another run would."""
        with mock.patch.dict(os.environ, run.env):
            return lock_child.ask(action, run.fixture.slug, "main", OTHER_SHA, tries=1)["verdict"]

    def test_an_answer_at_a_request_stop_holding_the_land_lock_runs_one_round_with_no_grant(self):
        run = self.stubbed(rollups=[GREEN], replies={
            "answer-fix": {**FIXED, "sleep": 25}, "answer-review": PASSING})
        self.request_after_the_lock(run)
        self.finish(run, "stopped-by-request", "retry")
        self.assertEqual(list(run.lock_refs()), ["refs/agent-locks/land/main"])  # the interrupted attempt still holds it
        self.open_second_pull(run)
        answer = Path(run.tmp) / "answer.txt"
        answer.write_text(ANSWER, encoding="utf-8")
        ended: list = []
        engine = threading.Thread(target=lambda: ended.append(run.deliver(answer=answer)), daemon=True)

        engine.start()
        deadline = 240
        while not run.asleep("answer-fix") and engine.is_alive() and deadline > 0:
            threading.Event().wait(0.25)
            deadline -= 0.25
        self.assertTrue(run.asleep("answer-fix"), "the round never reached its fix session")
        during = (run.lock_refs(), self.other_holder(run, "acquire"))
        self.other_holder(run, "release")  # the other run lands: the lock is free again for the delivery's next attempt
        engine.join(timeout=600)

        self.assertEqual(during[0], {})  # the round's `free` step released what the interrupted attempt held
        self.assertEqual(during[1], "acquired")
        done = ended[0]
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(run.line(done)["end"], "done")
        self.assertEqual([p["state"] for p in run.pulls() if p["headRefName"] == run.branch], ["MERGED"])
        self.assertEqual(run.lock_refs(), {})
        root = run.runs()[0]
        continued = [e for e in run.events(root) if e["event"] == "run_continued"]
        self.assertEqual([(e["step"], e.get("answer"), "grant" in e, "visit" in e) for e in continued],
                         [("answer-round", ANSWER, False, False)])
        self.assertEqual(json.loads(run.status().stdout)["grants"], [])
        self.assertEqual(self.keys(run).count("answer-fix"), 1)
        round_run = self.child(run, "land-answer")
        self.assertIn(ANSWER.strip(), (round_run / "sessions/answer-fix.1.prompt.md").read_text("utf-8"))


if __name__ == "__main__":
    unittest.main()
