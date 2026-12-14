"""The claim of a run that `engine deliver` replaces: every replaced run's claim is ended before the new run starts,
whatever made the run replaceable.

The hermetic project and the shared step helpers come from tests/test_engine_deliver_on_dotnet.py; `AGENT_TOOLS_DOTNET`
names a stand-in that records its argv and answers `released`.
"""

from __future__ import annotations

import json
import stat
import unittest
from datetime import datetime, timezone
from pathlib import Path

from agent_tools.delivery import engine_ledger
from tests.test_engine_deliver_on_dotnet import EngineProject, step
from tests.test_engine_resume import rewrite

TIER = "integration"  # every case runs `engine deliver` as a child process against the stand-in commands


def recording_tool(project: EngineProject, verdict: str) -> Path:
    """An executable that appends its argv to a log, one JSON line per call, and answers `verdict`; the log's path
    is returned and `AGENT_TOOLS_DOTNET` of the project names the executable."""
    log = project.tmp / "dotnet.log"
    tool = project.tmp / "agent-tools"
    tool.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$*\" >> '{log}'\n"
        f"printf '{{\"verdict\":\"{verdict}\"}}\\n'\n", encoding="utf-8")
    tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
    project.env["AGENT_TOOLS_DOTNET"] = str(tool)
    return log


def seed(project: EngineProject, procedures: Path) -> Path:
    root = project.world.home / ".agents/state/engine/runs"
    return engine_ledger.create_run(
        project="example/engine", issue=1512, procedure="deliver",
        procedures_dir=procedures, platform_revision="source", host="test",
        inputs={"issue": 1512, "holder": "test/old", "repo": "example/engine"},
        now=datetime(2026, 11, 21, tzinfo=timezone.utc), token="aaaa", root=root)


class ReplacedRunTest(unittest.TestCase):
    def test_a_run_replaced_for_an_unreadable_copy_releases_its_claim(self):
        project = EngineProject(self)
        procedures = project.procedures([step("a", "standin-record", "done")])
        future = project.procedures([step("a", "standin-record", "done")])
        rewrite(future / "deliver.json", format=2)
        old = seed(project, future)
        log = recording_tool(project, "released")

        done = project.deliver(procedures)

        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        self.assertEqual(calls,
                         ["forge-claim release --repo example/engine --issue 1512 --holder test/old"])
        self.assertEqual([(e["event"], e["stop"]) for e in project.events(old)], [("stop_reached", "superseded")])
        (new,) = [run for run in project.runs() if run != old]
        self.assertEqual(project.events(new)[-1]["event"], "run_done")


class MergedAlreadyClaimTest(unittest.TestCase):
    def ended(self, verdict: str):
        project = EngineProject(self)
        procedures = project.procedures(
            [step("a", "standin-fail", "done", failed="merged-already", refused="merged-already")],
            inputs=("issue", "holder", "repo"), stops={"merged-already": {"need": "nothing", "reenter": "a"}})
        log = recording_tool(project, verdict)
        done = project.deliver(procedures)
        calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        (run,) = project.runs()
        return done, calls, json.loads((run / "run.json").read_text(encoding="utf-8"))["inputs"]["holder"]

    def test_a_run_that_ends_at_merged_already_releases_the_claim_it_holds_and_parks_none(self):
        done, calls, holder = self.ended("released")

        self.assertEqual((done.returncode, json.loads(done.stdout)["end"]), (3, "merged-already"), done.stdout + done.stderr)
        self.assertEqual(calls, [f"forge-claim release --repo example/engine --issue 1512 --holder {holder}"])

    def test_a_release_the_tracker_refuses_is_logged_and_the_end_stands(self):
        done, calls, holder = self.ended("error")

        self.assertEqual((done.returncode, json.loads(done.stdout)["end"]), (3, "merged-already"), done.stdout + done.stderr)
        self.assertEqual(len(calls), 1, calls)
        self.assertIn("was not released at merged-already", done.stderr)


if __name__ == "__main__":
    unittest.main()
