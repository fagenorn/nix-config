"""The gate a landing grant passes before anything is written (issue 2573).

`engine deliver --answer <file> --grant lead|owner` buys one fix round at a landing stop; `engine_rounds.refuse_grant` reads the
run's ledger and the copy's `grant` member and raises `Refused` before any write. A plain `--answer` is refused, naming the
grants already spent, only where no answer is taken today, and a plain continue of the `land-answer` stop is refused."""

from __future__ import annotations

import contextlib
import io
import json
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from agent_tools.delivery import engine, engine_core, engine_ledger, engine_rounds, engine_runs, engine_shell
from tests.engine_procedure_copies import PROCEDURES

TIER = "fast"  # a seeded ledger and the shipped copy of deliver, read in this process; no engine child runs

INPUTS = {"holder": "host/run", "issue": 7, "repo": "owner/repo", "repo_root": "/work"}
STAMP = "2026-12-02T00:00:00Z"


def stop(name: str, step: str = "landing", need: str = "owner-decision", **members) -> dict:
    return {"event": "stop_reached", "at": STAMP, "step": step, "stop": name, "need": need, **members}


def granted(by: str) -> dict:
    return {"event": "run_continued", "at": STAMP, "step": "answer-round", "answer": "fix it", "grant": {"by": by}}


class LandGrantRefusalTest(unittest.TestCase):
    def seeded(self, *events: dict, copy: dict | None = None, entry: str = "deliver") -> Path:
        tmp = Path(tempfile.mkdtemp(prefix="land-grant-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        run = engine_ledger.create_run(
            project="project", issue=7, procedure=entry, procedures_dir=PROCEDURES, platform_revision="revision",
            host="host", inputs=INPUTS, now=datetime(2026, 12, 2, tzinfo=timezone.utc), token="abcd", root=tmp / entry)
        for event in events:
            engine_ledger.append_event(run, event)
        if copy is not None:
            (run / "procedure" / f"{entry}.json").write_text(json.dumps(copy), encoding="utf-8")
        return run

    def refused(self, run: Path, answer: str | None, grant: str | None) -> str:
        before = {path: path.read_bytes() for path in run.rglob("*") if path.is_file()}
        with self.assertRaises(engine_runs.Refused) as refusal:
            engine_rounds.refuse_grant([run], None, answer, grant)
        self.assertEqual({path: path.read_bytes() for path in run.rglob("*") if path.is_file()}, before)
        return str(refusal.exception)

    def test_a_second_answer_without_a_new_grant_is_refused_and_a_plain_continue_behaves_as_today(self):
        spent = self.seeded(stop("checks"), granted("owner"), stop("land", answerable=False))
        reason = self.refused(spent, "again", None)
        self.assertIn("takes no answer", reason)
        self.assertIn("land", reason)
        # A grant buys one more round at the same stop.
        self.assertIsNone(engine_rounds.refuse_grant([spent], None, "again", "lead"))
        # A plain continue at `land` passes, and the core re-enters `verification` from it.
        self.assertIsNone(engine_rounds.refuse_grant([spent], None, None, None))
        procedure = json.loads((spent / "procedure" / "deliver.json").read_text("utf-8"))
        self.assertEqual(procedure["stops"]["land"]["reenter"], "verification")
        again = self.seeded(stop("checks"), granted("owner"), stop("land-answer", answerable=False))
        self.assertIn("land-answer", self.refused(again, None, None))
        self.assertIn("takes no answer", self.refused(again, "again", None))
        # A plain answer at an answerable stop is taken as today.
        self.assertIsNone(engine_rounds.refuse_grant([self.seeded(stop("checks"))], None, "x", None))
        for name in ("head-moved", "restack-land"):
            with self.subTest(name):
                self.assertIn("takes no answer", self.refused(self.seeded(stop(name, answerable=False)), "x", None))
                self.assertIsNone(engine_rounds.refuse_grant([self.seeded(stop(name, answerable=False))], None, "x", "owner"))

    def test_a_grant_is_accepted_at_a_declared_stop_and_refused_elsewhere_a_request_stop_included(self):
        request = stop("stopped-by-request", need="retry")
        self.assertIsNone(engine_rounds.refuse_grant([self.seeded(stop("land", answerable=False))], None, "x", "lead"))
        # A request stop takes an answer and never a grant (issue 2785).
        for name, events in (("a request in the landing", (request,)), ("a request outside the landing", (stop("stopped-by-request", "verification", "retry"),))):
            with self.subTest(name):
                self.assertIn("stopped-by-request takes no grant", self.refused(self.seeded(*events), "x", "lead"))
                self.assertIsNone(engine_rounds.refuse_grant([self.seeded(*events)], None, "x", None))
                self.assertIsNone(engine_rounds.refuse_answer([self.seeded(*events)], None))
        for name, events in (("a pinned stop", (stop("merge", answerable=False),)),
                             ("a non-landing stop", (stop("verify"),)),
                             ("a run not at a stop", (stop("land", answerable=False), granted("lead")))):
            with self.subTest(name):
                self.assertIn(events[0]["stop"] if name != "a run not at a stop" else "a grant needs a run stopped at a stop", self.refused(self.seeded(*events), "x", "owner"))
        bare = json.loads((PROCEDURES / "deliver.json").read_text("utf-8"))
        del bare["grant"]
        old = self.seeded(stop("land", answerable=False), copy=bare)
        self.assertIn("a grant cannot continue", self.refused(old, "x", "owner"))
        self.assertIsNone(engine_rounds.refuse_grant([old], None, "x", None))  # a copy with no grant continues as today
        with self.assertRaisesRegex(engine_runs.Refused, "takes no answer, continue it without one"):
            engine_rounds.refuse_answer([old], None)
        self.assertIsNone(engine_rounds.refuse_grant([old], None, None, None))
        for open_runs, replaced in (([], None), ([old], old)):
            with self.assertRaises(engine_runs.Refused):
                engine_rounds.refuse_grant(open_runs, replaced, "x", "lead")

    def test_every_entry_of_a_delivery_takes_a_grant_at_its_landing_stops_not_only_the_blueprint_route(self):
        # `engine deliver <issue>` with no `--plan` runs `default`, a planned issue `outline`, and `--plan blueprint` `deliver`.
        shipped = json.loads((PROCEDURES / "deliver.json").read_text("utf-8"))["grant"]
        for entry in ("default", "outline", "deliver"):
            with self.subTest(entry):
                copy = json.loads((PROCEDURES / f"{entry}.json").read_text("utf-8"))
                self.assertEqual(copy["grant"], shipped)
                self.assertEqual(copy["stops"]["land-answer"]["reenter"], shipped["step"])
                for name in ("land", "head-moved", "checks"):
                    run = self.seeded(stop(name, answerable=False), entry=entry)
                    self.assertIsNone(engine_rounds.refuse_grant([run], None, "fix it", "owner"))
                spent = self.seeded(stop("checks"), granted("owner"), stop("land", answerable=False), entry=entry)
                self.assertIn("takes no answer", self.refused(spent, "again", None))

    def test_a_grant_without_an_answer_or_outside_lead_and_owner_is_a_usage_error(self):
        for granter in ("lead", "owner"):
            parsed = engine.build_parser().parse_args(["deliver", "7", "--answer", "a.txt", "--grant", granter])
            self.assertEqual(parsed.grant, granter)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(engine.main(["deliver", "7", "--grant", "lead"]), 2)
        self.assertIn("a grant needs an answer", err.getvalue())
        with self.assertRaisesRegex(engine.UsageError, "invalid choice: 'stranger'"):
            engine.build_parser().parse_args(["deliver", "7", "--answer", "a.txt", "--grant", "stranger"])


    def test_no_refusal_or_usage_line_names_the_grant_flag(self):
        # issue 2785: every refusal says "a grant", never the flag, over every stop of each shipped entry copy.
        bare = json.loads((PROCEDURES / "deliver.json").read_text("utf-8"))
        del bare["grant"]
        messages: list[str] = []
        for entry in ("default", "outline", "deliver"):
            names = json.loads((PROCEDURES / f"{entry}.json").read_text("utf-8"))["stops"]
            seeds = [(entry, (stop(name, **members),), None) for name in names for members in ({}, {"answerable": False})]
            seeds += [(entry, (stop("stopped-by-request", "landing", "retry"),), None),
                      (entry, (stop("stopped-by-request", "verification", "retry"),), None),
                      (entry, (stop("checks"), granted("owner"), stop("land", answerable=False)), None),
                      (entry, (stop("checks"), granted("owner"), stop("land-answer", answerable=False)), None),
                      (entry, (stop("land", answerable=False), granted("lead")), None)]
            seeds.append((entry, (stop("land", answerable=False),), bare))
            for seeded_entry, events, copy in seeds:
                run = self.seeded(*events, copy=copy, entry=seeded_entry)
                for answer, grant in ((None, None), ("x", None), ("x", "lead"), ("x", "owner")):
                    for gate in (lambda: engine_rounds.refuse_grant([run], None, answer, grant),
                                 lambda: engine_rounds.refuse_answer([run], None)):
                        try:
                            gate()
                        except engine_runs.Refused as refusal:
                            messages.append(str(refusal))
        run = self.seeded(stop("land", answerable=False))
        for open_runs, replaced in (([], None), ([run], run)):
            with self.assertRaises(engine_runs.Refused) as refusal:
                engine_rounds.refuse_grant(open_runs, replaced, "x", "lead")
            messages.append(str(refusal.exception))
        for argv in (["deliver", "7", "--grant", "lead"], ["deliver", "7", "--answer", "a.txt", "--grant", "stranger"],
                     ["deliver", "7", "--answer", "a.txt", "--grant"]):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(engine.main(argv), 2)
            messages.append(err.getvalue())
        self.assertGreater(len(messages), 40)
        self.assertTrue(any("takes no answer" in message for message in messages))
        self.assertEqual([message for message in messages if "--grant" in message], [])


class GrantReachesTheCoreOnlyThroughTheBuilderTest(unittest.TestCase):
    """The core reads `granted` as given; `core_events` is where a grant's shape is checked (issue 2573)."""

    def events(self, **members) -> list[dict]:
        ledger = [{"event": "run_continued", "at": STAMP, "step": "answer-round", "answer": "fix it", **members}]
        return engine_shell.core_events(Path("unused"), ledger)

    def test_a_grant_by_lead_or_owner_with_no_visit_is_a_granted_continue(self):
        for by in ("lead", "owner"):
            self.assertEqual(self.events(grant={"by": by}),
                             [{"type": "continued", "step": "answer-round", "visit": None, "granted": True}])
        self.assertEqual(self.events(visit=2), [{"type": "continued", "step": "answer-round", "visit": 2}])

    def test_an_answered_continue_with_no_visit_and_no_grant_after_a_request_stop_at_another_step_is_granted(self):
        # issue 2785: the answered continue of a landing request stop into the answer round
        request = {"event": "stop_reached", "at": STAMP, "step": "landing", "stop": "stopped-by-request", "need": "retry"}
        answered = {"event": "run_continued", "at": STAMP, "step": "answer-round", "answer": "fix it"}
        granted_continue = [{"type": "continued", "step": "answer-round", "visit": None, "granted": True}]
        self.assertEqual(engine_shell.core_events(Path("unused"), [request, answered]), granted_continue)
        for name, ledger, plain in (
                ("another stop", [{**request, "stop": "land"}, answered],
                 {"type": "continued", "step": "answer-round", "visit": None}),
                ("the stopped step", [request, {**answered, "step": "landing"}],
                 {"type": "continued", "step": "landing", "visit": None}),
                ("the answer round itself", [{**request, "step": "answer-round"}, answered],
                 {"type": "continued", "step": "answer-round", "visit": None}),
                ("no answer", [request, {k: v for k, v in answered.items() if k != "answer"}],
                 {"type": "continued", "step": "answer-round", "visit": None}),
                ("a visit", [request, {**answered, "visit": 1}],
                 {"type": "continued", "step": "answer-round", "visit": 1})):
            with self.subTest(name):
                self.assertEqual(engine_shell.core_events(Path("unused"), ledger), [plain])

    def test_an_answer_at_a_request_stop_goes_to_the_answer_round_only_from_the_landing_stage_and_not_from_the_round(self):
        for entry in ("default", "outline", "deliver"):
            copy = json.loads((PROCEDURES / f"{entry}.json").read_text("utf-8"))
            stage = copy["grant"]["stage"]
            for step in copy["steps"]:
                with self.subTest(entry=entry, step=step["id"]):
                    self.assertEqual(engine_shell.answers_landing(copy, step["id"]),
                                     step["stage"] == stage and step["id"] != copy["grant"]["step"])
            self.assertTrue(engine_shell.answers_landing(copy, "landing"))
            self.assertFalse(engine_shell.answers_landing(copy, copy["grant"]["step"]))

    def test_a_grant_with_a_visit_or_by_no_grantor_is_refused_before_the_core_sees_it(self):
        for name, members in (("a visit", {"grant": {"by": "owner"}, "visit": 1}),
                              ("a stranger", {"grant": {"by": "stranger"}}),
                              ("no grantor", {"grant": {}}),
                              ("a grant that is no object", {"grant": "owner"})):
            with self.subTest(name), self.assertRaises(engine_core.CoreError):
                self.events(**members)


if __name__ == "__main__":
    unittest.main()
