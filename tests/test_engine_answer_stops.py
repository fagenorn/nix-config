"""`engine deliver --answer` is taken at every stop whose recorded need is `owner-decision` (issue 2168).

The runs are seeded at each stop of the shipped root procedures and continued in this process; the core's replay of the
stop is stood in for, because what is under test is the answer's acceptance, not the walk."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_core, engine_ledger, engine_rounds, engine_runs, engine_shell
from agent_tools.delivery.engine_commands import CommandTable
from tests.engine_procedure_copies import PROCEDURES

TIER = "fast"

ROOT_PROCEDURES = ("deliver", "outline", "default")
INPUTS = {"holder": "host/run", "issue": 7, "repo": "owner/repo", "repo_root": "/work"}
NOW = "2026-12-02T00:00:00Z"
ANSWER = "Keep the shell call; the contract requires it.\n"


def stops_of(name: str) -> dict:
    return json.loads((PROCEDURES / f"{name}.json").read_text(encoding="utf-8"))["stops"]


class AnswerStopsTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="engine-answer-stops-"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.table = CommandTable({}, {}, str(self.base))

    def run_of(self, name: str) -> Path:
        return engine_ledger.create_run(
            project="project", issue=7, procedure=name, procedures_dir=PROCEDURES, platform_revision="revision",
            host="host", inputs=INPUTS, now=datetime(2026, 12, 2, tzinfo=timezone.utc), token="abcd",
            root=self.base / name)

    @staticmethod
    def stopped(run: Path, stop: str, need: str, reenter: str) -> None:
        engine_ledger.append_event(run, {"event": "stop_reached", "at": NOW, "step": reenter, "stop": stop,
                                         "need": need})

    def continued(self, run: Path, stop: str, document: dict) -> None:
        """Continue `run`, stopped at `stop`, with ANSWER; the core's replay is the stop of `document`."""
        spec = document["stops"][stop]
        at = engine_core.Stop(stop, spec["need"], spec["reenter"])
        with mock.patch.object(engine_core, "replay", return_value=mock.Mock(action=at)), \
                mock.patch.object(engine_core, "reentry",
                                  return_value=engine_core.Reentry(spec["reenter"], None, ())):
            engine_rounds.refuse_answer([run], None)
            engine_shell._continue(run, self.table, dict(INPUTS), ANSWER)

    def test_every_owner_decision_stop_of_the_shipped_procedures_takes_an_answer(self):
        taken = 0
        for name in ROOT_PROCEDURES:
            run = self.run_of(name)
            document = json.loads((PROCEDURES / f"{name}.json").read_text(encoding="utf-8"))
            for stop, spec in document["stops"].items():
                if spec["need"] != "owner-decision":
                    continue
                with self.subTest(procedure=name, stop=stop):
                    self.stopped(run, stop, spec["need"], spec["reenter"])

                    self.continued(run, stop, document)

                    last = engine_ledger.replay(run / "events.jsonl")[-1]
                    self.assertEqual(last["event"], "run_continued")
                    self.assertEqual(last["answer"], ANSWER)
                    taken += 1
        self.assertGreater(taken, 40)

    def test_an_answer_at_a_retry_or_nothing_stop_is_still_refused(self):
        run = self.run_of("direct")
        for stop, spec in stops_of("direct").items():
            if spec["need"] == "owner-decision":
                continue
            with self.subTest(stop=stop, need=spec["need"]):
                self.stopped(run, stop, spec["need"], spec["reenter"])

                with self.assertRaises(engine_runs.Refused) as refused:
                    engine_rounds.refuse_answer([run], None)

                self.assertIn("needs your decision", str(refused.exception))


if __name__ == "__main__":
    unittest.main()
