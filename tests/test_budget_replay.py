"""The budget replay prints what a host's memory budget would have done on one day of slot history (issue 2638, owner answer 7)."""

from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agent_tools.delivery import verify_history
from agent_tools.hosts import budget_replay

TIER = "fast"  # standard library only; one temporary history file

GIB = 1 << 30
REPOSITORY = "fagenorn/nix-config"
DAY = datetime(2026, 12, 10, tzinfo=timezone.utc)
RUNNER = "_github-runner-1"


def at(hours: int, minutes: int = 0, seconds: int = 0, days: int = 0) -> datetime:
    return DAY + timedelta(days=days, hours=hours, minutes=minutes, seconds=seconds)


def line(recipe: str, started: datetime, held: float | None, *, waited: float = 0.0, code: int = 0, lane: str = "long",
         owner: str | None = None, account: str | None = None, peak: float | None = None, outer: bool = False,
         bare: bool = False) -> dict:
    """One history line of `just <recipe>`; `bare` drops what a generation before issue 2638 did not write."""
    record = verify_history.entry(REPOSITORY, ["just", recipe], started, waited, held, code, None, owner=owner, lane=lane,
                                  account=account, tree_peak_bytes=None if peak is None else round(peak * GIB),
                                  tree_peak_at=None if peak is None else started.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                  tree_peak_outer=outer)
    if bare:
        del record["ci"], record["kind"]
    return record


def fixture() -> list[dict]:
    week = [line("heavy", at(12, step, days=-5), 600.0, peak=20.0) for step in range(6)]  # charged 20 GiB
    week += [line("test", at(12, step, days=-5), 60.0, peak=0.5) for step in range(6)]
    week += [line("fmt", at(13, step, days=-4), 10.0, peak=1.0) for step in range(5)]  # short runs: a p90 of 1 GiB for the kind
    day = [
        line("test", at(23, 55, days=-1), 600.0, peak=0.5),  # started the day before, ended 00:05 on the day
        line("test", at(9), 1200.0, account=RUNNER, peak=3.0),  # CI: with the next, 8 GiB held at once
        line("test", at(9, 10), 1200.0, account=RUNNER, peak=5.0),
        line("test", at(10, 5), 600.0, account=RUNNER, peak=3.0),  # CI starts beside a full pool
        line("heavy", at(10), 900.0, owner="s1", peak=20.0),
        line("heavy", at(10, 0, 30), 900.0, owner="s2", peak=20.0),  # waits for the first: 870 s
        line("test", at(11), 60.0, peak=0.5, bare=True),  # lines that name no account
        line("test", at(11, 0, 5), 60.0, peak=0.5, bare=True),
        line("lint", at(12), 300.0, code=143, peak=4.0),  # a killed holder: an occupant
        line("lint", at(12, 5), None, waited=100.0, code=143),  # a killed waiter: counted only
        line("fmt", at(13), 1.0),  # ended before the first reading: imputed 1 GiB
        line("fmt", at(13, 1), 1.0),
        line("check", at(13, 2), 1.0),  # a kind with no short run: 0.5 GiB
        line("fmt", at(13, 3), 1.0, outer=True),  # inside an outer run's peak: adds nothing
        line("test", at(14), 40.0),  # a failed sampler: modelled at the kind's charge
        line("test", at(14, 5), 60.0, lane="build-slot", peak=0.5),
        line("test", at(23, 59), 300.0, peak=0.5),  # ends the next day
    ]
    return week + day


class BudgetReplayTest(unittest.TestCase):
    def replay(self, *arguments: str, records: list[dict] | None = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as scratch, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            path = Path(scratch) / verify_history.HISTORY_FILE
            for record in fixture() if records is None else records:
                verify_history.append(path, record)
            code = budget_replay.main([str(path), "--day", "2026-12-10", *arguments])
        return code, out.getvalue(), err.getvalue()

    def test_a_fixture_day_prints_its_waits_ci_peak_peakless_figure_and_lowest_free_and_refuses_a_floor_crossing(self) -> None:
        code, out, err = self.replay("--headroom-gib", "43", "--floor-gib", "10")
        self.assertEqual((code, err), (0, ""), out)
        for expected in (
            "requests: 13 (waits over 600 s: 1, longest wait: 870.0 s)",
            "build-slot lines: 1 (waits over 600 s: 0, longest wait: 0.0 s)",
            "started the day before: 1",
            "killed holders: 1 (replayed as occupants)",
            "killed waiters: 1 (counted only)",
            "CI lines: 3 (admitted by the verify_slots count of 4, longest wait: 0.0 s)",
            "lowest free memory: 20.0 GiB (floor 10.0 GiB)",
            "CI held peak: 8.0 GiB; effective budget: 22.0 GiB (declared 30.0 GiB)",
            "lines with no account: 2",
            "peakless lines under 5 s: 3",
            "  fagenorn/nix-config just fmt: 2 at 1.0 GiB",
            "  fagenorn/nix-config just check: 1 at 0.5 GiB",
            "peakless lines of 5 s or more, modelled at the kind's charge: 1",
            "ownerless held peak (for information): 8.0 GiB",
        ):
            self.assertIn(expected, out.splitlines())
        self.assertIn("long-lane lines that ended on 2026-12-10 UTC", out)
        self.assertIn("exit 143", out)

        code, out, err = self.replay("--headroom-gib", "25", "--floor-gib", "10")
        self.assertEqual(code, 1, out)
        self.assertIn("refused", err)
        # the 20 GiB charge runs alone above the floor margin at 10:00 (25 less 20 is 5 free), and the CI line of 10:05 starts
        # beside it (3 GiB more): 25 - 20 - 3
        self.assertIn("lowest free memory: 2.0 GiB (floor 10.0 GiB)", out.splitlines())
        self.assertIn("lowest free memory reached at 2026-12-10T10:05:00Z", out.splitlines())

    def test_a_suite_check_kind_with_no_earlier_sample_is_replayed_at_its_20_gib_charge_not_8(self) -> None:
        # two overlapping long-lane lines of the kind `lite-checks`, nothing measured: at 8 GiB each both fit the 30 GiB budget at
        # once (no wait); at the 20 GiB the live admission charges, the second waits for the first to end (900 - 30 = 870 s)
        checks = [{**line("test", at(10, 0, offset), 900.0), "kind": "lite-checks"} for offset in (0, 30)]
        code, out, err = self.replay("--headroom-gib", "43", "--floor-gib", "10", records=checks)
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("requests: 2 (waits over 600 s: 1, longest wait: 870.0 s)", out.splitlines())


if __name__ == "__main__":
    unittest.main()
