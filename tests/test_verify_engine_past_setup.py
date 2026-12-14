"""`verify_checks.past_setup_verdict` and the `engine-deliver-past-setup` wrapper: the first direct-lane engine
delivery after activation got past setup, a direct child run entering a step within two days."""
import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agent_tools.console import event_log
from agent_tools.delivery import engine_ledger
from agent_tools.delivery import procedure_terms
from agent_tools.verification import engine_run_evidence, verify_checks

from tests.test_verify_checks import CHECKS, committed_mode, run_from_root

TIER = "integration"

WRAPPER = f"{CHECKS}/engine-deliver-past-setup"
ANCHOR = datetime(2026, 11, 27, 9, 0, tzinfo=timezone.utc)
HOUR, DAY = timedelta(hours=1), timedelta(days=1)


def stamp(offset):
    return (ANCHOR + offset).strftime("%Y-%m-%dT%H:%M:%SZ")


def rid(label, issue=1):
    """The run id a fixture's short label stands for: the shape the ledger names a run with."""
    return f"{issue}-20261127T090000Z-{hashlib.sha1(label.encode()).hexdigest()[:4]}"


def write_run(root, label, started, events, procedure, parent=None, directory=None, claims=None, *,
              issue=1, sequence=1):
    """Write the run `label` under `root`: in `directory` (default its id) and claiming `claims` (default its id)."""
    run = Path(root) / (directory or rid(label, issue))
    (run / "results").mkdir(parents=True)
    document = {"host": "eleven-m5", "inputs": {}, "issue": issue, "platform_revision": "r",
                "procedure": procedure, "project": "p", "run": claims or rid(label, issue), "sequence": sequence,
                "started": stamp(started)}
    if parent is not None:
        document["parent"] = rid(parent)
    (run / "run.json").write_text(json.dumps(document), encoding="utf-8")
    lines = [json.dumps({"event": event, "step": step, "at": stamp(at), **extra})
             for event, step, at, extra in events]
    (run / "events.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def entry(at, **members):
    """A `step_entered` event as the ledger writes it (a step, a visit and a stage), `members` overriding."""
    return ("step_entered", "preflight", at, {"visit": 1, "stage": "setup", **members})


def direct_root_events(started=HOUR):
    return [
        entry(started, step="start"),
        ("transition_taken", "lane", started, {"visit": 1, "outcome": "direct", "to": "direct-lane"}),
        entry(started, step="direct-lane", stage="building"),
    ]


def standard_root_events(started=HOUR):
    return [
        entry(started, step="start"),
        ("transition_taken", "lane", started, {"visit": 1, "outcome": "standard", "to": "standard-not-on-engine"}),
        ("stop_reached", "standard-not-on-engine", started,
         {"stop": "standard-not-on-engine", "need": "nothing"}),
    ]


def setup_stopped_events(started=HOUR):
    return [
        entry(started, step="start"),
        ("stop_reached", "start", started, {"stop": "tool-denied", "need": "owner-decision"}),
    ]


def direct_delivery(root, run_id, started, entered):
    """A direct root `run_id`, its setup child and a direct child that enters `preflight` at `entered`."""
    write_run(root, run_id, started, direct_root_events(started), "deliver")
    write_run(root, f"{run_id}-s", started, [entry(started)], "setup", parent=run_id)
    events = [] if entered is None else [entry(entered)]
    write_run(root, f"{run_id}-d", started, events, "direct", parent=run_id)


WRAPPER_DELIVERED = f"{CHECKS}/engine-direct-delivered"


def delivered_root(root, label, started, done_at, *, lane="direct", landed=True, done=True, parent=None,
                   issue=1, sequence=1, extra=()):
    """A deliver root `label` that took `lane`, merged at `done_at` when `landed` and ended `run_done` when `done`.

    `extra` events come before the landing."""
    events = [entry(started, step="start"),
              ("transition_taken", "lane", started, {"visit": 1, "outcome": lane, "to": "direct-lane"}), *extra]
    if landed:
        events.append(("transition_taken", "landing", done_at, {"visit": 1, "outcome": "done", "to": "closing"}))
    write_run(root, label, started, events, "deliver", parent=parent, issue=issue, sequence=sequence)
    if done:  # write_run adds a step member to every line, which a run_done line may not carry
        with (Path(root) / rid(label, issue) / "events.jsonl").open("a", encoding="utf-8") as ledger:
            ledger.write(json.dumps({"event": "run_done", "at": stamp(done_at)}) + "\n")


class PastSetupVerdictTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def verdict(self, now):
        return verify_checks.past_setup_verdict(self.root, ANCHOR, ANCHOR + now)

    def test_a_direct_child_that_entered_a_step_in_time_is_met(self):
        write_run(self.root, "r", HOUR, direct_root_events(), "deliver")
        write_run(self.root, "s", HOUR, [entry(HOUR)], "setup", parent="r")
        write_run(self.root, "d", HOUR, [entry(2 * HOUR)], "direct", parent="r")
        code, report = self.verdict(3 * HOUR)
        self.assertEqual(code, 0)
        self.assertTrue(report["met"])
        self.assertEqual(report["verdict"], "met")
        self.assertEqual(report["run"], rid("r"))
        self.assertEqual(report["lane"], "direct")
        self.assertEqual(report["child"], rid("d"))
        self.assertEqual(report["entered"], "preflight")
        self.assertEqual(report["at"], stamp(2 * HOUR))
        self.assertEqual(report["anchor"], stamp(timedelta(0)))

    def test_a_direct_child_of_the_default_entry_is_met(self):
        write_run(self.root, "r", HOUR, direct_root_events(), "default")
        write_run(self.root, "d", HOUR, [entry(2 * HOUR)], "direct", parent="r")
        code, report = self.verdict(3 * HOUR)
        self.assertEqual((code, report["verdict"], report["run"], report["child"]), (0, "met", rid("r"), rid("d")))

    def test_an_outline_plan_run_that_graded_no_lane_does_not_mask_a_later_direct_delivery(self):
        write_run(self.root, "o", HOUR, [entry(HOUR, step="start")], "outline")
        write_run(self.root, "r", 2 * HOUR, direct_root_events(2 * HOUR), "default")
        write_run(self.root, "d", 2 * HOUR, [entry(3 * HOUR)], "direct", parent="r")
        code, report = self.verdict(4 * HOUR)
        self.assertEqual((code, report["verdict"], report["run"]), (0, "met", rid("r")))

    def test_the_lane_grade_is_the_transition_the_engine_writes_for_a_decide_step(self):
        write_run(self.root, "r", HOUR, direct_root_events(), "deliver")
        write_run(self.root, "d", HOUR, [entry(2 * HOUR)], "direct", parent="r")
        events =(self.root / rid("r") / "events.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("outcome_graded", events)
        self.assertIn('"event": "transition_taken", "step": "lane"', events)
        code, report = self.verdict(3 * HOUR)
        self.assertEqual((code, report["verdict"], report["lane"]), (0, "met", "direct"))

    def test_a_delivery_started_in_the_activation_second_is_not_before_the_activation(self):
        anchor = ANCHOR + timedelta(milliseconds=250)  # the activation keeps microseconds, a run's start does not
        write_run(self.root, "r", timedelta(0), direct_root_events(timedelta(0)), "deliver")
        write_run(self.root, "d", timedelta(0), [entry(HOUR)], "direct", parent="r")
        code, report = verify_checks.past_setup_verdict(self.root, anchor, ANCHOR + 3 * HOUR)
        self.assertEqual((code, report["verdict"], report["run"]), (0, "met", rid("r")))
        shutil.rmtree(self.root)
        self.root.mkdir()
        write_run(self.root, "r", -timedelta(seconds=1), direct_root_events(-timedelta(seconds=1)), "deliver")
        code, report = verify_checks.past_setup_verdict(self.root, anchor, ANCHOR + 3 * HOUR)
        self.assertEqual((code, report["run"]), (75, None))

    def test_a_delivery_stopped_before_its_lane_is_lane_unknown_and_no_later_one_stands_in(self):
        for standard_issue in (False, True):
            with self.subTest(standard_issue=standard_issue):
                shutil.rmtree(self.root)
                self.root.mkdir()
                write_run(self.root, "r", HOUR, setup_stopped_events(), "deliver")
                write_run(self.root, "r-s", HOUR, [entry(HOUR)], "setup", parent="r")
                if standard_issue:
                    (self.root / rid("r-s") / "results" / "preflight.1.json").write_text(
                        json.dumps({"issue_text": "a standard-lane issue body"}), encoding="utf-8")
                direct_delivery(self.root, "q", 5 * HOUR, 6 * HOUR)
                for now in (3 * HOUR, 3 * DAY):
                    code, report = self.verdict(now)
                    self.assertEqual(code, 75)
                    self.assertEqual(report["verdict"], "lane_unknown")
                    self.assertEqual(report["run"], rid("r"))
                    self.assertEqual(report["stop"], "tool-denied")
                    self.assertFalse(report["met"])

    def test_a_delivery_still_before_its_lane_is_not_yet_then_lane_unknown(self):
        write_run(self.root, "r", HOUR, [entry(HOUR, step="start")], "deliver")
        code, report = self.verdict(3 * HOUR)
        self.assertEqual((code, report["verdict"], report["run"]), (75, "not_yet", rid("r")))
        code, report = self.verdict(3 * DAY)
        self.assertEqual((code, report["verdict"], report["run"]), (75, "lane_unknown", rid("r")))

    def test_a_delivery_of_an_issue_not_on_the_direct_lane_is_skipped(self):
        cases = {
            "standard": standard_root_events(HOUR),
            "marked": [entry(HOUR, step="start"),
                       ("stop_reached", "look-not-on-engine", HOUR,
                        {"stop": "look-not-on-engine", "need": "nothing"})],
        }
        for name, events in cases.items():
            with self.subTest(name):
                shutil.rmtree(self.root)
                self.root.mkdir()
                write_run(self.root, "r", HOUR, events, "deliver")
                direct_delivery(self.root, "q", 2 * HOUR, 3 * HOUR)
                code, report = self.verdict(4 * HOUR)
                self.assertEqual(code, 0)
                self.assertEqual(report["run"], rid("q"))

    def test_a_direct_delivery_whose_child_entered_late_or_never_is_not_met(self):
        direct_delivery(self.root, "r", HOUR, 3 * DAY)
        code, report = self.verdict(4 * DAY)
        self.assertEqual(code, 1)
        self.assertEqual(report["verdict"], "not_met")
        self.assertEqual(report["child"], rid("r-d"))
        shutil.rmtree(self.root)
        self.root.mkdir()
        direct_delivery(self.root, "r", HOUR, None)
        self.assertEqual(self.verdict(3 * HOUR)[0], 75)
        code, report = self.verdict(3 * DAY)
        self.assertEqual(code, 1)
        self.assertEqual(report["verdict"], "not_met")

    def test_a_child_run_or_an_old_run_is_never_a_root(self):
        write_run(self.root, "p", HOUR, direct_root_events(), "deliver", parent="x")
        write_run(self.root, "p-d", HOUR, [entry(2 * HOUR)], "direct", parent="p")
        direct_delivery(self.root, "old", -DAY, -DAY + HOUR)
        code, report = self.verdict(3 * HOUR)
        self.assertEqual(code, 75)
        self.assertEqual(report["verdict"], "not_yet")
        self.assertIsNone(report["run"])


    def test_an_empty_runs_directory_is_not_yet_inside_the_window_and_not_met_once_it_has_passed(self):
        self.assertEqual(self.verdict(3 * HOUR)[0], 75)
        self.assertEqual(self.verdict(2 * DAY)[0], 75)
        code, report = self.verdict(3 * DAY)
        self.assertEqual((code, report["verdict"], report["met"], report["run"]), (1, "not_met", False, None))

    def test_a_child_whose_entry_the_ledger_would_not_replay_is_no_entry(self):
        broken = {"no visit and no stage": {"visit": ..., "stage": ...}, "no stage": {"stage": ...},
                  "no visit": {"visit": ...}, "an unknown stage": {"stage": "somewhere"},
                  "a zero visit": {"visit": 0}, "a step that is no step id": {"step": "Not A Step"},
                  "an extra member": {"note": "x"}}
        for name, missing in broken.items():
            with self.subTest(name):
                shutil.rmtree(self.root)
                self.root.mkdir()
                write_run(self.root, "r", HOUR, direct_root_events(), "deliver")
                extra = entry(2 * HOUR)[3]
                members = {key: value for key, value in {**extra, **missing}.items() if value is not ...}
                write_run(self.root, "d", HOUR, [("step_entered", "preflight", 2 * HOUR, members)],
                          "direct", parent="r")
                code, report = self.verdict(3 * HOUR)
                self.assertEqual((code, report["verdict"], report["met"]), (75, "not_yet", False))
                code, report = self.verdict(3 * DAY)
                self.assertEqual((code, report["verdict"], report["met"]), (1, "not_met", False))

    def test_a_directory_the_ledger_never_published_is_never_a_run(self):
        cases = {
            "an unpublished temporary directory": {"directory": f".{rid('t')}.tmp"},
            "a directory that is no run id": {"directory": "scratch"},
        }
        for name, extra in cases.items():
            with self.subTest(name):
                shutil.rmtree(self.root)
                self.root.mkdir()
                write_run(self.root, "t", HOUR, [entry(HOUR, step="start")], "deliver", **extra)
                direct_delivery(self.root, "q", 2 * HOUR, 3 * HOUR)
                code, report = self.verdict(4 * HOUR)
                self.assertEqual((code, report["verdict"], report["run"]), (0, "met", rid("q")))


    def test_a_fixture_the_checker_calls_met_is_a_run_the_ledger_replays(self):
        direct_delivery(self.root, "r", HOUR, 2 * HOUR)
        self.assertEqual(self.verdict(3 * HOUR)[0], 0)
        for run_dir in sorted(self.root.iterdir()):
            with self.subTest(run=run_dir.name):
                self.assertEqual(engine_ledger.read_run(run_dir)["run"], run_dir.name)
                self.assertTrue(engine_ledger.replay(run_dir / "events.jsonl"))

    def test_a_run_the_ledger_would_not_read_is_an_error_not_an_absent_run(self):
        broken = {
            "a run.json naming another run": {"claims": rid("other")},
            "a run.json missing run members": {"drop": ("host", "platform_revision")},
            "a run.json that is not json": {"raw": "{"},
            "a run.json whose start is no instant": {"extra": {"started": "yesterday"}},
        }
        for name, how in broken.items():
            with self.subTest(name):
                shutil.rmtree(self.root)
                self.root.mkdir()
                write_run(self.root, "e", HOUR, direct_root_events(), "deliver", claims=how.get("claims"))
                document = self.root / rid("e") / "run.json"
                loaded = json.loads(document.read_text(encoding="utf-8"))
                loaded = {key: value for key, value in loaded.items() if key not in how.get("drop", ())}
                document.write_text(how.get("raw") or json.dumps({**loaded, **how.get("extra", {})}),
                                    encoding="utf-8")
                direct_delivery(self.root, "q", 5 * HOUR, 6 * HOUR)  # a later success must not stand in for it
                with self.assertRaises(engine_run_evidence.EvidenceError) as caught:
                    self.verdict(7 * HOUR)
                self.assertEqual(caught.exception.kind, "run_unreadable")

    def test_a_run_unreadable_but_named_before_the_anchor_is_no_candidate(self):
        old = "1-20261126T090000Z-abcd"  # a run id names the second its run started
        write_run(self.root, "old", -DAY, direct_root_events(-DAY), "deliver", directory=old, claims=old)
        (self.root / old / "run.json").write_text("{", encoding="utf-8")
        direct_delivery(self.root, "q", 5 * HOUR, 6 * HOUR)
        code, report = self.verdict(7 * HOUR)
        self.assertEqual((code, report["run"]), (0, rid("q")))

    def test_a_runs_directory_that_cannot_be_listed_is_an_error_and_an_absent_one_holds_no_run(self):
        shutil.rmtree(self.root)
        self.root.write_text("not a directory", encoding="utf-8")
        with self.assertRaises(engine_run_evidence.EvidenceError) as caught:
            self.verdict(3 * DAY)
        self.assertEqual(caught.exception.kind, "runs_unreadable")
        self.root.unlink()
        self.assertEqual(self.verdict(3 * HOUR)[0], 75)

    def test_a_root_whose_events_the_ledger_would_not_replay_has_no_lane(self):
        write_run(self.root, "r", HOUR, direct_root_events(), "deliver")
        events = self.root / rid("r") / "events.jsonl"
        events.write_text(events.read_text(encoding="utf-8") + '{"event": "step_entered", "step": "x"}\n',
                          encoding="utf-8")
        write_run(self.root, "d", HOUR, [entry(2 * HOUR)], "direct", parent="r")
        for now, verdict in ((3 * HOUR, "not_yet"), (3 * DAY, "lane_unknown")):
            code, report = self.verdict(now)
            self.assertEqual((code, report["verdict"], report["lane"], report["child"]), (75, verdict, None, None))


class LedgerContractTest(unittest.TestCase):
    """`engine_run_evidence` holds the ledger's contract for what the check reads; each table is the ledger's."""

    def test_its_tables_are_the_ledgers(self):
        self.assertEqual(engine_run_evidence.RUN_ID_RE.pattern, engine_ledger.RUN_ID_RE.pattern)
        self.assertEqual(engine_run_evidence.NAME_RE.pattern, procedure_terms.NAME_RE.pattern)
        self.assertEqual(engine_run_evidence.DROPPED_FINDING_RE.pattern, engine_ledger.DROPPED_FINDING_RE.pattern)
        self.assertEqual(engine_run_evidence.RUN_MEMBERS, frozenset(engine_ledger.RUN_MEMBERS))
        self.assertEqual(engine_run_evidence.OPTIONAL_RUN_MEMBERS, frozenset(engine_ledger.OPTIONAL_RUN_MEMBERS))
        self.assertEqual(engine_run_evidence.STAGES, procedure_terms.STAGES)
        self.assertEqual(engine_run_evidence.NEEDS, procedure_terms.NEEDS)
        self.assertEqual(engine_run_evidence.STOP_CAUSES, engine_ledger.STOP_CAUSES)
        self.assertEqual({kind: frozenset(members) for kind, members in engine_run_evidence.EVENT_MEMBERS.items()},
                         dict(engine_ledger.EVENT_MEMBERS))
        self.assertEqual({kind: frozenset(members) for kind, members in engine_run_evidence.EVENT_OPTIONAL.items()},
                         dict(engine_ledger.EVENT_OPTIONAL))

    def test_it_accepts_and_refuses_the_lines_the_ledger_does(self):
        at = stamp(HOUR)
        good = {"step_entered": {"step": "s", "visit": 1, "stage": "setup"},
                "transition_taken": {"step": "lane", "visit": 2, "outcome": "direct", "to": "t"},
                "stop_reached": {"step": "s", "stop": "tool-denied", "need": "owner-decision"},
                "run_done": {}, "run_continued": {"step": "s", "visit": 1}}
        lines = [{"event": kind, "at": at, **members} for kind, members in good.items()]
        lines.append({"event": "transition_taken", "at": at, **good["transition_taken"],
                      "dropped": [{"finding": "full-rereview:1", "criteria": ["AC2"]}]})
        one = {"finding": "full-rereview:1", "criteria": ["AC2"]}
        lines += [{"event": "transition_taken", "at": at, **good["transition_taken"], "dropped": bad}
                  for bad in (False, None, [], "x", [one, "y"], [{**one, "finding": "full-rereview:0"}],
                              [{**one, "finding": "Full:1"}], [{**one, "criteria": []}], [{**one, "criteria": [""]}],
                              [{**one, "criteria": "AC2"}], [{**one, "extra": 1}], [{"finding": "full-rereview:1"}])]
        lines.append({"event": "run_done", "at": at, "dropped": [one]})
        lines += [{"event": "run_continued", "at": at, "step": "answer-round", "answer": "fix it", "grant": value}
                  for value in ({"by": "lead"}, {"by": "owner"}, {"by": "stranger"}, {}, {"by": "lead", "x": 1}, "lead", None)]
        lines += [{"event": "stop_reached", "at": at, **good["stop_reached"], "answerable": value}
                  for value in (False, True, "no", 0, None)]
        lines += [{"event": "stop_reached", "at": at, **good["stop_reached"], "retired": value}
                  for value in ("closed", "superseded", "abandoned", "bogus", "", None, 1)]
        entered = good["step_entered"]
        lines += [{"event": "step_entered", "at": at, **{**entered, **bad}} for bad in (
            {"step": "Bad"}, {"step": 1}, {"visit": 0}, {"visit": True}, {"visit": "1"}, {"stage": "elsewhere"},
            {"extra": 1})]
        lines += [{"event": "step_entered", "at": at, "step": "s", "visit": 1},
                  {"event": "step_entered", "step": "s", "visit": 1, "stage": "setup"},
                  {"event": "step_entered", "at": "soon", "step": "s", "visit": 1, "stage": "setup"},
                  {"event": "stop_reached", "at": at, "step": "s", "stop": "x", "need": "maybe"},
                  {"event": "unknown", "at": at}, {"event": "run_done", "at": at, "step": "s"}]
        for document in lines:
            raw = json.dumps(document).encode("utf-8")
            with self.subTest(raw=raw):
                try:
                    engine_ledger.parse_event_line(raw)
                    wanted = True
                except engine_ledger.LedgerError:
                    wanted = False
                try:
                    engine_run_evidence.event(raw)
                    got = True
                except ValueError:
                    got = False
                self.assertEqual(got, wanted)
        for raw in (b'{"event": "run_done", "at": "' + at.encode() + b'", "at": "' + at.encode() + b'"}',
                    b'{"event": "run_done", "at": "' + at.encode() + b'", "x": NaN}', b"[]", b"\xff"):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    engine_run_evidence.event(raw)

    def test_it_validates_each_member_of_each_event_as_the_ledger_does(self):
        at = stamp(HOUR)
        tokens = {"input": 1, "cache_write": 0, "cache_read": 0, "output": 2}
        step = {"step": "s", "visit": 1}
        valid = {
            "step_entered": {**step, "stage": "setup"},
            "session_starting": {**step, "session": "x", "role": "planner", "account": "a"},
            "process_started": {**step, "pid": 7, "started": at},
            "process_stopped": {**step, "cause": "request", "ended": [5, 6]},
            "session_resuming": {**step, "session": "x", "attempt": 2},
            "session_answered": {**step, "session": "x", "attempt": 1, "account": "a"},
            "result_stored": {**step, "result": "results/s.1.json", "wall_seconds": 1.5, "turns": 2,
                              "tokens": tokens, "spend_usd": 0, "outcome": "o", "startup_seconds": 0.5},
            "outcome_graded": {**step, "outcome": "o"},
            "transition_taken": {**step, "outcome": "o", "to": "t"},
            "wait_started": {"wait": "lock", "until": at},
            "wait_ended": {"wait": "checks"},
            "stop_reached": {"step": "s", "stop": "x", "need": "retry"},
            "call": {**step, "child": rid("c"), "index": 0, "items": 1},
            "keep_alive_ran": {**step, "attempt": 1, "verdict": "v"},
            "run_continued": {"step": "s", "visit": 1},
            "procedure_migrated": {"from": "a" * 64, "to": "b" * 64, "changed": ["deliver/plan"]},
            "procedure_reentered": {"from": "a" * 64, "to": "b" * 64, "step": "expect", "stood": "push"},
            "engine_reloading": {"from": {"host-declaration.json": "a" * 64, "platform-revision.json": None},
                                 "to": {"host-declaration.json": "b" * 64, "platform-revision.json": "c" * 64}},
            "run_reloaded": {"from": {"host-declaration.json": "a" * 64, "platform-revision.json": None},
                             "to": {"host-declaration.json": "b" * 64, "platform-revision.json": "c" * 64}},
            "review_round": {"stop": "x", "findings": []},
            "issue_read": {"state": "open", "digest": "0123456789abcdef"},
            "run_started": {"trials": {"review-calibration": False}},
            "answer_unread": {"stop": "x"},
            "run_done": {},
        }
        self.assertEqual(set(valid), set(engine_ledger.EVENT_MEMBERS))
        bad_values = (0, -1, 1.5, True, "", "x", "Bad", None, [], {}, float("nan"), float("inf"),
                      {"input": 1}, {**tokens, "output": -1}, "results/other.1.json", "a" * 39, rid("c"))
        samples = [(kind, {"event": kind, "at": at, **members}) for kind, members in valid.items()]
        named = [{"finding": "lite-rereview:1", "restates": "round-1:1", "file": "a.py:1", "summary": "s"}]
        samples += [(kind, {"event": kind, "at": at, **valid[kind], **extra}) for kind, extra in (
            ("run_continued", {"answer": "A"}), ("stop_reached", {"named": named}),
            ("transition_taken", {"named": named}), ("review_round", {"findings": [{"summary": "s"}]}),
            ("process_started", {"answered": True}), ("process_started", {"cwd": "/w"}))]
        samples += [("call", {"event": "call", "at": at, **valid["call"], "index": 1}),
                    ("run_continued", {"event": "run_continued", "at": at, "visit": 1}),
                    # a run made while the ended one-builder switch ran: both readers still accept its record
                    ("run_started", {"event": "run_started", "at": at, "trials": {"one-builder": True}}),
                    ("wait_started", {"event": "wait_started", "at": at, "wait": "lock", "until": None})]
        cases = list(samples)
        for kind, document in samples:
            for member in document:
                if member != "event":
                    cases += [(kind, {**document, member: value}) for value in bad_values]
        accepted = 0
        for kind, document in cases:
            raw = json.dumps(document).encode("utf-8")
            with self.subTest(raw=raw):
                try:
                    engine_ledger.parse_event_line(raw)
                    wanted = True
                except engine_ledger.LedgerError:
                    wanted = False
                try:
                    engine_run_evidence.event(raw)
                    got = True
                except ValueError:
                    got = False
                self.assertEqual(got, wanted)
                accepted += wanted
        self.assertGreaterEqual(accepted, len(valid))

    def test_it_reads_a_run_as_the_ledger_does(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        cases = {"ok": {}, "a child": {"parent": rid("x")}, "a bad parent": {"parent": "x"},
                 "a bad sequence": {"sequence": 0}, "a bool sequence": {"sequence": True},
                 "a bad project": {"project": 1}, "an empty tracker": {"tracker": ""}, "a starter": {"starter": "s"},
                 "an unknown member": {"note": 1}, "another run": {"run": rid("other")},
                 "no host": {"host": ...}}
        for name, change in cases.items():
            with self.subTest(name):
                shutil.rmtree(root)
                write_run(root, "r", HOUR, [], "deliver")
                path = root / rid("r") / "run.json"
                document = {**json.loads(path.read_text(encoding="utf-8")), **change}
                path.write_text(json.dumps({k: v for k, v in document.items() if v is not ...}), encoding="utf-8")
                try:
                    engine_ledger.read_run(root / rid("r"))
                    wanted = True
                except engine_ledger.LedgerError:
                    wanted = False
                try:
                    engine_run_evidence.read_run(root / rid("r"))
                    got = True
                except ValueError:
                    got = False
                self.assertEqual(got, wanted)


class ActivatedRepo:
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.repo = self.dir / "repo"
        self.repo.mkdir()
        self.runs = self.dir / "runs"
        self.runs.mkdir()
        self.shas = {}
        self.git("init", "-q")
        for name in ("S", "C"):
            self.git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                     "commit", "-q", "--allow-empty", "-m", name)
            self.shas[name] = self.git("rev-parse", "HEAD").strip()
        self.store = self.dir / "events.sqlite3"

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, text=True,
                              check=True).stdout

    def activate(self, *, ok=True):
        log = event_log.EventLog(self.store, clock=lambda: ANCHOR.isoformat(timespec="microseconds"))
        self.addCleanup(log._connection.close)
        log.append([("activation.finished", None, {"root": "/r", "commit": self.shas["C"], "ok": ok,
                                                   "reason": None, "next_step": None})])


class EngineDeliverPastSetupTest(ActivatedRepo, unittest.TestCase):
    def test_no_qualifying_activation_is_not_yet(self):
        direct_delivery(self.runs, "r", HOUR, 2 * HOUR)
        self.activate(ok=False)
        code, report = verify_checks.engine_deliver_past_setup(
            self.shas["S"], runs_root=self.runs, log=self.store, repo_root=self.repo,
            now=ANCHOR + 3 * HOUR)
        self.assertEqual(code, 75)
        self.assertEqual(report["verdict"], "not_yet")
        self.assertIsNone(report["anchor"])

    def test_the_staged_wrapper_runs_from_the_root(self):
        self.assertEqual(committed_mode(WRAPPER), "100755")
        self.activate()
        argv = [WRAPPER, "--since", self.shas["S"], "--runs-root", str(self.runs), "--log", str(self.store),
                "--repo-root", str(self.repo)]
        direct_delivery(self.runs, "r", HOUR, 2 * HOUR)
        met = run_from_root(argv)
        self.assertEqual(met.returncode, 0, met.stderr)
        self.assertTrue(json.loads(met.stdout)["met"])
        for child in ("r", "r-s", "r-d"):
            shutil.rmtree(self.runs / rid(child))
        for now, code in ((3 * HOUR, 75), (3 * DAY, 1)):
            self.assertEqual(verify_checks.engine_deliver_past_setup(
                self.shas["S"], runs_root=self.runs, log=self.store, repo_root=self.repo,
                now=ANCHOR + now)[0], code)

    def test_an_unreadable_runs_root_exits_2_with_its_label(self):
        self.activate()
        unreadable = self.dir / "runs-file"
        unreadable.write_text("x", encoding="utf-8")
        done = run_from_root([WRAPPER, "--since", self.shas["S"], "--runs-root", str(unreadable),
                              "--log", str(self.store), "--repo-root", str(self.repo)])
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("verify-checks: runs_unreadable:", done.stderr)


class EngineDirectDeliveredTest(ActivatedRepo, unittest.TestCase):
    def delivered(self, now):
        return verify_checks.engine_direct_delivered(
            self.shas["S"], runs_root=self.runs, log=self.store, repo_root=self.repo, now=ANCHOR + now)

    def test_a_direct_root_that_landed_and_ended_done_is_met(self):
        self.activate()
        delivered_root(self.runs, "r", HOUR, 2 * HOUR)
        code, report = self.delivered(3 * HOUR)
        self.assertEqual(code, 0)
        self.assertEqual(report, {"met": True, "verdict": "met", "anchor": verify_checks._stamp(ANCHOR),
                                  "run": rid("r"), "issue": 1, "at": verify_checks._stamp(ANCHOR + 2 * HOUR)})

    def test_a_standard_lane_root_is_skipped(self):
        self.activate()
        delivered_root(self.runs, "r", HOUR, 2 * HOUR, lane="standard")
        code, report = self.delivered(3 * HOUR)
        self.assertEqual((code, report["verdict"], report["run"]), (75, "not_yet", None))
        code, report = self.delivered(15 * DAY)
        self.assertEqual((code, report["verdict"]), (1, "not_met"))

    def test_a_direct_root_that_stopped_is_not_yet_then_not_met(self):
        self.activate()
        delivered_root(self.runs, "r", HOUR, 2 * HOUR, landed=False, done=False)
        code, report = self.delivered(3 * HOUR)
        self.assertEqual((code, report["verdict"]), (75, "not_yet"))
        code, report = self.delivered(15 * DAY)
        self.assertEqual((code, report["verdict"]), (1, "not_met"))

    def test_a_done_after_fourteen_days_is_not_met(self):
        self.activate()
        delivered_root(self.runs, "r", HOUR, 15 * DAY)
        code, report = self.delivered(16 * DAY)
        self.assertEqual((code, report["verdict"]), (1, "not_met"))

    def test_a_root_started_before_the_anchor_is_skipped(self):
        self.activate()
        delivered_root(self.runs, "r", -HOUR, 2 * HOUR)
        code, report = self.delivered(3 * HOUR)
        self.assertEqual((code, report["verdict"]), (75, "not_yet"))

    def test_a_child_run_is_not_a_root(self):
        self.activate()
        delivered_root(self.runs, "c", HOUR, 2 * HOUR, parent="x")
        write_run(self.runs, "x", HOUR, [entry(HOUR, step="start")], "deliver")
        code, report = self.delivered(3 * HOUR)
        self.assertEqual((code, report["verdict"]), (75, "not_yet"))

    def test_no_qualifying_activation_is_not_yet(self):
        self.activate(ok=False)
        delivered_root(self.runs, "r", HOUR, 2 * HOUR)
        code, report = self.delivered(3 * HOUR)
        self.assertEqual((code, report["verdict"]), (75, "not_yet"))
        self.assertIsNone(report["anchor"])

    def test_a_later_root_counts_when_the_first_stopped(self):
        self.activate()
        delivered_root(self.runs, "a", HOUR, 2 * HOUR, landed=False, done=False)
        delivered_root(self.runs, "b", 2 * HOUR, 3 * HOUR, sequence=2)
        code, report = self.delivered(4 * HOUR)
        self.assertEqual((code, report["run"]), (0, rid("b")))

    def test_an_older_success_does_not_count_when_the_newest_root_of_its_issue_stopped(self):
        self.activate()
        delivered_root(self.runs, "a", HOUR, 2 * HOUR)
        delivered_root(self.runs, "b", 3 * HOUR, 4 * HOUR, landed=False, done=False, sequence=2)
        code, report = self.delivered(5 * HOUR)
        self.assertEqual((code, report["verdict"], report["run"]), (75, "not_yet", None))
        code, report = self.delivered(15 * DAY)
        self.assertEqual((code, report["verdict"]), (1, "not_met"))

    def test_the_sequence_picks_the_newest_root_not_the_start(self):
        self.activate()
        delivered_root(self.runs, "a", 3 * HOUR, 4 * HOUR, landed=False, done=False)
        delivered_root(self.runs, "b", HOUR, 2 * HOUR, sequence=2)
        code, report = self.delivered(5 * HOUR)
        self.assertEqual((code, report["run"]), (0, rid("b")))

    def test_a_stopped_root_of_another_issue_does_not_hide_a_success(self):
        self.activate()
        delivered_root(self.runs, "a", HOUR, 2 * HOUR)
        delivered_root(self.runs, "b", 3 * HOUR, 4 * HOUR, landed=False, done=False, issue=2)
        code, report = self.delivered(5 * HOUR)
        self.assertEqual((code, report["run"], report["issue"]), (0, rid("a"), 1))

    def test_delivery_evidence_the_status_reader_refuses_is_not_met(self):
        self.activate()
        stale = ("process_started", "direct-lane", HOUR, {"visit": 1, "pid": 0, "started": stamp(HOUR)})
        delivered_root(self.runs, "r", HOUR, 2 * HOUR, extra=[stale])
        code, report = self.delivered(3 * HOUR)
        self.assertEqual((code, report["verdict"], report["run"]), (75, "not_yet", None))
        shutil.rmtree(self.runs / rid("r"))
        delivered_root(self.runs, "r", HOUR, 2 * HOUR, extra=[(*stale[:3], {**stale[3], "pid": 1})])
        code, _ = self.delivered(3 * HOUR)
        self.assertEqual(code, 0)

    def test_done_without_a_landing_done_is_not_met(self):
        self.activate()
        delivered_root(self.runs, "r", HOUR, 2 * HOUR, landed=False, done=True)
        code, _ = self.delivered(15 * DAY)
        self.assertEqual(code, 1)

    def test_the_staged_wrapper_runs_from_the_root(self):
        self.assertEqual(committed_mode(WRAPPER_DELIVERED), "100755")
        self.activate()
        delivered_root(self.runs, "r", HOUR, 2 * HOUR)
        argv = [WRAPPER_DELIVERED, "--since", self.shas["S"], "--runs-root", str(self.runs),
                "--log", str(self.store), "--repo-root", str(self.repo)]
        met = run_from_root(argv)
        self.assertEqual(met.returncode, 0, met.stderr)
        self.assertTrue(json.loads(met.stdout)["met"])
        unreadable = self.dir / "runs-file"
        unreadable.write_text("x", encoding="utf-8")
        argv[argv.index("--runs-root") + 1] = str(unreadable)
        done = run_from_root(argv)
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("runs_unreadable", done.stderr)

    def test_a_root_the_ledger_refuses_is_skipped(self):
        self.activate()
        delivered_root(self.runs, "r", HOUR, 2 * HOUR)
        with (self.runs / rid("r") / "events.jsonl").open("a", encoding="utf-8") as events:
            events.write(json.dumps({"event": "run_done", "at": stamp(2 * HOUR), "step": "s"}) + "\n")
        code, report = self.delivered(3 * HOUR)
        self.assertEqual((code, report["verdict"]), (75, "not_yet"))


if __name__ == "__main__":
    unittest.main()
