"""`engine_applies_check.verdict` and the `engine-applies-in-bound` wrapper: the first engine delivery after
activation stored an answer of its setup `applies` step inside the role's wall-clock bound."""
import json
import shutil
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from agent_tools.verification import engine_applies_check, engine_run_evidence, verify_checks

from tests.test_verify_checks import CHECKS, committed_mode, run_from_root
from tests.test_verify_engine_past_setup import ANCHOR, HOUR, ActivatedRepo, entry, rid, stamp, write_run

TIER = "integration"

WRAPPER = f"{CHECKS}/engine-applies-in-bound"
MINUTE = timedelta(minutes=1)
TOKENS = {"input": 1, "cache_write": 0, "cache_read": 0, "output": 1}


def stored(at, outcome, wall, *, tokens=TOKENS):
    """A `result_stored` event of the `applies` step as the ledger writes it."""
    members = {"visit": 1, "result": "results/applies.1.json", "wall_seconds": wall, "turns": 3,
               "tokens": tokens, "spend_usd": 0.01, "outcome": outcome}
    if tokens is None:
        del members["tokens"]
    return ("result_stored", "applies", at, members)


def delivery(root, label, started, events, root_events=()):
    """A `deliver` root `label` (holding `root_events` after its first step) and its `setup` child `label-s`,
    which enters `applies` and then holds `events`."""
    write_run(root, label, started, [entry(started, step="start"), *root_events], "deliver")
    write_run(root, f"{label}-s", started, [entry(started, step="applies"), *events], "setup", parent=label)


def finish(run_dir, at):
    """End the run with `run_done`; `write_run` adds a step member to every line, which a `run_done` may not carry."""
    with (run_dir / "events.jsonl").open("a", encoding="utf-8") as ledger:
        ledger.write(json.dumps({"event": "run_done", "at": stamp(at)}) + "\n")


class AppliesInBoundVerdictTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def verdict(self):
        return engine_applies_check.verdict(self.root, ANCHOR, 900)

    def test_the_first_delivery_after_activation_answered_inside_its_bound_is_met(self):
        delivery(self.root, "r", HOUR, [stored(HOUR + 5 * MINUTE, "applies", 17.6)])
        self.assertEqual(self.verdict(), (0, {
            "met": True, "verdict": "met", "anchor": verify_checks._stamp(ANCHOR), "run": rid("r"),
            "child": rid("r-s"), "outcome": "applies", "wall_seconds": 17.6}))

    def test_an_older_delivery_finishing_late_does_not_count(self):
        delivery(self.root, "old", -HOUR, [stored(3 * HOUR, "applies", 20.0)])
        delivery(self.root, "r", HOUR, [stored(2 * HOUR, "out-of-bounds", 901.0)])
        code, report = self.verdict()
        self.assertEqual((code, report["verdict"], report["run"]), (1, "not_answered", rid("r")))

    def test_two_deliveries_finishing_in_reverse_order_are_judged_by_start(self):
        delivery(self.root, "a", HOUR, [])
        delivery(self.root, "b", 2 * HOUR, [stored(2 * HOUR + 5 * MINUTE, "applies", 30.0)])
        code, report = self.verdict()
        self.assertEqual((code, report["verdict"], report["run"], report["child"]),
                         (75, "pending", rid("a"), rid("a-s")))
        self.assertFalse(report["met"])
        shutil.rmtree(self.root / rid("a"))
        shutil.rmtree(self.root / rid("a-s"))
        delivery(self.root, "a", HOUR, [stored(4 * HOUR, "out-of-bounds", 900.5)])
        code, report = self.verdict()
        self.assertEqual((code, report["verdict"], report["run"]), (1, "not_answered", rid("a")))

    def test_an_answer_past_the_bound_is_not_met(self):
        delivery(self.root, "r", HOUR, [stored(2 * HOUR, "no-longer-applies", 950.0)])
        code, report = self.verdict()
        self.assertEqual((code, report["verdict"], report["wall_seconds"]), (1, "over_bound", 950.0))
        self.assertFalse(report["met"])

    def test_an_answer_at_the_bound_is_met(self):
        delivery(self.root, "r", HOUR, [stored(2 * HOUR, "no-longer-applies", 900.0)])
        self.assertEqual(self.verdict()[0], 0)

    def test_an_out_of_bounds_result_is_not_met(self):
        delivery(self.root, "r", HOUR, [stored(2 * HOUR, "out-of-bounds", 900.2)])
        code, report = self.verdict()
        self.assertEqual((code, report["verdict"], report["outcome"]), (1, "not_answered", "out-of-bounds"))
        self.assertFalse(report["met"])

    def test_a_no_reply_result_is_not_met(self):
        delivery(self.root, "r", HOUR, [stored(2 * HOUR, "no-reply", 12.0)])
        self.assertEqual(self.verdict()[1]["verdict"], "not_answered")

    def test_an_unreadable_first_candidate_is_exit_2_even_when_a_later_one_answers(self):
        delivery(self.root, "a", HOUR, [stored(2 * HOUR, "applies", 10.0, tokens=None)])
        delivery(self.root, "b", 2 * HOUR, [stored(2 * HOUR + 5 * MINUTE, "applies", 30.0)])
        with self.assertRaises(engine_run_evidence.EvidenceError) as raised:
            self.verdict()
        self.assertEqual(raised.exception.kind, "run_unreadable")

    def test_a_superseded_delivery_is_skipped(self):
        """The engine writes the supersede stop to the replaced root, never to its setup child."""
        stop = ("stop_reached", "start", 2 * HOUR, {"stop": "superseded", "need": "nothing"})
        delivery(self.root, "a", HOUR, [], root_events=[stop])
        delivery(self.root, "b", 2 * HOUR, [stored(2 * HOUR + 5 * MINUTE, "applies", 30.0)])
        code, report = self.verdict()
        self.assertEqual((code, report["run"], report["met"]), (0, rid("b"), True))

    def test_a_root_that_is_done_without_an_applies_result_is_skipped(self):
        delivery(self.root, "a", HOUR, [])
        finish(self.root / rid("a"), 2 * HOUR)
        delivery(self.root, "b", 2 * HOUR, [stored(2 * HOUR + 5 * MINUTE, "applies", 30.0)])
        code, report = self.verdict()
        self.assertEqual((code, report["run"]), (0, rid("b")))

    def test_a_stop_or_done_in_the_setup_child_alone_ends_no_delivery(self):
        """Only the root's ledger ends a run, so the child's own end leaves the root open (pending)."""
        for end in ("stop_reached", "run_done"):
            with self.subTest(end):
                stop = ("stop_reached", "applies", HOUR + 10 * MINUTE, {"stop": "superseded", "need": "nothing"})
                delivery(self.root, "a", HOUR, [stop] if end == "stop_reached" else [])
                if end == "run_done":
                    finish(self.root / rid("a-s"), HOUR + 10 * MINUTE)
                delivery(self.root, "b", 2 * HOUR, [stored(2 * HOUR + 5 * MINUTE, "applies", 30.0)])
                code, report = self.verdict()
                self.assertEqual((code, report["verdict"], report["run"]), (75, "pending", rid("a")))
                for label in ("a", "a-s", "b", "b-s"):
                    shutil.rmtree(self.root / rid(label))

    def test_a_root_superseded_then_continued_is_open(self):
        stop = ("stop_reached", "start", 2 * HOUR, {"stop": "superseded", "need": "nothing"})
        resumed = ("run_continued", "start", 2 * HOUR + MINUTE, {})
        delivery(self.root, "a", HOUR, [], root_events=[stop, resumed])
        delivery(self.root, "b", 2 * HOUR, [stored(2 * HOUR + 5 * MINUTE, "applies", 30.0)])
        code, report = self.verdict()
        self.assertEqual((code, report["verdict"], report["run"]), (75, "pending", rid("a")))

    def test_a_superseded_root_that_stored_an_applies_result_is_still_judged_by_it(self):
        stop = ("stop_reached", "start", 2 * HOUR, {"stop": "superseded", "need": "nothing"})
        delivery(self.root, "a", HOUR, [stored(HOUR + 5 * MINUTE, "applies", 950.0)], root_events=[stop])
        delivery(self.root, "b", 2 * HOUR, [stored(2 * HOUR + 5 * MINUTE, "applies", 30.0)])
        code, report = self.verdict()
        self.assertEqual((code, report["verdict"], report["run"]), (1, "over_bound", rid("a")))

    def test_a_delivery_paused_by_a_continuable_stop_is_not_stood_in_for_by_a_later_one(self):
        stops = (("quota-wait", "retry", "applies"), ("stopped-by-request", "retry", "applies"),
                 ("tool-denied", "owner-decision", "applies"), ("setup", "owner-decision", "preflight"),
                 ("procedure-moved", "owner-decision", "applies"))
        for stop, need, step in stops:
            with self.subTest(stop):
                paused = ("stop_reached", step, HOUR + 10 * MINUTE, {"stop": stop, "need": need})
                delivery(self.root, "a", HOUR, [paused])
                delivery(self.root, "b", 2 * HOUR, [stored(2 * HOUR + 5 * MINUTE, "applies", 30.0)])
                code, report = self.verdict()
                self.assertEqual((code, report["verdict"], report["run"], report["met"]),
                                 (75, "pending", rid("a"), False))
                shutil.rmtree(self.root / rid("a"))
                shutil.rmtree(self.root / rid("a-s"))
                shutil.rmtree(self.root / rid("b"))
                shutil.rmtree(self.root / rid("b-s"))

    def test_a_paused_delivery_that_later_stores_its_result_is_the_one_judged(self):
        paused = ("stop_reached", "applies", HOUR + 10 * MINUTE, {"stop": "quota-wait", "need": "retry"})
        resumed = ("run_continued", "applies", HOUR + 20 * MINUTE, {})
        delivery(self.root, "a", HOUR, [paused, resumed, stored(HOUR + 30 * MINUTE, "applies", 950.0)])
        delivery(self.root, "b", 2 * HOUR, [stored(2 * HOUR + 5 * MINUTE, "applies", 30.0)])
        code, report = self.verdict()
        self.assertEqual((code, report["verdict"], report["run"]), (1, "over_bound", rid("a")))

    def test_a_stop_that_a_continue_follows_does_not_end_a_delivery(self):
        owner = ("stop_reached", "applies", HOUR + 10 * MINUTE, {"stop": "setup", "need": "owner-decision"})
        resumed = ("run_continued", "applies", HOUR + 20 * MINUTE, {})
        delivery(self.root, "a", HOUR, [owner, resumed])
        delivery(self.root, "b", 2 * HOUR, [stored(2 * HOUR + 5 * MINUTE, "applies", 30.0)])
        code, report = self.verdict()
        self.assertEqual((code, report["verdict"], report["run"]), (75, "pending", rid("a")))

    def test_a_delivery_started_in_the_activations_second_is_unresolved(self):
        delivery(self.root, "a", timedelta(0), [stored(10 * MINUTE, "applies", 30.0)])
        delivery(self.root, "b", HOUR, [stored(HOUR + 5 * MINUTE, "applies", 40.0)])
        for anchor in (ANCHOR, ANCHOR + timedelta(milliseconds=400)):
            code, report = engine_applies_check.verdict(self.root, anchor, 900)
            self.assertEqual((code, report["verdict"], report["run"], report["met"]),
                             (75, "unresolved", rid("a"), False), anchor)
        code, report = engine_applies_check.verdict(self.root, ANCHOR + timedelta(seconds=1), 900)
        self.assertEqual((code, report["run"]), (0, rid("b")))

    def test_a_delivery_with_no_setup_child_is_read_from_its_root(self):
        write_run(self.root, "a", HOUR, [entry(HOUR, step="start"),
                                         ("stop_reached", "start", 2 * HOUR,
                                          {"stop": "superseded", "need": "nothing"})], "deliver")
        write_run(self.root, "b", 2 * HOUR, [entry(2 * HOUR, step="start")], "deliver")
        code, report = self.verdict()
        self.assertEqual((code, report["verdict"], report["run"], report["child"]),
                         (75, "pending", rid("b"), None))

    def test_no_delivery_at_all_is_not_yet(self):
        self.assertEqual(self.verdict()[1]["verdict"], "not_yet")
        self.assertEqual(self.verdict()[0], 75)


class EngineAppliesInBoundTest(ActivatedRepo, unittest.TestCase):
    def argv(self, within):
        return [WRAPPER, "--since", self.shas["S"], "--within", str(within), "--runs-root", str(self.runs),
                "--log", str(self.store), "--repo-root", str(self.repo)]

    def test_no_qualifying_activation_is_not_yet(self):
        self.activate(ok=False)
        delivery(self.runs, "r", HOUR, [stored(2 * HOUR, "applies", 17.6)])
        code, report = engine_applies_check.check(
            self.shas["S"], within=900, runs_root=self.runs, log=self.store, repo_root=self.repo)
        self.assertEqual((code, report["verdict"], report["anchor"]), (75, "not_yet", None))
        self.assertEqual({member: value for member, value in report.items() if member != "verdict"},
                         {"met": False, "anchor": None, "run": None, "child": None, "outcome": None,
                          "wall_seconds": None})

    def test_the_staged_wrapper_runs_from_the_root(self):
        self.assertEqual(committed_mode(WRAPPER), "100755")
        self.activate()
        delivery(self.runs, "r", HOUR, [stored(2 * HOUR, "applies", 17.6)])
        met = run_from_root(self.argv(900))
        self.assertEqual(met.returncode, 0, met.stderr)
        self.assertTrue(json.loads(met.stdout)["met"])
        over = run_from_root(self.argv(10))
        self.assertEqual(over.returncode, 1, over.stderr)
        self.assertEqual(json.loads(over.stdout)["verdict"], "over_bound")

    def test_an_unreadable_first_candidate_exits_2_from_the_wrapper(self):
        self.activate()
        delivery(self.runs, "a", HOUR, [stored(2 * HOUR, "applies", 10.0, tokens=None)])
        delivery(self.runs, "b", 2 * HOUR, [stored(2 * HOUR + 5 * MINUTE, "applies", 30.0)])
        unreadable = run_from_root(self.argv(900))
        self.assertEqual(unreadable.returncode, 2)
        self.assertIn("verify-checks: run_unreadable:", unreadable.stderr)

    def test_a_bound_that_is_not_positive_is_a_usage_error(self):
        self.activate()
        for within in ("0", "-5", "nan", "inf", "soon"):
            self.assertEqual(run_from_root(self.argv(within)).returncode, 2, within)


if __name__ == "__main__":
    unittest.main()
