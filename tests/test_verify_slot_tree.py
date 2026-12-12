"""The verify-slot history records the head and tree a run ran at, and the report counts same-tree repeats.

Runs `agent_tools.delivery.verify_slot` as a child against a scratch slot directory, in a throwaway git
repository and outside one, and reads the history it wrote; the report is read from a written history.
Run: just agent-workflow-tests
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone

from agent_tools.delivery import verify_history, verify_slot
from agent_tools.hosts import build_slot
from tests import test_verify_slot as base

TIER = "fast"

HERMETIC_GIT = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
                "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
HEAD_A, TREE_A = "a" * 40, "1" * 40
HEAD_B, TREE_B = "b" * 40, "2" * 40


class HistoryTreeTest(base.SlotHarness, unittest.TestCase):
    def git(self, directory, *args):
        return subprocess.run(["git", "-C", str(directory), *args], check=True, capture_output=True,
                              text=True, env={**os.environ, **HERMETIC_GIT}).stdout.strip()

    def run_in(self, directory):
        self.release("a")
        code, _ = self.finish(self.start("a", cwd=directory))
        self.assertEqual(code, 0)
        return self.history()[-1]

    def test_a_run_in_a_repository_records_its_head_and_tree(self):
        repo = self.repository("alpha")
        (repo / "a.txt").write_text("one\n")
        self.git(repo, "add", "a.txt")
        self.git(repo, "commit", "-q", "-m", "base")
        (repo / "a.txt").write_text("one and an edit\n")
        entry = self.run_in(repo)
        self.assertEqual(entry["head"], self.git(repo, "rev-parse", "HEAD"))
        self.assertNotEqual(entry["tree"], self.git(repo, "rev-parse", "HEAD^{tree}"))
        scratch = repo / ".git" / "scratch-index"  # the working tree's tree, built apart from the code under test
        subprocess.run(["git", "-C", str(repo), "read-tree", "HEAD"], check=True, env={
            **os.environ, **HERMETIC_GIT, "GIT_INDEX_FILE": str(scratch)})
        subprocess.run(["git", "-C", str(repo), "add", "-u"], check=True, env={
            **os.environ, **HERMETIC_GIT, "GIT_INDEX_FILE": str(scratch)})
        edited = subprocess.run(["git", "-C", str(repo), "write-tree"], check=True, capture_output=True,
                                text=True, env={**os.environ, **HERMETIC_GIT,
                                                "GIT_INDEX_FILE": str(scratch)}).stdout.strip()
        self.assertEqual(entry["tree"], edited)

    def test_the_same_argv_in_two_directories_of_a_repository_has_two_digests(self):
        repo = self.repository("alpha")
        self.git(repo, "commit", "-q", "--allow-empty", "-m", "base")
        for name in ("one", "two"):
            (repo / name).mkdir()
        digests = [self.run_in(repo / name)["command_digest"] for name in ("one", "two", "one")]
        self.assertNotEqual(digests[0], digests[1])
        self.assertEqual(digests[0], digests[2])

    def test_a_run_with_a_selection_override_has_another_digest_than_the_plain_run(self):
        repo = self.repository("alpha")
        self.git(repo, "commit", "-q", "--allow-empty", "-m", "base")
        plain = self.run_in(repo)["command_digest"]
        digests = []
        overrides = ({"VERIFIED_TREE_BASE": "a" * 40}, {"VERIFIED_TREE_MEMBERS": '["tests/a.py"]'},
                     {"SUITE_RUNNER_SHARD": "1/4"}, {"SUITE_RUNNER_SHARD": "2/4"},
                     {"SUITE_RUNNER_PART": "1/2"}, {"PYTEST_ADDOPTS": "-k one"},
                     {"SUITE_RUNNER_MEMBER_ENV": "*=MISSING_TOOL=false"})
        for override in overrides:
            with mock.patch.dict(os.environ, override):
                digests.append(self.run_in(repo)["command_digest"])
        self.assertEqual(len({plain, *digests}), len(overrides) + 1)
        self.assertEqual(self.run_in(repo)["command_digest"], plain)

    def test_a_run_outside_a_repository_records_neither(self):
        entry = self.run_in(self.home)
        self.assertIn("head", entry)
        self.assertIn("tree", entry)
        self.assertEqual((entry["head"], entry["tree"]), (None, None))


class RepositoryPathTest(unittest.TestCase):
    def test_a_repository_path_that_is_not_utf8_still_gives_its_revision(self):
        raw = {("--verify", "HEAD"): b"a" * 40 + b"\n",
               ("--show-toplevel", "--show-prefix"): b"/srv/repo\xff\nsub\xfe/\n"}

        def git(argv, **options):  # as subprocess.run: text mode decodes strictly, bytes mode does not
            output = raw[tuple(argv[4:])]
            return subprocess.CompletedProcess(argv, 0, output.decode() if options.get("text") else output, b"")

        with mock.patch.object(verify_slot.subprocess, "run", git), \
                mock.patch.object(verify_slot.verified_tree, "current_tree", return_value="1" * 40) as tree:
            revision = verify_slot.repository_revision(Path("/srv"))
        self.assertEqual(revision, ("a" * 40, "1" * 40, os.fsdecode(b"sub\xfe")))
        self.assertEqual(tree.call_args.args[0], Path(os.fsdecode(b"/srv/repo\xff")))


GIB = 1 << 30
FOOTPRINT_REPORT = {"unit": "byte", "bytes per unit": 1, "errors": [], "total footprint": 3 * GIB, "processes": []}
# The command waits for the sampler's first reading to reach the slot file it holds, then prints the claim it finds there.
READ_CLAIM = (
    "import json, os, time\n"
    "path = os.environ['AGENT_BUILD_SLOT'].rsplit(':', 1)[0]\n"
    "deadline = time.monotonic() + 20\n"
    "claim = {}\n"
    "while time.monotonic() < deadline:\n"
    "    claim = json.loads(open(path).read() or '{}')\n"
    "    if claim.get('used') is not None:\n"
    "        break\n"
    "    time.sleep(0.05)\n"
    "print(json.dumps(claim))\n")


class PooledRunUseTest(base.SlotHarness, unittest.TestCase):
    def test_a_pooled_run_publishes_its_tree_reading_into_the_claim_it_took(self):
        self.declare(memory_budget_gib=30)
        footprint = Path(self.home) / "footprint"
        footprint.write_text(  # answers every read with one report, as `footprint -j <file>` would
            '#!/bin/sh\nwhile [ $# -gt 0 ]; do if [ "$1" = "-j" ]; then dest="$2"; fi; shift; done\n'
            f"printf '%s' '{json.dumps(FOOTPRINT_REPORT)}' > \"$dest\"\n")
        footprint.chmod(0o755)
        env = {**self.env(), "VERIFY_SLOT_FOOTPRINT": str(footprint), "VERIFY_SLOT_TREE_SECONDS": "0.05,0.2"}
        env.pop(build_slot.HANDED_ENV, None)  # an engine's run carries it; this run must take its own slot
        before = time.time()
        completed = subprocess.run(
            [sys.executable, "-m", "agent_tools.delivery.verify_slot", "run", "--", sys.executable, "-c", READ_CLAIM],
            env=env, cwd=self.home, capture_output=True, text=True, timeout=60)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        claim = json.loads(completed.stdout)
        self.assertEqual(claim["used"], 3 * GIB)  # the fixture footprint
        self.assertGreaterEqual(claim["used_at"], before)
        self.assertLess(time.time() - claim["used_at"], 60)
        self.assertEqual(claim["charge"], build_slot.build_budget.UNMEASURED_BYTES)  # nothing else of the claim changed
        self.assertGreaterEqual(claim["admitted_at"], before)


class StalledFilterTest(base.SlotHarness, unittest.TestCase):
    def test_a_stalled_clean_filter_does_not_hold_the_revision_read_past_its_bound(self):
        repo = self.repository("alpha")
        env = {**os.environ, **HERMETIC_GIT}

        def git(*args):
            subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)

        (repo / ".gitattributes").write_text("* filter=stall\n")
        (repo / "a.txt").write_text("one\n")
        git("add", "-A")
        git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "base")
        git("config", "filter.stall.clean", "sleep 5; cat")
        (repo / "a.txt").write_text("one and more\n")
        with mock.patch.object(verify_slot, "GIT_TIMEOUT_SECONDS", 1):
            begun = time.monotonic()
            revision = verify_slot.repository_revision(repo)
            elapsed = time.monotonic() - begun
        self.assertEqual(revision, (None, None, None))
        self.assertLess(elapsed, 4)


class SameTreeReportTest(base.SlotHarness, unittest.TestCase):
    def write_history(self, *records, raw=()):
        self.slots.mkdir(exist_ok=True)
        lines = [json.dumps(record, separators=(",", ":")) for record in records] + list(raw)
        (self.slots / "history.jsonl").write_text("".join(line + "\n" for line in lines))

    def rec(self, hours_ago, code=0, repository="example/alpha", command="just test",
            head=HEAD_A, tree=TREE_A, held=60, started=None, **extra):
        started = started or datetime.now(timezone.utc) - timedelta(hours=hours_ago)
        return {"command": command, "exit": code, "head": head, "held_seconds": held,
                "repository": repository, "started": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "tree": tree, "waited_seconds": 1, **extra}

    def report(self):
        result = subprocess.run(
            [sys.executable, "-m", "agent_tools.delivery.verify_slot", "report"],
            env=self.env(), cwd=self.home, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.splitlines(), result.stderr

    def test_a_run_at_a_tree_that_already_passed_is_counted_as_a_repeat(self):
        self.write_history(self.rec(3), self.rec(2, head=HEAD_B), self.rec(1))
        lines, _ = self.report()
        self.assertEqual(len(lines), 1)
        self.assertIn(" runs=3 ", lines[0])
        self.assertIn(" same_tree=2", lines[0])

    def test_a_repeat_needs_the_same_repository_command_and_tree_and_an_earlier_pass(self):
        self.write_history(
            self.rec(5, tree=TREE_B),
            self.rec(4, repository="example/beta"),
            self.rec(3, command="just lint"),
            self.rec(2, code=1),
            self.rec(1, tree=TREE_A, head=HEAD_B))
        lines, _ = self.report()
        self.assertEqual({line.split(" ", 1)[0]: line for line in lines}.keys(),
                         {"example/alpha", "example/beta"})
        alpha = [line for line in lines if line.startswith("example/alpha ")][0]
        beta = [line for line in lines if line.startswith("example/beta ")][0]
        self.assertIn(" same_tree=0", alpha)
        self.assertIn(" same_tree=0", beta)

    def test_a_failed_run_does_not_make_the_next_one_a_repeat_but_a_pass_does(self):
        self.write_history(self.rec(3, code=1), self.rec(2), self.rec(1))
        self.assertIn(" same_tree=1", self.report()[0][0])

    def test_a_run_that_held_no_slot_is_neither_a_repeat_nor_an_earlier_pass(self):
        self.write_history(self.rec(2), self.rec(1, held=None, code=75))
        self.assertIn(" same_tree=0", self.report()[0][0])
        self.write_history(self.rec(2, held=None, code=0), self.rec(1))
        self.assertIn(" same_tree=0", self.report()[0][0])

    def test_runs_that_carry_no_tree_are_never_repeats(self):
        self.write_history(self.rec(2, head=None, tree=None), self.rec(1, head=None, tree=None))
        self.assertIn(" same_tree=0", self.report()[0][0])

    def test_commands_that_share_their_first_words_but_differ_in_argv_are_not_repeats(self):
        started = datetime.now(timezone.utc) - timedelta(hours=3)

        def row(hours, last):  # four words, so only the whole argv tells the two commands apart
            return verify_history.entry("example/alpha", ["python", "-m", "unittest", last],
                                        started + timedelta(hours=hours), 0.0, 60, 0, 1,
                                        head=HEAD_A, tree=TREE_A)

        one, other = row(0, "tests.test_a"), row(1, "tests.test_b")
        self.assertEqual(one["command"], other["command"])
        self.write_history(one, other)
        self.assertIn(" same_tree=0", self.report()[0][0])
        self.write_history(one, row(1, "tests.test_a"))
        self.assertIn(" same_tree=1", self.report()[0][0])

    def test_two_runs_within_one_wall_clock_second_are_a_repeat_when_the_first_had_ended(self):
        first = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=1)
        begun = first + timedelta(microseconds=100_000)
        again = first + timedelta(microseconds=600_000)

        def micros(moment):
            return (moment - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(microseconds=1)

        self.write_history(
            self.rec(0, started=begun, held=0.1, waited_seconds=0, started_micros=micros(begun)),
            self.rec(0, started=again, held=0.1, waited_seconds=0, started_micros=micros(again)))
        # Both lines carry the same whole-second `started`; only the precise start tells them apart.
        self.assertIn(" same_tree=1", self.report()[0][0])

    def test_a_hold_rounded_to_zero_does_not_end_before_a_run_that_began_during_it(self):
        first = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=1)
        begun = (first - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(microseconds=1)
        line = verify_history.entry("example/alpha", ["just", "test"], first, 0.0, 0.04, 0, 1,
                                    head=HEAD_A, tree=TREE_A)
        later = verify_history.entry("example/alpha", ["just", "test"], first + timedelta(microseconds=20_000),
                                     0.0, 0.04, 0, 1, head=HEAD_A, tree=TREE_A)
        self.assertEqual((line["held_seconds"], line["ended_micros"]), (0.0, begun + 40_000))
        self.write_history(line, later)
        # The 40 ms hold is stored as 0.0; the second run began 20 ms in, while the first still ran.
        self.assertIn(" same_tree=0", self.report()[0][0])

    def test_a_row_with_only_a_command_matches_a_row_with_a_digest_for_the_same_command_words(self):
        self.write_history(self.rec(2), self.rec(1, command_digest="a" * 64))
        self.assertIn(" same_tree=1", self.report()[0][0])
        self.write_history(self.rec(2, command_digest="a" * 64), self.rec(1))
        self.assertIn(" same_tree=1", self.report()[0][0])
        self.write_history(self.rec(2, command="just lint", command_digest="a" * 64), self.rec(1))
        self.assertIn(" same_tree=0", self.report()[0][0])

    def test_a_readable_row_with_an_enormous_hold_does_not_block_the_report(self):
        self.write_history(self.rec(24 * 365, held=1e20), self.rec(2), self.rec(1))
        lines, err = self.report()
        self.assertEqual(len(lines), 1)
        self.assertIn(" runs=2 ", lines[0])
        self.assertIn(" same_tree=1", lines[0])
        self.assertNotIn("Traceback", err)

    def test_a_line_with_only_one_of_head_and_tree_or_a_malformed_one_is_skipped(self):
        self.write_history(
            self.rec(3), {**self.rec(2), "tree": None}, {**self.rec(2), "head": "abc"},
            {**self.rec(2), "tree": 7})
        lines, err = self.report()
        self.assertIn(" runs=1 ", lines[0])
        self.assertIn("skipped 3 unreadable lines", err)

    def test_a_line_with_one_revision_key_present_and_the_other_absent_is_skipped(self):
        no_tree = {key: value for key, value in self.rec(2, head=None).items() if key != "tree"}
        no_head = {key: value for key, value in self.rec(2).items() if key != "head"}
        older = {key: value for key, value in self.rec(2).items() if key not in ("head", "tree")}
        self.write_history(self.rec(3), no_tree, no_head, older)
        lines, err = self.report()
        self.assertIn(" runs=2 ", lines[0])
        self.assertIn("skipped 2 unreadable lines", err)


if __name__ == "__main__":
    unittest.main()
