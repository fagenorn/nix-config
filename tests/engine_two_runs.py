"""Two stubbed `engine deliver` runs of two fixture issues against one fake forge, one bare origin and one ref store.

`TwoRuns.pair` builds run 1 (issue 41, a change to `fixture/greet.py`) and run 2 (issue 42, a change to
`fixture/farewell.py`, which the touched-tests selection of the fixture ties to no test). Both are strict-off
(`strict=False`, unless run 1's members say otherwise, which sets it for the shared forge), record the touched-tests selection (`before_pull_request`) and read the forge's clock, which the land lock's
queue needs; run 2 `shared` run 1, so both land into one `main` and contend for one land lock of the one ref store the
fake forge already guards with a file lock. Each run keeps its own issue, claim and engine ledger.

`delivered` runs `engine deliver` for a run until it ends `done` (a landing that is refused the lock stops
`land-contended`, which a later `deliver` continues), and `ledger` reads what a run's land attempts did, in time order, as
`(step, outcome, at)`: the lock events the tests read. `merged_before(first, second)` is whether the first run's merge
commit is an ancestor of the second's on the one `main`.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from tests.engine_land_moved_support import GREET
from tests.engine_stubbed_scenario import SYNCED, Scenario
from tests.engine_stubbed_world import GREEN, StubbedRun
from tests.engine_verify_fixtures import implementing
from tests.guard_policy_world import REAL_GIT

FIRST_ISSUE, SECOND_ISSUE = 41, 42


class TwoRuns(Scenario):
    def pair(self, second: dict | None = None, **first) -> tuple[StubbedRun, StubbedRun]:
        """Run 1 and the run that shares it; `first` are run 1's own members (the forge's events and moves, its
        `holds`) and `second` run 2's `holds` (the pushes each run waits to make, see `StubbedRun`)."""
        one = self.stubbed(issue=FIRST_ISSUE, title="Add a greeting", before_pull_request=True,
                           rollups=[GREEN], forge_clock=True,
                           replies={"implement": implementing("fixture/greet.py", GREET), "lock-sync": SYNCED},
                           **{"strict": False, **first})
        two = self.stubbed(issue=SECOND_ISSUE, title="Add a farewell", before_pull_request=True, shared=one,
                           forge_clock=True, replies={"lock-sync": SYNCED}, **(second or {}))
        one.meet(two)
        return one, two

    def delivered(self, run: StubbedRun, stops: tuple[str, ...] = ()) -> int:
        """Deliver `run` until it ends `done`; each earlier call must stop at one of `stops`. Returns the calls."""
        for call in range(1, len(stops) + 2):
            done = run.deliver()
            if done.returncode == 0:
                self.assertEqual(run.line(done)["end"], "done")
                return call
            self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
            self.assertIn(run.line(done)["end"], stops, [(step, outcome) for step, outcome, _ in self.ledger(run)])
        self.fail(f"{run.issue} did not end done in {len(stops) + 1} calls")

    def wait_until(self, condition: Callable[[], bool], limit: float = 240) -> None:
        """Wait for `condition` to hold, as long as `limit` seconds."""
        deadline = time.monotonic() + limit
        while not condition():
            self.assertLess(time.monotonic(), deadline, "a run did not get where the test waits for it")
            time.sleep(0.25)

    def entered(self, run: StubbedRun, step: str) -> bool:
        """Whether a land attempt of `run` has entered `step`."""
        return any(event["event"] == "step_entered" and event["step"] == step
                   for attempt in self.attempts(run) for event in self.events_of(run, attempt))

    def delivering(self, run: StubbedRun) -> threading.Thread:
        """One `deliver` of `run` on a thread; its `CompletedProcess` is the thread's `done` once joined."""
        def call() -> None:
            thread.done = run.deliver()  # type: ignore[attr-defined]

        thread = self.in_thread(call)
        return thread

    def stopped_at(self, run: StubbedRun, thread: threading.Thread, end: str) -> None:
        """Join the thread of `delivering` and check the delivery stopped at `end`."""
        self.joined(thread)
        done = thread.done  # type: ignore[attr-defined]
        self.assertEqual((done.returncode, run.line(done)["end"]), (3, end),
                         [(step, outcome) for step, outcome, _ in self.ledger(run)])

    def in_thread(self, call, *args) -> threading.Thread:
        """`call(*args)` on a thread the test joins; an exception it raises fails the join's caller."""
        failures: list[BaseException] = []

        def target() -> None:
            try:
                call(*args)
            except BaseException as error:
                failures.append(error)

        thread = threading.Thread(target=target, daemon=True)
        thread.failures = failures  # type: ignore[attr-defined]
        thread.start()
        return thread

    def joined(self, thread: threading.Thread, limit: float = 300) -> None:
        thread.join(limit)
        self.assertFalse(thread.is_alive(), "a delivery did not end")
        for failure in thread.failures:  # type: ignore[attr-defined]
            raise failure

    @staticmethod
    def events_of(run: StubbedRun, run_dir: Path) -> list[dict]:
        """The events of `run_dir` so far: none while its file is not there or is half written."""
        try:
            return run.events(run_dir)
        except (OSError, ValueError):
            return []

    def attempts(self, run: StubbedRun) -> list[Path]:
        """Every `land-attempt` run of the delivery, the first started first."""
        found: list[tuple[str, Path]] = []
        for run_dir in run.run_dirs():
            try:  # a run directory is made before its files, and the engine rewrites them while the test polls
                if json.loads((run_dir / "run.json").read_text("utf-8"))["procedure"] != "land-attempt":
                    continue
            except (OSError, ValueError):
                continue
            events = self.events_of(run, run_dir)
            if events:
                found.append((events[0]["at"], run_dir))
        return [run_dir for _, run_dir in sorted(found)]

    def ledger(self, run: StubbedRun) -> list[tuple[str, str, str]]:
        """`(step, outcome, at)` of every transition of every land attempt of `run`, in time order."""
        taken = [(event["step"], event["outcome"], event["at"]) for attempt in self.attempts(run)
                 for event in self.events_of(run, attempt) if event["event"] == "transition_taken"]
        return sorted(taken, key=lambda entry: entry[2])

    def span(self, ledger: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
        """The entries from the lock being held to the merge that frees it."""
        first = next(i for i, (step, outcome, _) in enumerate(ledger) if (step, outcome) == ("lock", "held"))
        last = next(i for i, (step, outcome, _) in enumerate(ledger) if (step, outcome) == ("merged", "merged"))
        return ledger[first:last + 1]

    def merged_before(self, first: StubbedRun, second: StubbedRun) -> bool:
        merges = {pull["headRefName"]: pull["mergeCommit"]["oid"] for pull in first.pulls() if pull["state"] == "MERGED"}
        earlier, later = merges[first.branch], merges[second.branch]
        done = subprocess.run([REAL_GIT, "-C", first.bare, "merge-base", "--is-ancestor", earlier, later],
                              capture_output=True, text=True)
        return earlier != later and done.returncode == 0
