"""Contract tests for `holding` (`agent_tools.delivery.holding`): the pure close-out hold gate and hold texts."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import unittest
from types import SimpleNamespace
from unittest import mock

from agent_tools.delivery import holding, landing, look_approval, look_marker
from agent_tools.system.siblings import sibling_argv
from agent_tools.verification import verify_block
from tests.forge_world import ForgeWorld
from tests.test_look_approval import BODY as MARKED_BODY, ISSUE_ARGV, comment

TIER = "fast"

MERGE = "a" * 40
DECLARED = ["lint", "test", "smoke"]  # `smoke` is declared and, in a contract, outside `workflow.verification`
NOT_BEFORE = {"not_before": "2099-01-01T00:00:00Z"}
EVIDENCE = {"ac": "AC2", "kind": "evidence", "host": "any", "when": NOT_BEFORE, "run": {"command": "test"}}
QUERY = {**EVIDENCE, "run": {"command": "readonly-query", "args": ["relay-outcomes", "24"]}}
ASK = {"ac": "AC3", "kind": "human", "host": "any", "when": NOT_BEFORE,
       "run": {"ask": "Does the greeting read well?"}, "reason": "taste"}

BODY = """## Acceptance criteria

- [ ] [code] The greeting is printed.
- [ ] [evidence] The greeting reads well in production.
- [ ] Something untagged.
"""


def criterion(number: int, kind: str | None, text: str = "text") -> dict:
    return {"id": f"AC{number}", "kind": kind, "text": text}


CRITERIA = [criterion(1, "code"), criterion(2, "evidence", "proof")]
HUMAN_CRITERIA = [criterion(1, "code"), criterion(2, "evidence", "proof"), criterion(3, "human", "taste")]


def written(*checks: dict) -> list[dict]:
    return [{"ac": check["ac"], "check": json.dumps(check)} for check in checks]


def gate(criteria=None, **given) -> dict:
    arguments = {"criteria": CRITERIA if criteria is None else criteria, "posted": [], "blocks": [],
                 "answered": [], "written": written(EVIDENCE), "merge": MERGE, "issue": 41,
                 "declared": DECLARED}
    arguments.update(given)
    return holding.gate(**arguments)


def fence(issue: int, *checks: dict, merge: str = MERGE, results: bool = False, comment_id: int = 9) -> dict:
    return {"issue": issue, "merge": merge, "checks": list(checks), "comment_id": comment_id,
            "results": results}


class CriteriaTest(unittest.TestCase):
    def test_criteria_reads_ids_kinds_and_texts_in_body_order(self):
        self.assertEqual(holding.criteria(BODY), [
            {"id": "AC1", "kind": "code", "text": "The greeting is printed."},
            {"id": "AC2", "kind": "evidence", "text": "The greeting reads well in production."},
            {"id": "AC3", "kind": None, "text": "Something untagged."},
        ])


class GateTest(unittest.TestCase):
    def test_gate_is_ready_with_the_parent_block_of_the_open_criteria_and_no_split_when_nothing_is_blocked(self):
        self.assertEqual(gate(), {"verdict": "ready", "block": {"v": 1, "merge": MERGE, "checks": [EVIDENCE]},
                                  "split": [], "held": [{"id": "AC2", "kind": "evidence", "text": "proof"}]})

    def test_an_evidence_check_naming_a_command_with_arguments_is_held_with_them(self):
        verdict = gate(written=written(QUERY), declared=[*DECLARED, "readonly-query"])
        self.assertEqual(verdict["verdict"], "ready")
        self.assertEqual(verdict["block"]["checks"], [QUERY])

    def test_a_criterion_without_a_check_is_missing_checks(self):
        verdict = gate(written=[])
        self.assertEqual((verdict["verdict"], verdict["acs"]), ("missing-checks", ["AC2"]))

    def test_a_human_criterion_with_a_machine_check_is_missing_checks(self):
        machine = {**EVIDENCE, "ac": "AC3"}
        verdict = gate(HUMAN_CRITERIA, written=written(EVIDENCE, machine))
        self.assertEqual((verdict["verdict"], verdict["acs"]), ("missing-checks", ["AC3"]))

    def test_an_owner_check_for_an_evidence_criterion_is_human_checks(self):
        owner = {**ASK, "ac": "AC2"}
        verdict = gate(written=written(owner))
        self.assertEqual((verdict["verdict"], verdict["acs"]), ("human-checks", ["AC2"]))

    def test_an_owner_check_for_an_evidence_criterion_in_a_posted_fence_is_human_checks_naming_that_issue(self):
        verdict = gate(posted=[fence(77, {**ASK, "ac": "ac2"})])
        self.assertEqual((verdict["verdict"], verdict["acs"], verdict["posted_holds"]),
                         ("human-checks", ["AC2"], [77]))

    def test_a_prose_evidence_criterion_admits_a_kind_human_ask_but_not_an_act_or_an_ask_for_an_id_command(self):
        prose = criterion(2, "evidence", "proof. measured: a held check; command: sign up with a Google account")
        by_id = criterion(2, "evidence", "proof. measured: a held check; command: `test`")
        ask = {**ASK, "ac": "AC2"}
        self.assertEqual(gate([CRITERIA[0], prose], written=written(ask))["verdict"], "ready")
        self.assertEqual(gate([CRITERIA[0], prose], posted=[fence(77, {**ask, "ac": "ac2"})],
                              written=written(ask))["verdict"], "ready")
        act = {**ask, "run": {"act": "Sign up", "then": {"command": "test"}}}
        verdict = gate([CRITERIA[0], prose], written=written(act))
        self.assertEqual((verdict["verdict"], verdict["acs"]), ("missing-checks", ["AC2"]))
        verdict = gate([CRITERIA[0], by_id], written=written(ask))
        self.assertEqual((verdict["verdict"], verdict["acs"]), ("human-checks", ["AC2"]))

    def test_a_prose_evidence_criterion_needs_the_human_ask_in_the_drafted_and_the_posted_check(self):
        prose = criterion(2, "evidence", "proof. measured: a held check; command: sign up with a Google account")
        ask = {**ASK, "ac": "AC2"}
        lint = {**EVIDENCE, "run": {"command": "lint"}}
        verdict = gate([CRITERIA[0], prose], written=written(lint))
        self.assertEqual((verdict["verdict"], verdict["acs"]), ("missing-checks", ["AC2"]))
        verdict = gate([CRITERIA[0], prose], written=written(ask), posted=[fence(41, lint)])
        self.assertEqual((verdict["verdict"], verdict["acs"], verdict["posted_holds"]), ("owner-checks", ["AC2"], [41]))
        self.assertEqual(gate([CRITERIA[0], prose], written=written(ask), posted=[fence(41, ask)])["verdict"], "ready")

    def test_a_prose_evidence_ask_bound_only_to_a_retired_host_is_refused_because_no_host_would_ask_it(self):
        prose = criterion(2, "evidence", "proof. measured: a held check; command: sign up with a Google account")
        ask = {**ASK, "ac": "AC2"}
        for host in ("anis-desktop", ["anis-desktop"]):
            verdict = gate([CRITERIA[0], prose], written=written({**ask, "host": host}))
            self.assertEqual((verdict["verdict"], verdict["acs"]), ("missing-checks", ["AC2"]))
        for host in ("any", "mbp", ["anis-desktop", "mbp"]):
            self.assertEqual(gate([CRITERIA[0], prose], written=written({**ask, "host": host}))["verdict"], "ready")

    def test_a_prose_evidence_ask_is_split_when_the_issue_blocks_another_and_stays_when_it_blocks_none(self):
        prose = criterion(2, "evidence", "proof. measured: a held check; command: sign up with a Google account")
        ask = {**ASK, "ac": "AC2"}
        split = gate([CRITERIA[0], prose], written=written(ask), blocks=[50])
        self.assertEqual(split["split"], [{"ac": "AC2", "block": {"v": 1, "merge": MERGE, "checks": [ask]}}])
        self.assertEqual((split["block"], split["held"]), (None, []))
        whole = gate([CRITERIA[0], prose], written=written(ask), blocks=[])
        self.assertEqual((whole["split"], whole["block"]["checks"]), ([], [ask]))

    def test_a_declared_command_outside_the_verification_ids_is_held_and_an_undeclared_one_is_unattended(self):
        held = {**EVIDENCE, "run": {"command": "smoke"}}
        self.assertEqual(gate(written=written(held))["verdict"], "ready")
        act = {**ASK, "ac": "AC2", "run": {"act": "Plug it in", "then": {"command": "smoke"}}}
        self.assertEqual(gate(written=written(act), criteria=[CRITERIA[0], criterion(2, "human", "taste")])["verdict"],
                         "ready")

    def test_a_command_the_contract_does_not_declare_is_unattended(self):
        act = {**ASK, "ac": "AC2", "run": {"act": "Plug it in", "then": {"command": "deploy"}}}
        for check, criteria in ((({**EVIDENCE, "run": {"command": "deploy"}}), CRITERIA),
                                (act, [CRITERIA[0], criterion(2, "human", "taste")])):
            with self.subTest(run=check["run"]):
                verdict = gate(criteria, written=written(check))
                self.assertEqual((verdict["verdict"], verdict["acs"]), ("unattended", ["AC2"]))

    def test_a_posted_own_check_whose_ac_is_no_string_is_left_to_the_lint_not_a_crash(self):
        for ac in ([], 7, None, {"x": 1}):
            nameless = {**EVIDENCE, "ac": ac, "run": {"command": "curl"}}
            with self.subTest(ac=ac):
                self.assertEqual(gate(posted=[fence(41, EVIDENCE, nameless)])["verdict"], "ready")
        keyless = {key: value for key, value in EVIDENCE.items() if key != "ac"}
        self.assertEqual(gate(posted=[fence(41, EVIDENCE, {**keyless, "run": {"command": "curl"}})])["verdict"],
                         "ready")

    def test_a_posted_machine_check_for_a_human_criterion_is_owner_checks(self):
        machine = {**EVIDENCE, "ac": "AC3"}
        verdict = gate(HUMAN_CRITERIA, written=written(EVIDENCE, ASK), posted=[fence(50, machine)])
        self.assertEqual((verdict["verdict"], verdict["acs"], verdict["posted_holds"]),
                         ("owner-checks", ["AC3"], [50]))

    def test_an_own_fence_without_the_owner_check_of_an_unsplit_human_criterion_is_owner_checks(self):
        verdict = gate(HUMAN_CRITERIA, written=written(EVIDENCE, ASK), posted=[fence(41, EVIDENCE)])
        self.assertEqual((verdict["verdict"], verdict["acs"], verdict["posted_holds"]),
                         ("owner-checks", ["AC3"], [41]))

    def test_a_posted_check_running_another_script_invocation_is_script_checks(self):
        script = {**EVIDENCE, "run": {"script": "scripts/check.sh", "args": ["a"]}}
        other = {**script, "run": {"script": "scripts/check.sh", "args": ["b"]}}
        verdict = gate(written=written(script), posted=[fence(41, other)])
        self.assertEqual((verdict["verdict"], verdict["acs"], verdict["posted_holds"]),
                         ("script-checks", ["AC2"], [41]))

    def test_a_posted_own_fence_checking_a_note_is_note_checks(self):
        note = {**EVIDENCE, "ac": "AC3"}
        verdict = gate([*CRITERIA, criterion(3, "note")], posted=[fence(41, EVIDENCE, note)])
        self.assertEqual((verdict["verdict"], verdict["acs"]), ("note-checks", ["AC3"]))

    def test_a_posted_own_fence_missing_an_open_criterion_is_missing_checks_unless_a_child_fence_of_the_merge_holds_the_human_one(self):
        arguments = {"criteria": HUMAN_CRITERIA, "written": written(EVIDENCE, ASK), "blocks": [50]}
        own = fence(41, EVIDENCE)
        verdict = gate(**arguments, posted=[own])
        self.assertEqual((verdict["verdict"], verdict["acs"]), ("missing-checks", ["AC3"]))
        child = fence(50, ASK)
        self.assertEqual(gate(**arguments, posted=[own, child])["verdict"], "ready")
        elsewhere = fence(50, ASK, merge="b" * 40)
        self.assertEqual(gate(**arguments, posted=[own, elsewhere])["verdict"], "missing-checks")

    def test_gate_refusals_come_in_the_programs_order(self):
        criteria = [criterion(1, "code"), criterion(2, "evidence"), criterion(3, "evidence"),
                    criterion(4, "evidence")]
        owner = {**ASK, "ac": "AC2"}
        outside = {**EVIDENCE, "ac": "AC3", "run": {"command": "deploy"}}
        fine = {**EVIDENCE, "ac": "AC4"}
        verdict = gate(criteria, written=written(owner, outside))
        self.assertEqual((verdict["verdict"], verdict["acs"]), ("missing-checks", ["AC4"]))
        verdict = gate(criteria, written=written(owner, outside, fine))
        self.assertEqual((verdict["verdict"], verdict["acs"]), ("human-checks", ["AC2"]))
        verdict = gate(criteria, written=written(EVIDENCE, outside, fine))
        self.assertEqual((verdict["verdict"], verdict["acs"]), ("unattended", ["AC3"]))

    def test_gate_drops_the_criteria_the_look_approval_answers(self):
        self.assertEqual(gate(answered=["ac2"], written=[]),
                         {"verdict": "ready", "block": None, "split": [], "held": []})

    def test_gate_splits_human_criteria_only_when_the_issue_blocks_another(self):
        arguments = {"criteria": HUMAN_CRITERIA, "written": written(EVIDENCE, ASK)}
        split = gate(**arguments, blocks=[50])
        self.assertEqual(split["split"], [{"ac": "AC3", "block": {"v": 1, "merge": MERGE, "checks": [ASK]}}])
        self.assertEqual(split["block"], {"v": 1, "merge": MERGE, "checks": [EVIDENCE]})
        whole = gate(**arguments, blocks=[])
        self.assertEqual(whole["split"], [])
        self.assertEqual(whole["block"], {"v": 1, "merge": MERGE, "checks": [EVIDENCE, ASK]})

    def test_gate_block_is_none_when_every_open_criterion_is_split(self):
        verdict = gate([criterion(1, "code"), criterion(3, "human", "taste")], written=written(ASK), blocks=[50])
        self.assertEqual((verdict["verdict"], verdict["block"], verdict["held"]), ("ready", None, []))
        self.assertEqual([entry["ac"] for entry in verdict["split"]], ["AC3"])


class WrittenTest(unittest.TestCase):
    def test_parse_written_drops_an_entry_that_is_not_a_json_object(self):
        entries = [{"ac": "AC2", "check": json.dumps(EVIDENCE)}, {"ac": "AC3", "check": "not json"},
                   {"ac": "AC4", "check": "[1]"}]
        self.assertEqual(holding.parse_written(entries), [EVIDENCE])

    def test_parse_written_drops_a_check_that_is_not_strict_json(self):
        nonfinite = json.dumps(EVIDENCE)[:-1] + ', "expect": NaN}'
        repeated = json.dumps(EVIDENCE)[:-1] + ', "run": {"command": "lint"}}'
        entries = [{"ac": "AC2", "check": nonfinite}, {"ac": "AC2", "check": repeated}]
        self.assertEqual(holding.parse_written(entries), [])
        self.assertEqual(gate(written=entries)["verdict"], "missing-checks")


class StaleTest(unittest.TestCase):
    def test_stale_names_a_child_fence_or_an_own_fence_with_results(self):
        arguments = {"answered": ["AC2"], "issue": 41, "criteria": HUMAN_CRITERIA}
        child = fence(50, EVIDENCE)
        own = fence(41, EVIDENCE)
        self.assertEqual(holding.stale([child], **arguments), [{**child, "acs": ["AC2"]}])
        self.assertEqual(holding.stale([own], **arguments), [])
        recorded = fence(41, EVIDENCE, results=True)
        self.assertEqual(holding.stale([recorded], **arguments), [{**recorded, "acs": ["AC2"]}])

    def test_stale_names_an_own_fence_without_results_when_nothing_is_left_to_hold(self):
        entry = fence(41, EVIDENCE)
        self.assertEqual(holding.stale([entry], ["AC2"], 41, CRITERIA), [{**entry, "acs": ["AC2"]}])


    def test_a_posted_check_whose_ac_is_not_a_string_names_no_criterion(self):
        for check in ({"ac": []}, {"ac": None}, {"ac": 3}, {"kind": "evidence"}):
            with self.subTest(check=check):
                entry = fence(50, check, EVIDENCE)
                self.assertEqual(holding.stale([entry], ["AC2"], 41, HUMAN_CRITERIA),
                                 [{**entry, "acs": ["AC2"]}])
                self.assertEqual(holding.stale([fence(50, check)], ["AC2"], 41, HUMAN_CRITERIA), [])


class LookStatusTest(unittest.TestCase):
    """`look_status` runs `look-approval status` as a child of this interpreter and reads the one line it prints. The
    child's `subprocess.run` is answered here by `look_approval.main` in this process, over the fake forge."""

    SLUG, ISSUE, PR, HEAD = "octo/widgets", 7, 12, "1a2b3c4" + "d" * 33

    def setUp(self):
        self.forge = ForgeWorld(self)
        self.children: list[tuple[list[str], dict]] = []
        self.fault: BaseException | None = None
        patch = mock.patch.object(holding, "subprocess", SimpleNamespace(
            run=self.child, TimeoutExpired=subprocess.TimeoutExpired, DEVNULL=subprocess.DEVNULL))
        patch.start()
        self.addCleanup(patch.stop)

    def child(self, argv, **kwargs):
        self.children.append((argv, kwargs))
        if self.fault is not None:
            raise self.fault
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = look_approval.main(argv[argv.index("agent_tools.delivery.look_approval") + 1:])
        return subprocess.CompletedProcess(argv, code, out.getvalue(), "")

    def seed(self, comments, body=MARKED_BODY) -> None:
        self.forge.comment_store(self.SLUG, self.ISSUE, comments)
        self.forge.respond_json("gh", ISSUE_ARGV, {"number": self.ISSUE, "body": body})

    def status(self) -> dict:
        return holding.look_status(repo=self.SLUG, issue=self.ISSUE, pr=self.PR, head=self.HEAD, merge=MERGE)

    def test_the_status_of_the_head_is_the_line_of_the_look_approval_child_run_without_a_forge_token(self):
        self.seed([comment(5, look_marker.approval_body(self.ISSUE, self.PR, self.HEAD, "approved", "m1"))])

        approved = self.status()

        self.assertEqual((approved["verdict"], approved["comment_id"], approved["answer"]), ("approved", 5, "approved"))
        argv, kwargs = self.children[0]
        self.assertEqual(argv, [*sibling_argv("delivery.look_approval"), "status", "--repo", self.SLUG, "--issue", "7",
                                "--pr", "12", "--head", self.HEAD, "--merge-commit", MERGE])
        self.assertEqual(os.environ["GITHUB_TOKEN"], "harness-token")  # the world gives this process one
        self.assertNotIn("GITHUB_TOKEN", kwargs["env"])
        self.assertNotIn("GH_TOKEN", kwargs["env"])
        self.assertEqual(kwargs["timeout"], holding.LOOK_TIMEOUT)
        self.seed([])
        self.assertEqual(self.status()["verdict"], "needed")
        self.seed([], body="## Acceptance criteria\n\n- [ ] [code] greet() exists\n")
        self.assertEqual(self.status()["verdict"], "unmarked")

    def test_a_child_that_cannot_run_or_prints_no_verdict_is_a_failure_naming_why(self):
        self.seed([])
        for name, fault, transient in (("a timeout", subprocess.TimeoutExpired(["x"], 1), True),
                                       ("a missing interpreter", OSError("no such file"), False)):
            with self.subTest(name):
                self.fault = fault
                with self.assertRaises(landing.Failure) as raised:
                    self.status()
                self.assertEqual((raised.exception.code, raised.exception.transient), ("look_status_failed", transient))
        self.fault = None
        self.forge.respond("gh", ISSUE_ARGV, exit=1, stderr="boom")
        with self.assertRaises(landing.Failure) as raised:
            self.status()
        self.assertEqual(raised.exception.code, "gh_failed")  # the child's own error line names the fault


class TextTest(unittest.TestCase):
    def test_hold_body_holds_one_fence_that_parses_back_to_the_block(self):
        block = holding.block_of([EVIDENCE], MERGE)
        body = holding.hold_body(7, MERGE, [{"id": "AC2", "kind": "evidence", "text": "proof"}], block)
        self.assertEqual(body.count("```verify"), 1)
        self.assertEqual(verify_block.parse_block(body), (block, []))

    def test_hold_body_keeps_a_command_checks_arguments(self):
        block = holding.block_of([QUERY], MERGE)
        body = holding.hold_body(7, MERGE, [{"id": "AC2", "kind": "evidence", "text": "proof"}], block)
        parsed, errors = verify_block.parse_block(body)
        self.assertEqual(errors, [])
        self.assertEqual(parsed["checks"][0]["run"]["args"], ["relay-outcomes", "24"])

    def test_split_body_starts_with_the_identity_line(self):
        block = holding.block_of([ASK], MERGE)
        title, body = holding.split_body(41, 7, MERGE, criterion(3, "human", "taste"), block)
        self.assertEqual(body.split("\n")[0], holding.split_line(41, "AC3", MERGE))
        self.assertEqual(holding.split_line(41, "AC3", MERGE), f"Split from #41: AC3 after the merge {MERGE}.")
        self.assertIn("taste", title)
        self.assertEqual(verify_block.parse_block(body), (block, []))


if __name__ == "__main__":
    unittest.main()
