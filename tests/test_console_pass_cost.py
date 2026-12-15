"""The read-only pass-cost command: one rebuild pass's cost by stage and by read, over a copy of the store (#2590).

Run: just agent-workflow-tests
"""
import contextlib
import hashlib
import io
import re
import shutil
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from agent_tools.console import pass_cost, service

from . import console_test_support as support
from .test_console_briefs import GOAL_TEXT
from .test_console_writes import Case
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

TIER = "fast"  # a local service on a free port and its sqlite log
PASSES = 3
NAMED_STAGES = ("_next_numbers", "pickle", "digest", "unpickle", "derive_view [owner]", "derive_view [guests]",
                "encode_view", "publish", "pass total")
UNCHANGED_STAGES = ("pass: _input_signature", "pass: service._same_signature", "pass (rest)", "pass total")
MEMBERS = ("view_inputs: capacity.capacity_view", "view_inputs: digest.digest", "view_inputs: _gone_sprints",
           "view_inputs: _accounted", "derive [owner]: held_checks.daily_cards")
SESSIONS = ("s-known-1", "s-known-2", "s-known-3")  # stored sessions, each a `session.seen` row with its profile (issue 2568)


def stamp(at):
    return at.astimezone(timezone.utc).isoformat(timespec="microseconds")


def table(output, heading):
    """The rows of the markdown table under `## heading`, as lists of cells."""
    section = output.split(f"## {heading}\n", 1)[1].split("\n## ", 1)[0]
    rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in section.splitlines() if line.startswith("|")]
    return rows[2:]  # the header and its rule


def digest_of(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def standing(path):
    path = Path(path)
    return digest_of(path), path.stat().st_mtime_ns, sorted(entry.name for entry in path.parent.iterdir())


def count_events(store, until=None):
    with contextlib.closing(sqlite3.connect(f"file:{store}?mode=ro", uri=True)) as connection:
        return connection.execute("SELECT count(*) FROM events WHERE at <= ?", (until or "9",)).fetchone()[0]


class PassCostTest(Case):
    def fixture(self):
        """A store of events written at three known instants, the service that wrote it closed."""
        base = datetime.now(timezone.utc) - timedelta(hours=3)
        self.first, self.second, self.third = (base + timedelta(hours=n) for n in range(3))
        text = [stamp(self.first)]
        support.write_registry(self.registry, support.entries(2))
        svc = self.start(log_clock=lambda: text[0])
        text[0] = stamp(self.second)
        svc.state_goal("owner/p01", GOAL_TEXT)  # the open sprint `_quota_wait` is timed over
        svc.log.append([("session.seen", "owner/p01", {
            "session_id": session_id, "cwd": "/srv/p01", "repo": "/srv/p01", "state": "idle", "name": f"manager-{number}",
            "profile": "work"}) for number, session_id in enumerate(SESSIONS)])
        text[0] = stamp(self.third)
        svc.record_look()
        svc.state_goal("owner/p00", GOAL_TEXT)
        svc.close()

    def run_command(self, *arguments):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = pass_cost.main(["--store", str(self.store), "--registry", str(self.registry), *arguments])
        self.assertEqual(code, 0)
        return out.getvalue()

    def test_a_pass_over_unchanged_inputs_that_derives_is_refused_not_reported_as_unchanged(self):
        self.fixture()
        fresh = iter(range(10**6))  # every digest differs: neither the signature compare nor the key compare finds the inputs unchanged
        with mock.patch.object(service, "_same_signature", return_value=False), \
                mock.patch.object(service.hashlib, "sha256", lambda *_: mock.Mock(digest=lambda: next(fresh).to_bytes(8, "big"))):
            with self.assertRaisesRegex(RuntimeError, "unchanged inputs derived the view"):
                self.run_command("--passes", "1")

    def test_a_pass_over_unchanged_inputs_that_planned_is_refused_though_the_key_compare_skipped_its_derive(self):
        """#2590 M3: a signature compare that misses falls back to `_plan` and the key compare, whose cost is no signature compare's."""
        self.fixture()
        with mock.patch.object(service, "_same_signature", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "unchanged inputs planned the view"):
                self.run_command("--passes", "1")

    def test_the_table_names_every_stage_and_read_and_leaves_the_source_store_untouched(self):
        self.fixture()
        marker = self.store.parent / "marker"
        marker.write_text("read inside the pass")
        scratch = Path(tempfile.mkdtemp(prefix="pass-cost-scratch-"))
        self.addCleanup(shutil.rmtree, scratch, True)
        before = (standing(self.store), standing(self.registry), marker.read_bytes())
        total = count_events(self.store)
        replayed = count_events(self.store, stamp(self.second))
        self.assertLess(replayed, total)
        original = service.ConsoleService._gone_sprints

        def reading(svc):  # a file read made inside the pass, named by the code that asked for it
            with open(marker, "rb"):
                pass
            return original(svc)

        with mock.patch.object(tempfile, "tempdir", str(scratch)), \
                mock.patch.object(service.ConsoleService, "_gone_sprints", reading):
            output = self.run_command("--passes", str(PASSES))
            until = self.run_command("--passes", "1", "--until", stamp(self.second))

        stages = table(output, "Stages")
        names = [row[0] for row in stages]
        self.assertEqual(len(names), len(set(names)), "a stage has more than one row")
        for name in (*NAMED_STAGES, *MEMBERS):
            self.assertIn(name, names)
        pass_total = float(next(row for row in stages if row[0] == "pass total")[2])
        parts = [float(row[2]) for row in stages if row[0] != "pass total"]
        self.assertAlmostEqual(sum(parts), pass_total, delta=1e-4)
        self.assertGreater(pass_total, 0)

        poll = table(output, "Poll")  # `_quota_wait` over every open sprint, beside the median full pass
        self.assertEqual([row[0] for row in poll], ["_quota_wait"])
        poll_seconds, poll_pass, poll_percent = (float(cell) for cell in poll[0][1:])
        self.assertGreaterEqual(poll_seconds, 0)
        self.assertEqual(poll_pass, float(next(row for row in stages if row[0] == "pass total")[1]))
        self.assertAlmostEqual(poll_percent, 100 * poll_seconds / poll_pass, delta=100e-6 / poll_pass + 0.01)

        unchanged = table(output, "Unchanged pass")  # a pass over inputs the last pass drew: the signature compare alone
        unchanged_names = [row[0] for row in unchanged]
        for name in UNCHANGED_STAGES:
            self.assertIn(name, unchanged_names)
        for name in ("derive_view [owner]", "encode_view", "publish", "pickle"):
            self.assertNotIn(name, unchanged_names, "an unchanged pass planned, derived or published")
        unchanged_total = float(next(row for row in unchanged if row[0] == "pass total")[2])
        self.assertAlmostEqual(sum(float(row[2]) for row in unchanged if row[0] != "pass total"), unchanged_total,
                               delta=1e-4)
        self.assertGreater(unchanged_total, 0)

        reads = {(row[0], row[1]): (int(row[2]), float(row[3])) for row in table(output, "Reads")}
        count, seconds = reads[("service.ConsoleService._view_inputs", "open")]
        self.assertEqual(count, 1)  # the marker, once for the pass
        self.assertGreaterEqual(seconds, 0)
        self.assertFalse([caller for caller, _ in reads if "pass_cost" in caller])

        facts = dict(re.findall(r"^- ([a-z ]+): (\d+)", output.split("## Store facts\n", 1)[1], re.M))
        self.assertEqual(int(facts["events"]), total)
        self.assertEqual(int(facts["sprints"]), 2)  # the two goals stated
        self.assertGreater(int(facts["key bytes"]), 0)
        self.assertEqual(int(facts["sessions"]), len(SESSIONS))
        until_facts = dict(re.findall(r"^- ([a-z ]+): (\d+)", until.split("## Store facts\n", 1)[1], re.M))
        self.assertEqual(int(until_facts["events"]), replayed)  # the later events are dropped
        self.assertEqual(int(until_facts["sprints"]), 1)  # the goal stated after the time is not replayed
        self.assertEqual(int(until_facts["sessions"]), len(SESSIONS))  # their rows were written at that time

        self.assertEqual((standing(self.store), standing(self.registry), marker.read_bytes()), before)
        self.assertEqual(list(scratch.iterdir()), [], "the copy is deleted when the command exits")


if __name__ == "__main__":
    unittest.main()
