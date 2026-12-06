"""A session killed at its wall bound records the spend its transcript holds, not 0 (ADR-delivery-032, issue 2154).

The cases run `engine deliver` in this process over a stand-in launcher (`LAUNCHER`) with the implementer's wall bound
patched down. The stand-in writes its transcript under `$HOME/.claude/projects/stub/<session>.jsonl`, as Claude Code
does, and then holds past the bound. The expected prices are worked by hand from the `claude-sonnet-5-5` row of
`hosts/model_pricing.py` (input 2.00, output 10.00, cache write 2.50, cache read 0.10 dollars per million tokens).
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_ledger, engine_session, engine_shell
from tests.test_engine_deliver_on_dotnet import EngineProject
from tests.test_engine_session import agent_step, copy_roles, write_procedures

TIER = "integration"  # the case runs the engine over a launcher child process held past its wall bound

LAUNCHER = '''\
import json, os, sys, time
from pathlib import Path

scenario, log, words = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:]
entries = json.loads(scenario.read_text(encoding="utf-8"))
sys.stdin.read()
count = len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0
entry = entries[min(count, len(entries) - 1)]
with log.open("a", encoding="utf-8") as handle:
    handle.write(json.dumps({"argv": words}) + "\\n")
flag = "--resume" if "--resume" in words else "--session-id"
session = words[words.index(flag) + 1]
if entry.get("account"):
    Path(os.environ["CLAUDE_ACCOUNT_ANSWER"]).write_text(json.dumps({"account": entry["account"]}), encoding="utf-8")
if entry.get("transcript"):
    target = Path(os.environ["HOME"]) / ".claude/projects/stub" / f"{session}.jsonl"
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write("".join(json.dumps(line) + "\\n" for line in entry["transcript"]))
if entry.get("stdout"):
    sys.stdout.write(json.dumps(entry["stdout"]))
    sys.stdout.flush()
time.sleep(entry.get("sleep", 0))
sys.exit(entry.get("exit", 0))
'''

MODEL = "claude-sonnet-5-5"
ZERO = {"input": 0, "cache_write": 0, "cache_read": 0, "output": 0}


def assistant(message_id: str, **usage: int) -> dict:
    return {"type": "assistant", "message": {"id": message_id, "model": MODEL, "role": "assistant",
                                             "content": [{"type": "text", "text": "x"}], "usage": usage}}


def limit_result(tokens: dict, cost: float) -> dict:
    """A usage-limit result document whose reading is `tokens` and `cost`."""
    return {"type": "result", "subtype": "success", "is_error": True, "api_error_status": 429,
            "api_error": "usage_limit_reached", "duration_ms": 2100, "num_turns": 1,
            "result": "Claude AI usage limit reached, resets 2030-03-17T17:46:40Z",
            "session_id": "x", "total_cost_usd": cost, "permission_denials": [],
            "usage": {"input_tokens": tokens["input"], "cache_creation_input_tokens": tokens["cache_write"],
                      "cache_read_input_tokens": tokens["cache_read"], "output_tokens": tokens["output"]}}


# Message one repeats its id with a smaller and then a larger usage; the larger one counts. Message two counts once.
ONE_SMALL = assistant("msg_one", input_tokens=100, output_tokens=10)
ONE_LARGE = assistant("msg_one", input_tokens=100, output_tokens=400, cache_read_input_tokens=1000,
                      cache_creation_input_tokens=200)
TWO = assistant("msg_two", input_tokens=50, output_tokens=300)
USER = {"type": "user", "message": {"role": "user", "content": "go"}}
LATER = assistant("msg_three", input_tokens=10, output_tokens=90, cache_read_input_tokens=400)

# The deduplicated sum of ONE_LARGE and TWO: (150 * 2.00 + 700 * 10.00 + 200 * 2.50 + 1000 * 0.10) / 1e6 dollars.
SUM_ONE_TWO = {"input": 150, "cache_write": 200, "cache_read": 1000, "output": 700}
PRICE_ONE_TWO = 7900 / 1e6
# ONE_LARGE, TWO and LATER: input 160, cache write 200, cache read 1400, output 790.
SUM_ALL = {"input": 160, "cache_write": 200, "cache_read": 1400, "output": 790}
PRICE_ALL = (160 * 2.00 + 790 * 10.00 + 200 * 2.50 + 1400 * 0.10) / 1e6  # 0.00846
# The usage-limit launch's own reading (ONE_LARGE's usage, as its result document reports it).
READ_ONE = {"input": 100, "cache_write": 200, "cache_read": 1000, "output": 400}
PRICE_READ_ONE = (100 * 2.00 + 400 * 10.00 + 200 * 2.50 + 1000 * 0.10) / 1e6  # 0.0049


class CutSpendTest(unittest.TestCase):
    def setUp(self) -> None:
        self.project = EngineProject(self)
        self.project.env.pop("CLAUDE_ACCOUNT", None)
        copy_roles(self.project, "implementer")
        step = agent_step("draft", "implementer", {"drafted": "done", "stuck": "needs-owner",
                                                   "out-of-bounds": "step-failed"})
        self.procedures = write_procedures(self.project, [step], stops={
            "needs-owner": {"need": "owner-decision", "reenter": "draft"},
            "step-failed": {"need": "retry", "reenter": "draft"}})

    def run_launches(self, entries: list[dict]) -> tuple[int, dict, Path]:
        """Deliver the one-step procedure over a launcher that follows `entries`, the implementer's wall bound at 3 s."""
        project = self.project
        scenario, log = project.tmp / "scenario.json", project.tmp / "launches.log"
        scenario.write_text(json.dumps(entries), encoding="utf-8")
        script = project.tmp / "launcher.py"
        script.write_text(LAUNCHER, encoding="utf-8")
        launcher = project.bin / "claude-account"
        launcher.write_text(f'#!/bin/sh\nexec {sys.executable} {script} {scenario} {log} "$@"\n', encoding="utf-8")
        launcher.chmod(0o755)
        bounds = {**engine_session.ROLE_BOUNDS, "implementer": engine_session.Bounds(3, 300, 20.0)}
        with project.inside(), mock.patch.object(engine_session, "ROLE_BOUNDS", bounds):
            code, line = engine_shell.deliver(1520, self.procedures)
        (run,) = project.runs()
        return code, line, run

    def stored(self, run: Path) -> dict:
        (event,) = [e for e in self.project.events(run) if e["event"] == "result_stored"]
        return event

    def folded_spend(self, run: Path) -> float:
        document = json.loads((run / "run.json").read_text(encoding="utf-8"))
        state = engine_ledger.fold(document, self.project.events(run), lambda pid, started: False)
        return sum(step["spend_usd"] for step in state.steps)

    def assert_cut_at_the_wall(self, code: int, line: dict, run: Path) -> None:
        self.assertEqual((code, line["end"]), (3, "step-failed"), line)
        self.assertEqual(json.loads((run / "results/draft.1.json").read_text(encoding="utf-8")),
                         {"bound": "wall-time"})
        self.assertEqual([e["outcome"] for e in self.project.events(run) if e["event"] == "outcome_graded"],
                         ["out-of-bounds"])

    def test_a_session_cut_at_its_wall_bound_records_the_spend_its_transcript_holds(self):
        code, line, run = self.run_launches([{"transcript": [USER, ONE_SMALL, ONE_LARGE, TWO], "sleep": 60}])

        self.assert_cut_at_the_wall(code, line, run)
        stored = self.stored(run)
        self.assertEqual(stored["tokens"], SUM_ONE_TWO)
        self.assertAlmostEqual(stored["spend_usd"], PRICE_ONE_TWO, places=12)
        self.assertGreater(stored["spend_usd"], 0)
        self.assertAlmostEqual(self.folded_spend(run), PRICE_ONE_TWO, places=12)

    def test_a_resumed_session_cut_at_its_wall_bound_records_its_transcript_total_not_that_plus_the_earlier_launch(self):
        first = {"account": "p1", "exit": 1, "transcript": [ONE_SMALL, ONE_LARGE],
                 "stdout": limit_result(READ_ONE, PRICE_READ_ONE)}
        resumed = {"account": "p2", "transcript": [TWO, LATER], "sleep": 60}
        code, line, run = self.run_launches([first, resumed])

        self.assert_cut_at_the_wall(code, line, run)
        stored = self.stored(run)
        self.assertEqual(stored["tokens"], SUM_ALL)
        self.assertAlmostEqual(stored["spend_usd"], PRICE_ALL, places=12)
        added = {key: SUM_ALL[key] + READ_ONE[key] for key in SUM_ALL}
        self.assertNotEqual(stored["tokens"], added)
        self.assertNotAlmostEqual(stored["spend_usd"], PRICE_ALL + PRICE_READ_ONE, places=9)
        self.assertAlmostEqual(self.folded_spend(run), PRICE_ALL, places=12)

    def test_a_session_cut_with_no_transcript_keeps_its_summed_reading_and_raises_nothing(self):
        first = {"account": "p1", "exit": 1, "stdout": limit_result(READ_ONE, PRICE_READ_ONE)}
        code, line, run = self.run_launches([first, {"account": "p2", "sleep": 60}])

        self.assert_cut_at_the_wall(code, line, run)
        self.assertEqual(list(self.project.world.home.glob(".claude/projects/*/*.jsonl")), [])
        stored = self.stored(run)
        self.assertEqual(stored["tokens"], READ_ONE)
        self.assertAlmostEqual(stored["spend_usd"], PRICE_READ_ONE, places=12)
        self.assertAlmostEqual(self.folded_spend(run), PRICE_READ_ONE, places=12)


if __name__ == "__main__":
    unittest.main()
