"""Branch test of the checks verify selects before a pull request, replayed in this process: a verification that passes with
the selection and the slot seconds each check recorded goes through the round to `done` and starts no session.

`engine_core.replay` walks the shipped `verify` procedure over prepared `entered` and `outcome` events (`replayed` in
`tests/engine_verify_replay.py`); the round is the answer of the real `verify-rounds round-reviewed` command over an engine
ledger of the read before it (`Verification`), so the results the read recorded, selection and slot seconds included, are the
ones the round carries on. The module's coverage judges the steps (`JUDGED`) from those transitions: a step it names is walked
here and run at step level elsewhere (`verified-tree run` in `tests/test_verified_tree.py`, which runs each id in the verify
slot and reports its slot seconds and the selection the command wrote; the selection itself in
`tests/test_touched_tests.py`; the preflight in `tests/test_issue_setup.py`); the continued verification a clean sync skips is
`tests/test_engine_verify_continue.py`."""

from __future__ import annotations

import fnmatch
import functools
import json
import shlex
import sys
import unittest
from pathlib import Path

from agent_tools.delivery.engine_core import Done
from agent_tools.delivery.local_suite import holds_platform_skip, parse
from agent_tools.delivery.suite_runner import suite_members
from agent_tools.delivery.touched_tests import online_suite_split, selection
from tests.engine_look_support import edges_of
from tests.engine_procedure_copies import PROCEDURES
from tests.engine_step_coverage import StepCoverage
from tests.engine_verify_replay import PREFLIGHT, Verification, replayed_case
from tests.test_verify_rounds import document

TIER = "fast"  # the shipped procedure is replayed in this process; no repository is built and no child runs

JUDGED = ("preflight", "checks", "round")
STEPS = StepCoverage(PROCEDURES, ("verify",), only=JUDGED)
Replayed = replayed_case(STEPS)

SELECTION = {"base": "origin/main", "changed": ["fixture/greet.py"], "full": False, "full_because": [],
             "selected": ["checks/check_greet.py"],
             "rules": {"build_when": [], "covers": {"fixture/greet.py": ["checks/check_greet.py"]},
                       "dotnet_inputs": {}, "dotnet_tests": False, "pairs": {}, "source_roots": [],
                       "suite_file": "suite.just"}}
RESULTS = [{"id": "lint", "status": "pass", "exit": 0, "summary": "", "waited_seconds": 0.0, "held_seconds": 1.5},
           {"id": "test-touched", "status": "pass", "exit": 0, "summary": "", "waited_seconds": 0.5,
            "held_seconds": 2.0, "selection": SELECTION}]


def tearDownModule() -> None:
    STEPS.finish(sys.modules[__name__], Replayed)


def part_finished() -> None:
    STEPS.finish_part(sys.modules[__name__], Replayed)


class VerifyTest(Verification, Replayed):
    def test_before_a_pull_request_verify_runs_lint_and_the_touched_checks_and_records_the_selection_and_slot_seconds(self):
        self.report("preflight", "clear", PREFLIGHT)
        self.report("checks", "passed", document("passed", results=RESULTS))

        answer = self.read_round()

        self.assertEqual((answer["verdict"], answer["problems"]), ("passed", []))
        self.assertEqual([(r["id"], r["status"]) for r in answer["results"]], [("lint", "pass"), ("test-touched", "pass")])
        self.assertEqual(answer["results"][1]["selection"], SELECTION)
        result = self.replay(*self.walked)
        self.assertEqual(result.action, Done())
        self.assertEqual(edges_of(result), [("preflight", "clear"), ("early", "none"), ("checks", "passed"), ("round", "passed")])
        self.assertEqual(self.sessions(*self.walked), [])


REPO_ROOT = Path(__file__).resolve().parents[1]


class LocalRoundTest(unittest.TestCase):
    """The real `test-touched` recipe's rules over the real suite: what the local round runs once the online checks run the rest."""

    def setUp(self):
        self.justfile = (REPO_ROOT / "justfile").read_text(encoding="utf-8")
        start = self.justfile.index("\ntest-touched:\n")
        self.words = shlex.split(self.justfile[start:self.justfile.find("\n\n", start + 1)].splitlines()[-1])

    def values(self, flag):
        return [self.words[i + 1] for i, word in enumerate(self.words) if word == flag]

    @staticmethod
    @functools.cache
    def skips(member):
        tree = parse(REPO_ROOT / member)
        return tree is not None and holds_platform_skip(REPO_ROOT, tree)

    def test_a_procedure_edit_or_a_host_build_input_runs_no_member_the_online_checks_run(self):
        self.assertIn("--online-suite", self.words)
        pairs, covers = {}, {}
        for flag, table in (("--pair", pairs), ("--cover", covers)):
            for value in self.values(flag):
                source, target = value.split("=", 1)
                table.setdefault(source, []).append(target)
        cover_table = json.loads((REPO_ROOT / self.values("--cover-table")[0]).read_text(encoding="utf-8"))
        members = suite_members(self.justfile, REPO_ROOT)
        engine_tests = {m for m in members if fnmatch.fnmatchcase(m, "tests/test_engine_*.py")}
        for changed in ("python/agent_tools/delivery/procedures/brand-new-step.json", "flake.lock"):
            with self.subTest(changed=changed):
                chosen = selection([changed], members, lambda path: (REPO_ROOT / path).read_text(encoding="utf-8"),
                                   source_roots=self.values("--source-root"), pairs=pairs, covers=covers,
                                   cover_table=cover_table, build_globs=self.values("--build-when"))
                run, left_out = online_suite_split(chosen["selected"], members, REPO_ROOT)
                skipping = [m for m in run if m in members and not self.skips(m)]
                self.assertEqual(skipping, [], "a member without a platform skip runs locally")
                selected_engine = engine_tests & set(chosen["selected"])
                self.assertTrue(selected_engine, "the change selects no engine test")
                reasons = dict(left_out)
                for member in selected_engine - set(run):
                    self.assertEqual(reasons[member], "runs online")
                self.assertEqual({m for m in selected_engine if m in run},
                                 {m for m in selected_engine if self.skips(m)})
                if changed == "flake.lock":
                    self.assertTrue(chosen["full"])
                    self.assertLess(len(run), len(members))


if __name__ == "__main__":
    unittest.main()
