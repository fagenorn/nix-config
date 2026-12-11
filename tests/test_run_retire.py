"""Contract tests for `run-retire` (`agent_tools.delivery.run_retire`, issue 2607).

Each case seeds a root run through `engine_ledger` in a hermetic project from `GuardPolicyWorld` (a git
repository with a bare origin) and runs the command in process, inside that project, with a stand-in
`forge-claim` (the platform's `dotnet` row, `AGENT_TOOLS_DOTNET`) that records its calls. No `engine deliver` runs.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import stat
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from agent_tools.delivery import engine, engine_housekeeping, engine_ledger, run_retire
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.test_engine_deliver_on_dotnet import EngineProject

TIER = "integration"  # the branch state is read through git in a project with an origin

setUpModule = install_platform_manifest_in_environ

PROJECT = "example/engine"
TRACKER = "github:example/engine"
STARTED = datetime(2026, 11, 1, 12, tzinfo=timezone.utc)
STAND_IN = '#!/bin/sh\necho "$@" >> "%s"\necho \'{"verdict":"released"}\'\n'


class RetireCase(unittest.TestCase):
    """A project with a stand-in `forge-claim` and the means to seed a run stopped at a stop."""

    def setUp(self):
        self.project = EngineProject(self)
        self.claims = self.project.tmp / "claims.log"
        tool = self.project.tmp / "agent-tools"
        tool.write_text(STAND_IN % self.claims, encoding="utf-8")
        tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
        self.project.env["AGENT_TOOLS_DOTNET"] = str(tool)

    def seed(self, issue: int, stop: str = "needs-owner", need: str = "owner-decision") -> Path:
        """A root run of `issue` that stopped at `stop`, its claim held by `host/<issue>-holder`."""
        procedures = Path(tempfile.mkdtemp(dir=self.project.tmp))
        (procedures / "deliver.json").write_text("{}", encoding="utf-8")
        with self.project.inside():
            run = engine_ledger.create_run(
                project=PROJECT, issue=issue, procedure="deliver", procedures_dir=procedures,
                platform_revision="source", host="test", now=STARTED, tracker=TRACKER,
                inputs={"issue": issue, "repo": PROJECT, "holder": f"host/{issue}-holder",
                        "repo_root": str(self.project.root)})
            for event in ({"event": "step_entered", "stage": "setup", "step": "scope", "visit": 1},
                          {"event": "stop_reached", "step": "scope", "stop": stop, "need": need}):
                engine_ledger.append_event(run, {"at": engine_ledger.now(), **event})
        return run

    def call(self, main, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        with self.project.inside(), contextlib.redirect_stdout(out):
            code = main(list(argv))
        return code, out.getvalue()

    def status(self, issue: int) -> dict:
        code, out = self.call(engine.main, "status", str(issue))
        self.assertEqual(code, 0, out)
        return json.loads(out)


class RetireTest(RetireCase):
    def test_a_closed_issue_run_stopped_for_the_owner_is_retired_and_status_reads_it_ended(self):
        run = self.seed(2607)
        self.assertEqual(self.status(2607)["stop"], {"name": "needs-owner", "need": "owner-decision"})

        code, out = self.call(run_retire.main, "retire", "2607", "--reason", "closed")

        self.assertEqual(code, 0, out)
        said = json.loads(out)
        self.assertEqual((said["verdict"], said["run"], said["stop"], said["retired"], said["claim"], said["branch"], said["head"]),
                         ("retired", run.name, "needs-owner", "closed", "host/2607-holder", None, None))
        self.assertEqual(self.status(2607)["stop"],
                         {"name": "superseded", "need": "nothing", "retired": "closed"})
        with self.project.inside():
            self.assertEqual(engine_ledger.find_runs(engine_ledger.runs_root(), 2607, PROJECT), [run])
            ended = [json.loads(line) for line in engine_housekeeping.history_path().read_text().splitlines()]
        self.assertEqual([(line["run"], line["end"], line["need"]) for line in ended],
                         [(run.name, "superseded", "nothing")])
        self.assertIn(f"release --repo {PROJECT} --issue 2607 --holder host/2607-holder",
                      self.claims.read_text())
