"""`landing unrelated` (`agent_tools.delivery.unrelated_red`): a red head classified against the change's paths.

The forge is a stand-in that answers reads and records every call; the delivery's ledger is made with `engine_ledger`
under a temporary `HOME`, the state `land_tally` reads.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import land_tally, landing, touched_tests, unrelated_red
from agent_tools.system import forge_api

from .land_ledger_support import LedgerMaker

TIER = "fast"
REPO = "example/fixture"
PR = 5
HEAD = "a" * 40
MEMBERS = {101: "tests/test_a.py", 102: "tests/test_b.py"}


class Forge:
    """The Actions reads of one pull request at one head; every call is recorded, none may write."""

    def __init__(self):
        self.calls = []
        self.attempts = {101: 1, 102: 1}
        self.logs = {1001: f"2026-11-24T09:00:00Z suite-runner: failed {MEMBERS[101]}\nsuite-runner: failed part "
                           f"{MEMBERS[101]}::AlphaTest\n",
                     1002: f"suite-runner: failed {MEMBERS[102]}\n"}
        self.gates = {}  # run id -> a member-less failed job id of the run, as an aggregate job that needs the others is
        self.newer = []  # runs listed after the fixed ones

    def run(self, run_id, workflow, *, attempt=1, conclusion="failure"):
        return {"id": run_id, "workflow_id": workflow, "run_attempt": attempt, "conclusion": conclusion,
                "event": "pull_request", "head_sha": HEAD, "created_at": f"2026-11-24T09:0{run_id % 10}:00Z",
                "pull_requests": [{"number": PR}]}

    def pages(self, path):
        self.calls.append(("api_pages", path))
        if re.search(r"/actions/runs\?", path):
            assert f"head_sha={HEAD}" in path and "event=pull_request" in path, path
            return [{"workflow_runs": [self.run(101, 1, attempt=self.attempts[101]),
                                       self.run(102, 2, attempt=self.attempts[102]),
                                       self.run(90, 1),  # an older failed run of the first workflow
                                       {**self.run(103, 3, conclusion="success")}, *self.newer]}]
        found = re.search(r"/actions/runs/(\d+)/jobs", path)
        if found:
            job = {101: 1001, 102: 1002}[int(found[1])]
            gate = self.gates.get(int(found[1]))
            return [{"jobs": [{"id": job, "name": "suite", "conclusion": "failure"},
                              {"id": job + 5, "name": "lint", "conclusion": "success"},
                              *([{"id": gate, "name": "gate", "conclusion": "failure"}] if gate else [])]}]
        raise AssertionError(path)

    def run_gh(self, argv, allow=(), cancelled=None, cli="gh"):
        self.calls.append(("run_gh", tuple(argv)))
        found = re.search(r"/actions/jobs/(\d+)/logs$", argv[1]) if argv[0] == "api" and len(argv) == 2 else None
        assert found, argv
        return 0, self.logs[int(found[1])]


class UnrelatedRedTest(LedgerMaker, unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patch = mock.patch.dict(os.environ, {"HOME": tmp.name})
        patch.start()
        self.addCleanup(patch.stop)
        self.use_home(Path(tmp.name))
        self.forge = Forge()
        self.touched = ["README.md"]
        for target, replacement in ((forge_api, {"api_pages": self.forge.pages, "run_gh": self.forge.run_gh}),
                                    (touched_tests, {"changed_paths": lambda root, base, **kw: self.touched})):
            for name, value in replacement.items():
                patcher = mock.patch.object(target, name, value)
                patcher.start()
                self.addCleanup(patcher.stop)

    def delivery_of(self):
        root = self.run_of("deliver")
        attempt = self.run_of("land-attempt", parent=root)
        self.call(root, attempt)
        return "host-a/" + root.name, root, attempt

    def visit_of(self, holder):
        argv = ["unrelated", "--holder", holder, "--worktree-path", "/worktree", "--integration-branch", "main",
                "--repo", REPO, "--pr", str(PR), "--head", HEAD]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = landing.main(argv)
        self.assertEqual(status, 0, out.getvalue())
        return json.loads(out.getvalue())

    def assert_read_only(self):
        for kind, call in self.forge.calls:
            words = call.split("?")[0].split("/") if kind == "api_pages" else list(call)
            self.assertFalse({"-X", "--method", "-f", "-F", "--field", "rerun", "POST", "PATCH"} & set(words), call)

    def test_failed_member_outside_the_change_answers_rerun_once_per_run(self):
        holder, root, attempt = self.delivery_of()
        first = self.visit_of(holder)
        self.assertEqual(first, {"verdict": "rerun", "run": 101, "runs": [101, 102],
                                 "members": ["tests/test_a.py", "tests/test_b.py"], "touched": ["README.md"],
                                 "head": HEAD})
        self.visit(attempt, "unrelated", 1, "rerun", first)
        self.visit(attempt, "ci-rerun", 1, "ok", {"verdict": "ok"})
        self.forge.attempts[101] = 2  # the delivery's own rerun: the stored set is used, not the forge's reading
        second = self.visit_of(holder)
        self.assertEqual(second, {**first, "run": 102})
        self.visit(attempt, "unrelated", 2, "rerun", second)
        self.visit(attempt, "ci-rerun", 2, "ok", {"verdict": "ok"})
        done = self.visit_of(holder)
        self.assertEqual(done["verdict"], "rerun-done")
        self.assertEqual((done["runs"], done["head"]), ([101, 102], HEAD))
        self.visit(attempt, "unrelated", 3, "rerun-done", done)
        # (4) a completed earlier set is spent, in the same attempt and in a later one
        self.assertEqual(self.visit_of(holder)["verdict"], "spent")
        self.call(root, self.run_of("land-attempt", parent=root), 2)
        self.assertEqual(self.visit_of(holder)["verdict"], "spent")
        # (2) a touched member
        self.touched = ["tests/test_b.py"]
        self.forge.attempts[101] = 1
        holder2, _, _ = self.delivery_of()
        related = self.visit_of(holder2)
        self.assertEqual(related["verdict"], "related")
        # (3) a run of the head past its first attempt that the delivery did not rerun
        self.touched = ["README.md"]
        self.forge.attempts[102] = 2
        holder3, _, _ = self.delivery_of()
        self.assertEqual(self.visit_of(holder3)["verdict"], "rerun-seen")
        # (5) a failed job whose log names no member
        self.forge.attempts[102] = 1
        self.forge.logs[1002] = "the job failed\n"
        holder4, _, _ = self.delivery_of()
        self.assertEqual(self.visit_of(holder4)["verdict"], "unread")
        self.assert_read_only()
        self.assertTrue(self.forge.calls)

    def test_a_gate_job_that_names_no_member_does_not_make_the_red_unread(self):
        self.forge.gates = {101: 1901, 102: 1902}
        self.forge.logs[1901] = "suite-timing: shard 1 of 2 failed: 1 of 3 members failed: tests/test_a.py\n"
        self.forge.logs[1902] = "suite-timing: shard 2 of 2 failed: 1 of 3 members failed: tests/test_b.py\n"
        holder, _, _ = self.delivery_of()
        answer = self.visit_of(holder)
        self.assertEqual((answer["verdict"], answer["runs"], answer["members"]),
                         ("rerun", [101, 102], ["tests/test_a.py", "tests/test_b.py"]))
        # a run whose only failed jobs name no member stays unread, with or without a gate beside them
        self.forge.logs[1002] = "the job failed\n"
        holder2, _, _ = self.delivery_of()
        self.assertEqual(self.visit_of(holder2)["verdict"], "unread")

    def test_a_touched_member_past_the_evidence_limit_is_related(self):
        names = [f"tests/test_m{number:02d}.py" for number in range(51)]
        self.forge.logs[1001] = "".join(f"suite-runner: failed {name}\n" for name in names)
        self.touched = [names[50]]
        holder, _, _ = self.delivery_of()
        answer = self.visit_of(holder)
        self.assertEqual((answer["verdict"], answer["members"]), ("related", [names[50]]))
        self.touched = ["README.md"]
        holder2, _, _ = self.delivery_of()
        shown = self.visit_of(holder2)
        self.assertEqual((shown["verdict"], len(shown["members"])), ("rerun", unrelated_red.MAX_MEMBERS))

    def test_a_failure_a_newer_run_of_its_workflow_superseded_is_not_read(self):
        self.forge.newer = [self.forge.run(104, 1, conclusion="success"), self.forge.run(105, 1, conclusion=None)]
        holder, _, _ = self.delivery_of()
        answer = self.visit_of(holder)  # workflow 1's newest run (105) is not a failure: only workflow 2 failed
        self.assertEqual((answer["verdict"], answer["runs"]), ("rerun", [102]))
        self.forge.newer = [self.forge.run(104, 1, conclusion="success"), self.forge.run(106, 2, conclusion="success")]
        holder2, _, _ = self.delivery_of()
        self.assertEqual(self.visit_of(holder2)["verdict"], "unread")

    def test_a_rerun_done_visit_is_a_rerun_marker_of_the_stale_judgement(self):
        after = [("unrelated", "rerun-done"), ("rerun-unlock", "released"), ("gate", "pending"), ("gate", "red")]
        self.assertIs(land_tally.stale_eligible(after), True)
        self.assertIs(land_tally.stale_eligible([("unrelated", "rerun"), ("gate", "red")]), False)


if __name__ == "__main__":
    unittest.main()
