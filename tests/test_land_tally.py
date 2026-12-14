"""Contract tests for `land_tally` (`agent_tools.delivery.land_tally`): the counts a landing reads from its ledger.

The rules are pure functions of transitions and lock answers; the ledger readers run against runs made with
`engine_ledger` under a temporary `HOME`.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_ledger, land_tally

from .land_ledger_support import AT, LedgerMaker

TIER = "fast"


def answer(position: int, waited_s: int = 3000) -> dict:
    return {"verdict": "land-contended", "waited_s": waited_s, "position": position}


class LockBudgetTest(unittest.TestCase):
    def test_a_fourth_wait_that_ended_behind_others_is_spent(self):
        a = {"verdict": "land-contended", "waited_s": 3000, "position": 2}
        self.assertIs(land_tally.lock_budget([[a, a, a]]), True)
        self.assertIs(land_tally.lock_budget([[a, a, a, a]]), False)

    def test_a_wait_that_ended_first_in_line_spends_no_retry(self):
        p2, p1 = answer(2), answer(1)
        self.assertIs(land_tally.lock_budget([[p2, p2, p2, p1]]), True)
        self.assertIs(land_tally.lock_budget([[p2, p2, p2, p1, p2]]), False)

    def test_a_better_place_spends_no_retry(self):
        places = [answer(position) for position in (4, 3, 2, 2, 2)]
        self.assertIs(land_tally.lock_budget([places]), True)
        self.assertIs(land_tally.lock_budget([places + [answer(2)]]), False)

    def test_six_hours_of_waiting_is_spent_whatever_the_retries(self):
        self.assertIs(land_tally.lock_budget([[answer(1)] * 6]), True)
        self.assertIs(land_tally.lock_budget([[answer(1)] * 7]), False)
        self.assertIs(land_tally.lock_budget([[answer(1, waited_s=10)] * 7]), False)

    def test_the_ceiling_spans_runs_of_waits_and_the_retry_count_does_not(self):
        p2 = answer(2)
        self.assertIs(land_tally.lock_budget([[p2, p2, p2], [p2]]), True)
        self.assertIs(land_tally.lock_budget([[p2] * 3, [p2] * 4]), False)


class PendingTest(unittest.TestCase):
    def test_three_pending_reads_before_the_lock_are_spent(self):
        self.assertIs(land_tally.pending_spent([("gate", "pending")] * 2), False)
        self.assertIs(land_tally.pending_spent([("gate", "pending")] * 3), True)

    def test_a_non_pending_read_before_the_lock_resets_the_count(self):
        trans = [("gate", "pending"), ("gate", "pending"), ("gate", "red"), ("gate", "pending")]
        self.assertIs(land_tally.pending_spent(trans), False)

    def test_pending_reads_under_the_lock_are_never_reset(self):
        trans = [("lock", "held"), ("gate", "pending"), ("gate", "green"), ("gate", "pending"),
                 ("retake", "pending")]
        self.assertIs(land_tally.pending_spent(trans), True)

    def test_a_release_moves_the_count_back_to_the_reads_before_the_lock(self):
        trans = [("lock", "held"), ("gate", "pending"), ("fix-unlock", "released"), ("gate", "pending"),
                 ("gate", "pending")]
        self.assertIs(land_tally.pending_spent(trans), False)


class StoredLintVerdictTest(unittest.TestCase):
    """A ledger an ended trial wrote: a lint step's `held` verdict is the lint's, never the lock's."""

    TRANS = [("lock", "held"), ("gate", "pending"), ("fix-unlock", "released"), ("ci-mechanical", "held")]

    def test_a_held_lint_verdict_after_a_release_leaves_the_lock_free(self):
        self.assertIs(land_tally.held(self.TRANS), False)
        self.assertIs(land_tally.held(self.TRANS[:1] + [("merge-mechanical", "held")]), True)

    def test_a_held_lint_verdict_after_a_release_counts_no_lock_for_the_pending_reads(self):
        trans = self.TRANS + [("gate", "pending")] * 2
        self.assertIs(land_tally.pending_spent(trans), False)
        self.assertIs(land_tally.pending_spent(trans + [("gate", "pending")]), True)


class StaleTest(unittest.TestCase):
    def test_only_the_first_red_after_a_rerun_is_stale_eligible(self):
        rerun = [("ci-fixed", "unchanged"), ("gate", "pending"), ("gate", "red")]
        self.assertIs(land_tally.stale_eligible(rerun), True)
        self.assertIs(land_tally.stale_eligible(rerun + [("stale", "real"), ("gate", "red")]), False)
        self.assertIs(land_tally.stale_eligible([("gate", "red")]), False)
        answered = [("ci-fixed", "silent"), ("gate", "pending"), ("stale", "real"), ("gate", "red")]
        self.assertIs(land_tally.stale_eligible(answered), False)

    def test_a_forge_required_red_after_a_green_gate_read_is_the_first_poll_after_a_rerun(self):
        look = [("ci-fixed", "unchanged"), ("gate", "green"), ("required", "red")]
        self.assertIs(land_tally.stale_eligible(look), True)
        pending = [("ci-fixed", "silent"), ("gate", "pending"), ("gate", "green"), ("required", "pending"),
                   ("gate", "green"), ("required", "red")]
        self.assertIs(land_tally.stale_eligible(pending), True)
        self.assertIs(land_tally.stale_eligible(look + [("gate", "green"), ("required", "red")]), False)
        self.assertIs(land_tally.stale_eligible([("ci-fixed", "unchanged"), ("gate", "green")]), False)


class UnpassedMergeTest(LedgerMaker, unittest.TestCase):
    """`unpassed_merges`: the merges a landing review read and no review pass of their run settled (issue 2389)."""

    M1, M2 = "1" * 40, "2" * 40
    FINDINGS = {"verdict": "findings", "findings": [
        {"severity": "important", "file": "a.py:1", "failing_input": "x", "finding": "f"}]}
    PASS = {"verdict": "pass", "findings": []}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patch = mock.patch.dict(os.environ, {"HOME": tmp.name})
        patch.start()
        self.addCleanup(patch.stop)
        self.use_home(Path(tmp.name))

    def attempt(self, procedure: str = "land-attempt") -> tuple[str, Path]:
        root = self.run_of("deliver")
        child = self.run_of(procedure, parent=root)
        self.call(root, child)
        return f"host-a/{root.name}", child

    def read(self, run: Path, merge: str, visit: int = 1) -> None:
        self.visit(run, "merge-of", visit, "review", {"verdict": "review", "merge_commit": merge, "head": merge})

    def test_a_merge_of_review_with_findings_names_its_merge(self):
        holder, run = self.attempt()
        self.read(run, self.M1)
        self.visit(run, "merge-review", 1, "findings", self.FINDINGS)

        self.assertEqual(land_tally.unpassed_merges(holder), [self.M1])

    def test_a_stored_merge_mechanical_hold_settles_the_merge_its_run_read(self):
        holder, run = self.attempt()
        self.read(run, self.M1)
        self.visit(run, "merge-mechanical", 1, "held", {"verdict": "held"})

        self.assertEqual(land_tally.unpassed_merges(holder), [])

    def test_a_merge_rereview_pass_after_findings_names_no_merge(self):
        holder, run = self.attempt()
        self.read(run, self.M1)
        self.visit(run, "merge-review", 1, "findings", self.FINDINGS)
        self.visit(run, "merge-rereview", 1, "pass", self.PASS)

        self.assertEqual(land_tally.unpassed_merges(holder), [])

    def test_a_later_look_runs_refused_merge_is_named_after_an_attempts_pass(self):
        holder, run = self.attempt()
        self.read(run, self.M1)
        self.visit(run, "merge-review", 1, "pass", self.PASS)
        root = Path(self.home / ".agents" / "state" / "engine" / "runs" / holder.partition("/")[2])
        look = self.run_of("look", parent=root)
        self.call(root, look, 2)
        self.read(look, self.M2)
        self.visit(look, "merge-review", 1, "findings", self.FINDINGS)

        self.assertEqual(land_tally.unpassed_merges(holder), [self.M2])

    def test_a_later_refusal_keeps_the_earlier_one_and_a_pass_settles_only_its_own_merge(self):
        holder, run = self.attempt()
        self.read(run, self.M1)
        self.visit(run, "merge-review", 1, "findings", self.FINDINGS)
        root = Path(self.home / ".agents" / "state" / "engine" / "runs" / holder.partition("/")[2])
        look = self.run_of("look", parent=root)
        self.call(root, look, 2)
        self.read(look, self.M2)
        self.visit(look, "merge-review", 1, "findings", self.FINDINGS)

        self.assertEqual(land_tally.unpassed_merges(holder), [self.M1, self.M2])

        self.visit(look, "merge-rereview", 1, "pass", self.PASS)

        self.assertEqual(land_tally.unpassed_merges(holder), [self.M1])

    def test_a_held_refusal_is_the_first_unpassed_merge_the_target_holds_and_a_missing_one_is_held_by_nothing(self):
        holder, run = self.attempt()
        self.read(run, self.M1)
        self.visit(run, "merge-review", 1, "findings", self.FINDINGS)
        root = Path(self.home / ".agents" / "state" / "engine" / "runs" / holder.partition("/")[2])
        look = self.run_of("look", parent=root)
        self.call(root, look, 2)
        self.read(look, self.M2)
        self.visit(look, "merge-review", 1, "findings", self.FINDINGS)

        def git(held: set[str], missing: set[str], broken: bool = False):
            def run_git(*args: str) -> tuple[int, str]:
                if args[0] == "rev-parse":  # `rev-parse --verify --quiet <merge>^{commit}`: 1 when the object is gone
                    return (1 if args[-1].removesuffix("^{commit}") in missing else 0), ""
                if broken:
                    return 128, "fatal: not a git repository"
                return (0 if args[2] in held else 1), ""  # `merge-base --is-ancestor <merge> <target>`
            return run_git

        self.assertEqual(land_tally.held_refusal(holder, git({self.M2}, set()), "HEAD"), self.M2)
        self.assertIsNone(land_tally.held_refusal(holder, git({self.M1, self.M2}, {self.M1, self.M2}), "HEAD"))
        self.assertEqual(land_tally.held_refusal(holder, git({self.M1, self.M2}, {self.M1}), "HEAD"), self.M2)
        with self.assertRaises(land_tally.TallyError) as caught:
            land_tally.held_refusal(holder, git(set(), set(), broken=True), "HEAD")
        self.assertEqual(caught.exception.code, "git_failed")

    def answer_round(self, holder: str, *outcomes: str, merge: str | None = None, sent: bool = True) -> Path:
        """A `land-answer` round of the delivery (a granted or answered round after a refused merge's stop) whose
        placement named `merge`, whose review passed (its stored prompt holding `merge` when `sent`, as the engine
        stores what it sent) and whose `answer-graded` visits answered `outcomes` in order."""
        (self.procedures / "land-answer.json").write_text("{}", encoding="utf-8")
        root = Path(self.home / ".agents" / "state" / "engine" / "runs" / holder.partition("/")[2])
        answer = self.run_of("land-answer", parent=root)
        self.call(root, answer, 2)
        self.visit(answer, "answer-placed", 1, "placed", {"verdict": "placed", "merge": merge})
        self.visit(answer, "answer-review", 1, "pass", {"verdict": "pass", "findings": []})
        (answer / "sessions").mkdir(exist_ok=True)
        (answer / "sessions" / "answer-review.1.prompt.md").write_text(
            f"git diff {merge}^1 {merge}" if sent else "git diff the merge", encoding="utf-8")
        for visit, outcome in enumerate(outcomes, 1):
            self.visit(answer, "answer-graded", visit, outcome, {"verdict": outcome})
        return answer

    def test_an_answer_rounds_clear_settles_the_merge_its_placement_named_and_a_finding_or_no_round_settles_none(self):
        holder, run = self.attempt()
        self.read(run, self.M1)
        self.visit(run, "merge-review", 1, "findings", self.FINDINGS)
        self.answer_round(holder, "findings", merge=self.M1)

        self.assertEqual(land_tally.unpassed_merges(holder), [self.M1])

        self.answer_round(holder, "clear", merge=self.M1)

        self.assertEqual(land_tally.unpassed_merges(holder), [])

    def test_an_answer_rounds_clear_settles_only_the_merge_its_placement_named_of_two_refused_merges(self):
        holder, run = self.attempt()
        self.read(run, self.M1)
        self.visit(run, "merge-review", 1, "findings", self.FINDINGS)
        root = Path(self.home / ".agents" / "state" / "engine" / "runs" / holder.partition("/")[2])
        look = self.run_of("look", parent=root)
        self.call(root, look, 2)
        self.read(look, self.M2)
        self.visit(look, "merge-review", 1, "findings", self.FINDINGS)

        self.answer_round(holder, "clear", merge=self.M1)  # the placement named the earlier one, not the latest

        self.assertEqual(land_tally.unpassed_merges(holder), [self.M2])

    def test_an_answer_rounds_clear_settles_the_merge_its_placement_named_past_the_next_land_attempt(self):
        def git(held: str):
            return lambda *args: ((0 if args[2] == held else 1) if args[0] == "merge-base" else 0, "")

        cases = {"cleared, naming the refused merge": ("clear", self.M1, self.M1, []),
                 "findings": ("findings", self.M1, self.M1, [self.M1]),
                 "naming another merge": ("clear", self.M1, self.M2, [self.M2])}
        for label, (outcome, named, refused, left) in cases.items():
            with self.subTest(label):
                holder, run = self.attempt()
                self.read(run, refused)
                self.visit(run, "merge-review", 1, "findings", self.FINDINGS)
                self.answer_round(holder, outcome, merge=named)
                root = Path(self.home / ".agents" / "state" / "engine" / "runs" / holder.partition("/")[2])
                later = self.run_of("land-attempt", parent=root)
                self.call(root, later, 3)  # the round is stale now: a later attempt follows it

                self.assertEqual(land_tally.unpassed_merges(holder), left)
                self.assertEqual(land_tally.held_refusal(holder, git(refused), "HEAD"), (left or [None])[0])

    def test_an_answer_rounds_clear_settles_nothing_when_its_review_was_never_sent_the_merge(self):
        holder, run = self.attempt()
        self.read(run, self.M1)
        self.visit(run, "merge-review", 1, "findings", self.FINDINGS)
        self.answer_round(holder, "clear", merge=self.M1, sent=False)  # a delivery started before the merge input

        self.assertEqual(land_tally.unpassed_merges(holder), [self.M1])

    def test_a_review_result_without_a_merge_commit_is_unreadable(self):
        holder, run = self.attempt()
        self.visit(run, "merge-of", 1, "review", {"verdict": "review"})

        with self.assertRaises(land_tally.TallyError) as caught:
            land_tally.unpassed_merges(holder)
        self.assertEqual(caught.exception.code, "ledger_unreadable")

    def test_each_route_that_ends_a_refused_review_at_land_keeps_its_merge_named(self):
        routes = {"merge-fixes error": [("merge-fixes", "error")],
                  "merge-fixes refused": [("merge-fixes", "refused")],
                  "merge-fixed error": [("merge-fixes", "fix"), ("merge-fix", "done"), ("merge-fixed", "error")],
                  "merge-fixed refused": [("merge-fixes", "fix"), ("merge-fix", "done"), ("merge-fixed", "refused")]}
        for route, steps in routes.items():
            with self.subTest(route):
                holder, run = self.attempt()
                self.read(run, self.M1)
                self.visit(run, "merge-review", 1, "findings", self.FINDINGS)
                for step, outcome in steps:
                    self.visit(run, step, 1, outcome, {})

                self.assertEqual(land_tally.unpassed_merges(holder), [self.M1])


class LedgerTest(LedgerMaker, unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patch = mock.patch.dict(os.environ, {"HOME": tmp.name})
        patch.start()
        self.addCleanup(patch.stop)
        self.use_home(Path(tmp.name))

    def test_the_delivery_runs_are_the_root_then_each_called_run_and_its_descendants(self):
        root, l1, a1, l2, a2 = self.delivery()
        self.assertEqual(land_tally.delivery_runs("host-a/" + root.name), [root, l1, a1, l2, a2])
        self.assertEqual(land_tally.attempts("host-a/" + root.name), [a1, a2])
        self.assertEqual(land_tally.current("host-a/" + root.name), a2)

    def test_the_review_fallback_is_the_newest_independent_results_fallback(self):
        root = self.run_of("deliver")
        direct = self.run_of("direct", parent=root)
        self.call(root, direct)
        fallback = {"reason": "runtime: usage limit", "reviewer": "claude", "role": "reviewer"}
        clean = {"verdict": "pass", "findings": [], "detail": "no findings", "raw_summary": "scope: full"}
        self.visit(direct, "lite-independent", 1, "pass", dict(clean, fallback=fallback))

        self.assertEqual(land_tally.review_fallback("host-a/" + root.name), fallback)

        self.visit(direct, "full-independent", 1, "pass", clean)

        self.assertIsNone(land_tally.review_fallback("host-a/" + root.name))

    def test_looked_is_whether_the_delivery_has_a_look_run(self):
        root, _, _, _, _ = self.delivery()
        self.assertIs(land_tally.looked("host-a/" + root.name), False)
        marked = self.run_of("deliver")
        self.call(marked, self.run_of("look", parent=marked))
        self.assertIs(land_tally.looked("host-a/" + marked.name), True)

    def test_answer_read_is_false_while_the_standing_answer_is_unread_and_true_once_a_step_read_it(self):
        root = self.run_of("deliver")
        holder = "host-a/" + root.name
        self.assertIs(land_tally.answer_read(holder), True)  # no answered continue
        engine_ledger.append_event(root, {"event": "stop_reached", "at": AT, "step": "looking", "stop": "look-fix",
                                          "need": "owner-decision"})
        engine_ledger.append_event(root, {"event": "run_continued", "at": AT, "step": "looking",
                                             "answer": "Keep it.\n"})
        look = self.run_of("look", parent=root)
        self.call(root, look)

        self.assertIs(land_tally.answer_read(holder), False)

        engine_ledger.append_event(look, {"event": "process_started", "at": AT, "step": "answer-fix", "visit": 1,
                                          "pid": 1, "started": AT, "answered": True})

        self.assertIs(land_tally.answer_read(holder), True)

    def test_a_commit_is_unreviewed_until_a_review_of_its_kind_passes(self):
        cases = (
            ("look", [("ci-fixed", "committed")], True),
            ("look", [("ci-fixed", "committed"), ("ci-review", "findings")], True),
            ("look", [("ci-fixed", "committed"), ("ci-review", "pass"), ("prepare", "unverified")], False),
            ("land-attempt", [("merge-of", "review"), ("merge-review", "pass")], False),
            ("land-attempt", [("merge-of", "review"), ("merge-review", "findings"), ("merge-fixed", "committed"),
                              ("merge-rereview", "findings")], True),
            ("look", [("owner-fixed", "committed"), ("owner-graded", "clear")], False),
            ("look", [("answer-fixed", "committed")], True),
            ("look", [("answer-fixed", "committed"), ("answer-review", "pass")], True),
            ("look", [("answer-fixed", "committed"), ("answer-review", "pass"), ("answer-graded", "findings")], True),
            ("look", [("answer-fixed", "committed"), ("answer-review", "pass"), ("answer-graded", "clear")], False),
            ("look", [("answer-fixed", "error")], True),
            ("look", [("answer-fixed", "refused")], True),
            ("look", [("answer-fixed", "exhausted")], True),
            ("look", [("answer-fixed", "error"), ("answer-graded", "clear")], False),
            ("look", [("answer-fixed", "committed"), ("answer-graded", "findings"), ("answer-fixed", "unchanged")],
             True),
            ("look", [("merge-of", "clean")], False),
            ("verify", [("fixed", "done")], True),
            ("verify", [("fixed", "unrelated")], True),
            ("verify", [("fixed", "done"), ("round", "passed")], False),
        )
        self.check_unreviewed(cases)

    def test_an_answer_fix_is_unreviewed_by_the_answer_flag_alone(self):
        """`answer_unreviewed` follows the answer fix and its `answer-graded` `clear`, and no other kind's commit."""
        cases = (
            ("look", [("answer-fixed", "committed")], True),
            ("look", [("answer-fixed", "error")], True),
            ("look", [("answer-fixed", "committed"), ("answer-graded", "findings")], True),
            ("look", [("answer-fixed", "committed"), ("answer-graded", "clear")], False),
            ("look", [("answer-fixed", "unchanged")], False),
            ("look", [("answer-fix", "done"), ("answer-fixed", "unchanged")], False),
            ("look", [("answer-fix", "done"), ("answer-fix", "done"), ("answer-fixed", "unchanged")], True),
            ("look", [("answer-fix", "done"), ("answer-fix", "done"), ("answer-fixed", "unchanged"),
                      ("answer-graded", "clear")], False),
            ("look", [("ci-fixed", "committed")], False),
            ("look", [("owner-fixed", "committed")], False),
            ("land-attempt", [("merge-of", "moved")], False),
            ("verify", [("fixed", "done")], False),
            ("verify", [("fixed", "unrelated")], False),
        )
        for procedure, visits, want in cases:
            with self.subTest(procedure=procedure, visits=visits):
                root = self.run_of("deliver")
                run = self.run_of(procedure, parent=root)
                self.call(root, run)
                for at, (step, outcome) in enumerate(visits):
                    self.visit(run, step, 1 + sum(1 for earlier, _ in visits[:at] if earlier == step), outcome, {})
                self.assertIs(land_tally.answer_unreviewed("host-a/" + root.name), want)

    def test_an_answer_review_is_owed_for_every_unreviewed_commit_it_can_settle_and_not_for_a_verify_fix(self):
        """`answer_owed`: an answer, owner, check or merge fix commit (and a moved merge) is settled by `answer-graded`
        `clear`; a verify fix is settled only by its own round, so a verify-only flag owes the answer no review."""
        cases = (
            ("look", [("answer-fixed", "committed")], True),
            ("look", [("owner-fixed", "committed")], True),
            ("look", [("ci-fixed", "committed")], True),
            ("land-attempt", [("merge-of", "moved")], True),
            ("look", [("owner-fixed", "committed"), ("answer-graded", "clear")], False),
            ("verify", [("fixed", "done")], False),
            ("verify", [("fixed", "unrelated")], False),
        )
        for procedure, visits, want in cases:
            with self.subTest(procedure=procedure, visits=visits):
                root = self.run_of("deliver")
                run = self.run_of(procedure, parent=root)
                self.call(root, run)
                for at, (step, outcome) in enumerate(visits):
                    self.visit(run, step, 1 + sum(1 for earlier, _ in visits[:at] if earlier == step), outcome, {})
                self.assertIs(land_tally.answer_owed("host-a/" + root.name), want)

    def test_a_re_entered_answer_fix_that_changed_nothing_over_an_empty_range_lowers_the_answer_flag(self):
        """A cut fix re-entered and checked `unchanged` over a placement whose base is its head holds no answer commit:
        the flag its re-entry raised is lowered. A placement with another base, or none, keeps it raised."""
        base, other = "b" * 40, "c" * 40
        cases = (
            ({"base": base, "head": base}, False),
            ({"base": base, "head": other}, True),
            ({}, True),
        )
        for placement, want in cases:
            with self.subTest(placement=placement):
                root = self.run_of("deliver")
                run = self.run_of("look", parent=root)
                self.call(root, run)
                at = 0
                for step, outcome, result in (("answer-placed", "placed", placement), ("answer-fix", "done", {}),
                                              ("answer-placed", "placed", placement), ("answer-fix", "done", {}),
                                              ("answer-fixed", "unchanged", {})):
                    at += 1
                    visit = 1 + (at > 2 and step in ("answer-placed", "answer-fix"))
                    self.visit(run, step, visit, outcome, result)
                self.assertIs(land_tally.answer_unreviewed("host-a/" + root.name), want)

    def test_an_answer_fix_is_pending_from_its_entry_until_the_answer_fixed_check_took_a_transition(self):
        """A run cut after the fixer started and before `answer-fixed` recorded its verdict leaves the fix pending."""
        cases = (
            ([], False),
            ([("enter", "answer-fix")], True),
            ([("visit", "answer-fix", "done")], True),
            ([("visit", "answer-fix", "done"), ("visit", "answer-fixed", "committed")], False),
            ([("visit", "answer-fix", "done"), ("visit", "answer-fixed", "not-done")], False),
            ([("visit", "answer-fix", "done"), ("visit", "answer-fixed", "committed"), ("enter", "answer-fix")], True),
        )
        for visits, want in cases:
            with self.subTest(visits=visits):
                root = self.run_of("deliver")
                run = self.run_of("look", parent=root)
                self.call(root, run)
                for kind, step, *outcome in visits:
                    (self.enter(run, step) if kind == "enter" else self.visit(run, step, 1, outcome[0], {}))
                self.assertIs(land_tally.answer_fix_pending("host-a/" + root.name), want)

    def test_the_commit_a_moved_relook_covered_is_held_until_a_look_read_passes_it(self):
        """The `commit` of the latest `answer-fixed` result is kept while the look's last re-entry read of it stopped
        `moved`: a `looked` that stopped `moved` leaves it held, any other `looked` or `relooked` outcome frees it."""
        fixed = ("answer-fixed", "committed", {"commit": "a" * 40})
        cases = (
            ([fixed], None),
            ([fixed, ("relooked", "first", {})], None),
            ([fixed, ("relooked", "moved", {})], "a" * 40),
            ([fixed, ("relooked", "moved", {}), ("looked", "moved", {})], "a" * 40),
            ([fixed, ("relooked", "moved", {}), ("looked", "first", {})], None),
            ([fixed, ("relooked", "moved", {}), ("looked", "open", {})], None),
            ([fixed, ("relooked", "moved", {}), ("answer-fixed", "committed", {"commit": "b" * 40}),
              ("relooked", "moved", {})], "b" * 40),
            ([fixed, ("relooked", "moved", {}), ("answer-fixed", "committed", {"commit": "b" * 40}),
              ("relooked", "first", {})], None),
        )
        for visits, want in cases:
            with self.subTest(visits=[(step, outcome) for step, outcome, _ in visits]):
                root = self.run_of("deliver")
                run = self.run_of("look", parent=root)
                self.call(root, run)
                seen: dict[str, int] = {}
                for step, outcome, result in visits:
                    seen[step] = seen.get(step, 0) + 1
                    self.visit(run, step, seen[step], outcome, result)
                self.assertEqual(land_tally.moved_commit("host-a/" + root.name), want)

    def test_a_fix_that_stopped_where_it_may_have_committed_is_unreviewed_until_a_review_passes(self):
        """`untested`, `not-done` and `silent` of a fix step raise the flag a `committed` one does; `unchanged`
        made no commit."""
        cases = [(proc, [(step, outcome)], True)
                 for proc, step in (("look", "owner-fixed"), ("look", "ci-fixed"), ("land-attempt", "merge-fixed"),
                                    ("look", "answer-fixed"))
                 for outcome in ("untested", "not-done", "silent")]
        cases += [
            ("look", [("owner-fixed", "untested"), ("owner-fixed", "committed"), ("owner-graded", "clear")], False),
            ("look", [("owner-fixed", "unchanged")], False),
            ("look", [("answer-fixed", "unchanged")], False),
        ]
        self.check_unreviewed(cases)

    def test_a_merge_main_moved_past_is_unreviewed_until_a_clean_merge_or_a_review_settles_it(self):
        """A `moved` merge may hold a resolved conflict no review passed; a later `clean` merge-of grades every merge
        since the published head, so it settles that, but never a fix commit some other review owes."""
        cases = (
            ("land-attempt", [("merge-of", "moved")], True),
            ("land-attempt", [("merge-of", "moved"), ("merge-of", "clean")], False),
            ("land-attempt", [("merge-of", "moved"), ("merge-of", "review"), ("merge-review", "pass")], False),
            ("land-attempt", [("merge-of", "moved"), ("merge-of", "review")], True),
            ("land-attempt", [("ci-fixed", "committed"), ("merge-of", "moved"), ("merge-of", "clean")], True),
            ("land-attempt", [("merge-of", "review"), ("merge-of", "clean")], True),
        )
        self.check_unreviewed(cases)

    def test_a_stored_mechanical_fix_is_unreviewed_until_its_lint_held(self):
        """An ended trial's ledger: `ci-fixed`/`mechanical` raises the flag a failed or interrupted lint leaves up."""
        cases = (
            ("look", [("ci-fixed", "mechanical")], True),
            ("look", [("ci-fixed", "mechanical"), ("ci-mechanical", "findings")], True),
            ("look", [("ci-fixed", "mechanical"), ("ci-mechanical", "held")], False),
            ("land-attempt", [("merge-fixed", "mechanical")], True),
            ("land-attempt", [("merge-fixed", "mechanical"), ("merge-mechanical", "held")], False),
            ("land-attempt", [("merge-of", "review"), ("merge-mechanical", "held")], False),
        )
        self.check_unreviewed(cases)

    def check_unreviewed(self, cases) -> None:
        for procedure, visits, want in cases:
            with self.subTest(procedure=procedure, visits=visits):
                root = self.run_of("deliver")
                run = self.run_of(procedure, parent=root)
                self.call(root, run)
                for at, (step, outcome) in enumerate(visits):
                    self.visit(run, step, 1 + sum(1 for earlier, _ in visits[:at] if earlier == step), outcome, {})
                self.assertIs(land_tally.unreviewed("host-a/" + root.name), want)

    def test_a_passing_verify_run_does_not_review_a_rejected_ci_fix(self):
        root = self.run_of("deliver")
        look, verify = self.called(root, "look", 1), self.called(root, "verify", 2)
        self.visit(look, "ci-fixed", 1, "committed", {})
        self.visit(look, "ci-review", 1, "findings", {})
        self.visit(verify, "round", 1, "passed", {})
        self.assertIs(land_tally.unreviewed("host-a/" + root.name), True)
        self.visit(look, "ci-review", 2, "pass", {})
        self.assertIs(land_tally.unreviewed("host-a/" + root.name), False)

    def test_a_holder_with_no_run_or_no_attempt_is_a_tally_error(self):
        with self.assertRaises(land_tally.TallyError) as missing:
            land_tally.delivery_runs("host-a/9-20261124T090000Z-zzzz")
        self.assertEqual(missing.exception.code, "no_run")
        root = self.run_of("deliver")
        with self.assertRaises(land_tally.TallyError) as none:
            land_tally.current("host-a/" + root.name)
        self.assertEqual(none.exception.code, "no_attempt")

    def called(self, parent: Path, procedure: str, visit: int) -> Path:
        child = self.run_of(procedure, parent=parent)
        self.call(parent, child, visit)
        return child

    def test_the_current_run_is_the_last_look_or_attempt_run(self):
        root = self.run_of("deliver")
        holder = "host-a/" + root.name
        self.called(root, "land-attempt", 1)
        self.called(root, "verify", 2)
        look = self.called(root, "look", 3)
        self.assertEqual(land_tally.current(holder), look)
        only_verify = self.run_of("deliver")
        self.called(only_verify, "verify", 1)
        with self.assertRaises(land_tally.TallyError) as none:
            land_tally.current("host-a/" + only_verify.name)
        self.assertEqual(none.exception.code, "no_attempt")

    def test_a_land_answer_round_counts_until_a_later_land_attempt_and_prepare_and_looked_then_ignore_it(self):
        from agent_tools.delivery import landing
        (self.procedures / "land-answer.json").write_text("{}", encoding="utf-8")
        root = self.run_of("deliver")
        holder = "host-a/" + root.name
        attempt = self.called(root, "land-attempt", 1)
        round_run = self.called(root, "land-answer", 2)
        self.enter(round_run, "answer-fix")
        self.visit(round_run, "answer-fixed", 1, "committed", {})
        self.assertEqual((land_tally.current(holder), land_tally.unreviewed(holder),
                          land_tally.answer_unreviewed(holder), landing._owed(holder)),
                         (round_run, True, True, True))
        later = self.called(root, "land-attempt", 3)
        self.assertEqual((land_tally.current(holder), land_tally.unreviewed(holder),
                          land_tally.answer_unreviewed(holder), land_tally.answer_fix_pending(holder),
                          landing._owed(holder)),
                         (later, False, False, False, False))
        self.assertEqual(land_tally.counting(holder), [attempt, later])
        # A round with no attempt after it is unaffected by an earlier attempt, and a graded `clear` settles it.
        reviewed = self.run_of("deliver")
        self.called(reviewed, "land-attempt", 1)
        again = self.called(reviewed, "land-answer", 2)
        self.visit(again, "answer-fixed", 1, "committed", {})
        self.visit(again, "answer-graded", 1, "clear", {})
        self.assertIs(land_tally.unreviewed("host-a/" + reviewed.name), False)

    def test_a_ci_fix_entered_in_a_look_run_spends_the_deliverys_one_red_check_fix(self):
        root = self.run_of("deliver")
        look = self.called(root, "look", 1)
        self.enter(look, land_tally.CI_FIX)
        self.called(root, "land-attempt", 2)
        holder = "host-a/" + root.name
        self.assertEqual(land_tally.entered(land_tally.counting(holder), land_tally.CI_FIX), 1)

    def test_recorded_is_the_latest_result_of_the_last_run_that_has_one(self):
        root = self.run_of("deliver")
        first, second, third = (self.called(root, "look", number) for number in (1, 2, 3))
        self.visit(first, "opened", 1, "open", {"verdict": "open", "pr": 11})
        self.visit(second, "opened", 1, "open", {"verdict": "open", "pr": 12})
        self.visit(second, "answer", 1, "needed", {"verdict": "needed", "pr": 12})
        holder = "host-a/" + root.name
        self.assertEqual(land_tally.recorded(holder, land_tally.OPENED), {"verdict": "open", "pr": 12})
        self.assertEqual(land_tally.recorded(holder, land_tally.LOOK_READS), {"verdict": "needed", "pr": 12})
        self.assertEqual(land_tally.recorded(holder, ("reread",)), None)
        self.assertEqual(third.name, land_tally.counting(holder)[-1].name)

    def test_recorded_with_keep_passes_over_results_it_refuses(self):
        root = self.run_of("deliver")
        first, second = (self.called(root, "look", number) for number in (1, 2))
        self.visit(first, "opened", 1, "open", {"verdict": "open", "pr": 12})
        self.visit(second, "opened", 1, "error", {"verdict": "error", "code": "gh_failed"})
        self.visit(second, "opened", 2, "absent", {"verdict": "absent"})
        holder = "host-a/" + root.name

        def has_pr(result: dict) -> bool:
            return isinstance(result.get("pr"), int)

        self.assertEqual(land_tally.recorded(holder, land_tally.OPENED), {"verdict": "absent"})
        self.assertEqual(land_tally.recorded(holder, land_tally.OPENED, keep=has_pr), {"verdict": "open", "pr": 12})
        self.assertEqual(land_tally.recorded(holder, land_tally.OPENED, keep=lambda result: False), None)

    def test_a_verify_run_of_the_same_delivery_does_not_count(self):
        root = self.run_of("deliver")
        self.enter(self.called(root, "verify", 1), land_tally.CI_FIX)
        self.enter(self.called(root, "look", 2), land_tally.CI_FIX)
        holder = "host-a/" + root.name
        self.assertEqual(land_tally.entered(land_tally.counting(holder), land_tally.CI_FIX), 1)

    def test_a_look_run_holds_no_land_lock_sha(self):
        root = self.run_of("deliver")
        look = self.called(root, "look", 1)
        self.visit(look, "lock", 1, "held", {"verdict": "held", "lock": {"lock_sha": "1" * 40}})
        self.assertEqual(land_tally.held_shas("host-a/" + root.name), set())

    def test_ci_fixes_count_every_attempt_run_of_the_delivery_and_no_other(self):
        root, _, a1, _, a2 = self.delivery()
        for run in (a1, a2):
            self.enter(run, land_tally.CI_FIX)
        other = self.run_of("land-attempt", issue=8)
        self.enter(other, land_tally.CI_FIX)
        holder = "host-a/" + root.name
        self.assertEqual(land_tally.entered(land_tally.attempts(holder), land_tally.CI_FIX), 2)
        self.assertEqual(land_tally.entered(land_tally.attempts(holder), land_tally.SYNC_FIX), 0)

    def test_lock_answers_group_contended_waits_into_runs_ended_by_a_hold(self):
        run = self.run_of("land-attempt")
        a1, a2, a3 = answer(3), answer(2), answer(1)
        self.visit(run, "lock", 1, "contended", {"verdict": "contended", "lock": a1})
        self.visit(run, "lock", 2, "contended", {"verdict": "contended", "lock": a2})
        self.visit(run, "lock", 3, "held", {"verdict": "held", "lock": {"verdict": "acquired"}})
        self.visit(run, "relock", 1, "contended", {"verdict": "contended", "lock": a3})
        self.assertEqual(land_tally.lock_answers(run), [[a1, a2], [a3]])
        self.assertEqual([step for step, _ in land_tally.transitions(run)],
                         ["lock", "lock", "lock", "relock"])

    def test_the_locked_shas_are_the_lock_shas_of_held_and_retaken_results(self):
        run = self.run_of("land-attempt")
        self.visit(run, "lock", 1, "held", {"verdict": "held", "lock": {"lock_sha": "1" * 40}})
        self.visit(run, "recheck", 1, "retaken", {"verdict": "retaken", "lock": {"lock_sha": "2" * 40}})
        self.visit(run, "lock", 2, "contended", {"verdict": "contended", "lock": {"lock_sha": "3" * 40}})
        self.assertEqual(land_tally.locked_shas(run), {"1" * 40, "2" * 40})

    def test_a_stored_held_lint_verdict_is_no_lock_sha_and_its_head_is_a_synced_one(self):
        run = self.run_of("land-attempt")
        self.visit(run, "ci-mechanical", 1, "held", {"verdict": "held", "lock": {"lock_sha": "1" * 40}})
        self.assertEqual(land_tally.locked_shas(run), set())
        root = self.run_of("deliver")
        attempt = self.run_of("land-attempt", parent=root)
        self.call(root, attempt)
        self.visit(attempt, "merge-fixed", 1, "mechanical", {})
        self.visit(attempt, "merge-mechanical", 1, "held", {"verdict": "held"})
        self.visit(attempt, "expect", 1, "clean", {"head": "4" * 40})
        self.assertEqual(land_tally.synced_head("host-a/" + root.name), "4" * 40)

    def test_the_held_shas_span_every_attempt_of_the_delivery(self):
        root, _, a1, _, a2 = self.delivery()
        self.visit(a1, "lock", 1, "held", {"verdict": "held", "lock": {"lock_sha": "1" * 40}})
        self.visit(a2, "recheck", 1, "retaken", {"verdict": "retaken", "lock": {"lock_sha": "2" * 40}})
        self.assertEqual(land_tally.held_shas("host-a/" + root.name), {"1" * 40, "2" * 40})

    def test_the_latest_result_is_the_stored_result_of_the_latest_graded_visit_among_the_steps(self):
        run = self.run_of("land-attempt")
        self.assertIsNone(land_tally.latest_result(run, land_tally.CHECK_STEPS))
        self.visit(run, "gate", 1, "red", {"verdict": "red", "failing": ["A"]})
        self.visit(run, "lock", 1, "held", {"verdict": "held"})
        self.visit(run, "retake", 1, "red", {"verdict": "red", "failing": ["B"]})
        self.assertEqual(land_tally.latest_result(run, land_tally.CHECK_STEPS)["failing"], ["B"])


if __name__ == "__main__":
    unittest.main()
