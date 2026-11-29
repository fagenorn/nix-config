"""The job-time command of `agent_tools.delivery.job_time`.

Measures the median against the budget, the one marked issue, the trusted filer, the exact
issue text, the run and job listings of `file`, the merge-run boundary and the skipped red
runs of `observed`, the cache lines, the saved-since-the-merge reading and the skipped red
runs of `reused`, the argument refusals and the committed wrappers run end to end against a
fake `gh`, over a stub tracker and a stub forge.
"""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from agent_tools.delivery import job_time
from agent_tools.delivery.cleanup_issue import Issue, Refusal
from agent_tools.delivery.job_time import MARKER, GitHubJobTime, Reading, draft, run
from tests.test_branch_protection import (
    CLEANUP_WORKFLOW,
    WORKFLOW,
    WORKFLOWS,
    _top_level_block,
    green_without_work,
    job_blocks,
    job_if_expression,
    job_names,
    job_permission_lines,
    required_contexts,
    required_jobs,
    step_blocks,
    step_env,
    workflow_permissions,
)

TIER = "integration"  # this module reads the git index and runs a wrapper

REPO_ROOT = Path(__file__).resolve().parents[1]
JOB_TIME_WORKFLOW = WORKFLOWS / "job-time.yaml"
WRAPPER = "home/common/verify-pending/checks/dotnet-job-wall"
REUSE_WRAPPER = "home/common/verify-pending/checks/dotnet-store-reuse-wall"
LOGS = "repos/o/r/actions/jobs/{}/logs"
MERGE = "a" * 40
LISTING = "repos/o/r/actions/workflows/ci.yaml/runs?branch=main&event=push"
JOBS = "repos/o/r/actions/runs/{}/jobs?filter=latest&per_page=100"
ALL_JOBS = "repos/o/r/actions/runs/{}/jobs?filter=all&per_page=100"
START = datetime(2026, 11, 27, 10, 0, 0, tzinfo=timezone.utc)
NET = ".NET Solution"


class StubTracker:
    def __init__(self, issues=(), trusted=True):
        self.issues = list(issues)
        self.trusted = trusted
        self.created = []

    def open_issues(self):
        return self.issues

    def trusted_writer(self):
        return self.trusted

    def create(self, title, body):
        self.created.append((title, body))
        return 101


def issue(number, body):
    return Issue(number, body)


class RunTest(unittest.TestCase):
    def test_ten_green_runs_at_the_budget_file_one_issue_naming_the_job(self):
        tracker = StubTracker()

        outcome = run(tracker, [240_000] * 10, "main")

        self.assertEqual((outcome.action, outcome.issue), ("filed", 101))
        self.assertEqual(len(tracker.created), 1)
        self.assertIn(NET, tracker.created[0][0])
        self.assertIn("240.0 s", tracker.created[0][0])

    def test_a_median_under_the_budget_files_nothing(self):
        tracker = StubTracker()

        outcome = run(tracker, [239_999] * 10, "main")

        self.assertEqual(outcome.action, "within")
        self.assertEqual(tracker.created, [])

    def test_nine_green_runs_file_nothing(self):
        tracker = StubTracker()

        outcome = run(tracker, [300_000] * 9, "main")

        self.assertEqual((outcome.action, outcome.reading.runs), ("too_few", 9))
        self.assertEqual(tracker.created, [])

    def test_an_open_job_time_issue_files_nothing(self):
        tracker = StubTracker([
            issue(7, f"intro\n{MARKER}  \n"), issue(5, f"{MARKER}\r\nmore"),
            issue(3, f"see {MARKER} in a sentence")])

        outcome = run(tracker, [300_000] * 10, "main")

        self.assertEqual((outcome.action, outcome.issue), ("open", 5))
        self.assertEqual(tracker.created, [])

    def test_a_filer_that_would_not_be_trusted_files_nothing(self):
        tracker = StubTracker(trusted=False)

        with self.assertRaises(Refusal):
            run(tracker, [300_000] * 10, "main")

        self.assertEqual(tracker.created, [])

    def test_the_issue_text_is_exact(self):
        title, body = draft(Reading(10, 250_000), "main")

        self.assertEqual(
            title,
            "Job time: the .NET Solution job's median wall time over the last 10 green runs is "
            "250.0 s, not under the 240 s budget")
        self.assertEqual(
            body,
            "<!-- agent:job-time v1 -->\n"
            "The median wall time of the .NET Solution job over the last 10 green push runs of "
            "ci.yaml on main is 250.0 s, not under the 240 s budget.\n\n"
            "## What to change\n\n"
            "Make the .NET Solution job faster (its Nix store cache, its build or its tests) "
            "until the median of its last 10 green runs is under 240 s. A slow run never fails "
            "a change; this issue is the only signal.\n\n"
            "## Acceptance criteria\n\n"
            "- [ ] [evidence] The median wall time of the .NET Solution job over the last 10 "
            "green push runs on main is under 240 s — measured: the Job Time job log on "
            'main prints "action": "within"\n')


def stamp(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def make_run(run_id, conclusion="success", status="completed"):
    return {"id": run_id, "head_sha": MERGE if run_id == 100 else f"{run_id:040x}",
            "created_at": stamp(START + timedelta(minutes=run_id - 100)),
            "status": status, "conclusion": conclusion}


LOG_BASE = datetime(2026, 11, 28, 15, 16, 0, tzinfo=timezone.utc)
CACHE_STEP_NAME = "Restore and save the Nix store"


def make_step(name, begin, end):
    """A completed step that ran from `begin` to `end` seconds after `LOG_BASE`."""
    return {"name": name, "status": "completed", "conclusion": "success",
            "started_at": stamp(LOG_BASE + timedelta(seconds=begin)),
            "completed_at": stamp(LOG_BASE + timedelta(seconds=end))}


def make_steps():
    """The steps of the job: the cache step restores in seconds 10-20, its post step saves in 100-110."""
    return [make_step("Checkout", 0, 5), make_step(CACHE_STEP_NAME, 10, 20),
            make_step("Run the .NET tests", 30, 90), make_step(f"Post {CACHE_STEP_NAME}", 100, 110),
            make_step("Post Checkout", 111, 115)]


def make_job(wall, name=NET, status="completed", conclusion="success", run_id=100, attempt=1):
    begun = START + timedelta(minutes=run_id - 100)
    return {"id": run_id * 10 + attempt - 1, "run_attempt": attempt, "name": name,
            "status": status, "conclusion": conclusion, "steps": make_steps(),
            "started_at": stamp(begun), "completed_at": stamp(begun + timedelta(seconds=wall))}


class SamplesTest(unittest.TestCase):
    def test_only_green_jobs_of_green_runs_count_and_reading_stops_at_ten(self):
        runs = {
            214: ("success", make_job(100, conclusion="failure", run_id=214)),
            213: ("success", None),
            212: ("success", make_job(100, status="in_progress", conclusion=None, run_id=212)),
            211: ("failure", make_job(100, run_id=211)),
        }
        for run_id in range(200, 211):
            runs[run_id] = ("success", make_job(run_id, run_id=run_id))
        listing = {"workflow_runs": [make_run(run_id, conclusion)
                                     for run_id, (conclusion, _) in runs.items()]}
        read = []

        def api_get(path):
            read.append(path)
            if path.startswith("repos/o/r/actions/workflows/"):
                return listing
            run_id = int(path.split("/runs/")[1].split("/")[0])
            job = runs[run_id][1]
            return {"jobs": [make_job(1, name="Nix Eval")] + ([job] if job else [])}

        with mock.patch.object(job_time.forge_api, "api_get", side_effect=api_get):
            found = GitHubJobTime("o/r", "main").samples()

        self.assertEqual(found, [run_id * 1000 for run_id in range(210, 200, -1)])
        self.assertEqual(read[0], f"{LISTING}&status=completed&per_page=50")
        self.assertNotIn(JOBS.format(211), read)
        self.assertTrue(all(path.endswith("jobs?filter=latest&per_page=100") for path in read[1:]))

    def test_a_listing_without_runs_is_a_payload_error(self):
        with mock.patch.object(job_time.forge_api, "api_get", return_value={"workflow_runs": 3}), \
                self.assertRaises(job_time.forge_api.ForgeError):
            GitHubJobTime("o/r", "main").samples()


class World:
    """A forge for `observed`: the merge run 100 and runs after it, each with a `.NET Solution` job."""

    def __init__(self, walls, conclusions=None, jobs=None, merge=True):
        self.walls = walls
        self.conclusions = conclusions or {}
        self.jobs = jobs or {}
        self.merge = merge

    def runs(self):
        return [make_run(run_id, self.conclusions.get(run_id, "success"))
                for run_id in sorted(self.walls)]

    def gets(self):
        gets = {f"{LISTING}&head_sha={MERGE}&per_page=100":
                {"workflow_runs": [make_run(100)] if self.merge else []}}
        for run_id, wall in self.walls.items():
            gets[JOBS.format(run_id)] = {"jobs": [
                make_job(1, name="Nix Eval", run_id=run_id),
                self.jobs.get(run_id) or make_job(wall, run_id=run_id)]}
        return gets

    def pages(self):
        runs = list(reversed(self.runs()))
        return {f"{LISTING}&created=>={stamp(START)}&per_page=100": [{"workflow_runs": runs}]}


class Called(tuple):
    """(exit code, parsed stdout or None, stderr, api paths read), with `got` the api paths
    answered and `read` the job-log paths answered."""

    def __new__(cls, code, line, err, got, read):
        found = super().__new__(cls, (code, line, err, got))
        found.got, found.read = got, read
        return found


def call(argv, gets=None, pages=None, logs=None):
    """A `Called` of `job_time.main(argv)` over a stub forge."""
    got, read = [], []

    def api_get(path):
        got.append(path)
        return gets[path]

    def api_pages(path):
        got.append(path)
        return pages[path]

    def run_gh(gh_argv):
        read.append(gh_argv[-1])
        return 0, logs[gh_argv[-1]]
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(job_time.forge_api, "api_get", side_effect=api_get), \
            mock.patch.object(job_time.forge_api, "api_pages", side_effect=api_pages), \
            mock.patch.object(job_time.forge_api, "run_gh", side_effect=run_gh), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = job_time.main(argv)
    return Called(code, (json.loads(out.getvalue()) if out.getvalue() else None), err.getvalue(),
                  got, read)


def observed(world, runs="10"):
    argv = ["observed", "--repo", "o/r", "--branch", "main", "--merge", MERGE, "--runs", runs]
    return call(argv, world.gets(), world.pages())


class ObservedTest(unittest.TestCase):
    def test_observed_counts_only_green_runs_after_the_merge(self):
        nine = World({run_id: 200 for run_id in range(100, 110)})
        code, line, _, _ = observed(nine)
        self.assertEqual((code, line["state"]), (75, "not_yet"))

        ten = World({run_id: 200 for run_id in range(100, 111)})
        code, line, _, _ = observed(ten)
        self.assertEqual((code, line["state"]), (0, "met"))
        self.assertEqual([row["run"] for row in line["runs"]], list(range(101, 111)))
        self.assertEqual(line["budget_seconds"], 240.0)
        self.assertEqual(line["job"], NET)

        gets = nine.gets()
        gets[f"{LISTING}&head_sha={MERGE}&per_page=100"] = {"workflow_runs": []}
        self.assertEqual(call(["observed", "--repo", "o/r", "--branch", "main", "--merge", MERGE,
                               "--runs", "10"], gets, nine.pages())[0], 75)

    def test_observed_skips_red_runs_and_judges_the_median_against_the_budget(self):
        def world(walls):
            return World(
                {100: 1, 101: walls[0], 102: 200, 103: 200, 104: walls[1], 105: walls[2],
                 106: walls[3]},
                conclusions={103: "failure"},
                jobs={102: make_job(200, conclusion="failure", run_id=102)})

        code, line, _, read = observed(world([200, 230, 239, 250]), "4")
        self.assertEqual((code, line["state"], line["median_seconds"]), (0, "met", 234.5))
        self.assertEqual([row["run"] for row in line["runs"]], [101, 104, 105, 106])
        self.assertNotIn(JOBS.format(103), read)

        code, line, _, _ = observed(world([240, 240, 240, 240]), "4")
        self.assertEqual((code, line["state"]), (1, "not_met"))


def logged(*lines, at=12):
    """The lines stamped `at` seconds after `LOG_BASE`, as the runner stamps a log."""
    moment = (LOG_BASE + timedelta(seconds=at)).strftime("%Y-%m-%dT%H:%M:%S")
    return "".join(f"{moment}.4672868Z {line}\n" for line in lines)


def saved_log(key):
    """The save, as a real post step logs it: no group header, only a bare `Post job cleanup.`."""
    return logged("##[group]Run nix build --no-link .#checks", at=95) + logged(
        "Post job cleanup.", f'Searching for a cache with the key "{key}".',
        f'Saving a new cache with the key "{key}".', "Saved the new cache.", at=105)


def restored_log(key):
    return logged("##[group]Run nix-community/cache-nix-action@v7",
                  f'Restoring a cache with the key "{key}".', "Finished restoring the cache.")


def miss_log():
    return logged("##[group]Run nix-community/cache-nix-action@v7",
                  'Could not find a cache with the given "primary-key" and "paths".',
                  'Searching for a cache using the "restore-prefixes-first-match":',
                  "Could not find a cache.")


def other_step_log(key):
    """A step that is not the cache action printing the cache action's lines."""
    return logged("##[group]Run echo test", f'Restoring a cache with the key "{key}".',
                  "Finished restoring the cache.", f'Saving a new cache with the key "{key}".',
                  "Saved the new cache.", at=50)


class ReuseWorld:
    """A forge for `reused`: `runs` maps a run id (100 is the merge run) to its run conclusion,
    job conclusion, wall seconds and job log; the run conclusion `in_progress` is a running run.
    `reruns` maps a run id to its later attempts, each a `(conclusion, wall, log)`; a rerun's job
    id is the run id times 10 plus its attempt number minus 1."""

    def __init__(self, runs, merge=True, jobs=None, reruns=None):
        self.table = runs
        self.merge = merge
        self.jobs = jobs or {}
        self.reruns = reruns or {}

    def runs(self):
        return [make_run(run_id, None, "in_progress") if conclusion == "in_progress"
                else make_run(run_id, conclusion)
                for run_id, (conclusion, _, _, _) in sorted(self.table.items())]

    def gets(self):
        gets = {f"{LISTING}&head_sha={MERGE}&per_page=100":
                {"workflow_runs": [make_run(100)] if self.merge else []}}
        return gets

    def attempts(self, run_id):
        _, conclusion, wall, _ = self.table[run_id]
        return [make_job(1, name="Nix Eval", run_id=run_id),
                self.jobs.get(run_id) or make_job(wall, conclusion=conclusion, run_id=run_id)] + [
            make_job(wall, conclusion=conclusion, run_id=run_id, attempt=number)
            for number, (conclusion, wall, _) in enumerate(self.reruns.get(run_id, []), 2)]

    def pages(self):
        pages = {f"{LISTING}&created=>={stamp(START)}&per_page=100":
                 [{"workflow_runs": list(reversed(self.runs()))}]}
        for run_id in self.table:
            pages[ALL_JOBS.format(run_id)] = [{"jobs": self.attempts(run_id)}]
        return pages

    def logs(self):
        logs = {LOGS.format(run_id * 10): text for run_id, (_, _, _, text) in self.table.items()}
        for run_id, later in self.reruns.items():
            for number, (_, _, text) in enumerate(later, 2):
                logs[LOGS.format(run_id * 10 + number - 1)] = text
        return logs


def reused(world):
    argv = ["reused", "--repo", "o/r", "--branch", "main", "--merge", MERGE]
    return call(argv, world.gets(), world.pages(), world.logs())


def green(wall, log):
    return ("success", "success", wall, log)


class ReusedTest(unittest.TestCase):
    def test_the_first_green_run_restoring_a_store_saved_since_the_merge_is_the_reading(self):
        world = ReuseWorld({100: green(100, saved_log("K1")), 101: green(200, restored_log("K1"))})

        code, line, _, _ = reused(world)

        self.assertEqual(code, 0)
        self.assertEqual(line, {
            "state": "met", "job": NET, "saving_run": 100, "reading_run": 101, "reading_job": 1010,
            "key": "K1", "wall_seconds": 200.0, "budget_seconds": 240.0})

    def test_a_cold_or_pre_merge_store_is_not_the_reading(self):
        world = ReuseWorld({
            100: green(100, restored_log("K0")),
            101: green(150, miss_log() + saved_log("K1")),
            102: green(230, restored_log("K1"))})

        code, line, _, _ = reused(world)

        self.assertEqual(code, 0)
        self.assertEqual((line["saving_run"], line["reading_run"], line["wall_seconds"]),
                         (101, 102, 230.0))

    def test_a_reading_at_the_budget_is_not_met(self):
        world = ReuseWorld({100: green(100, saved_log("K1")), 101: green(240, restored_log("K1"))})

        code, line, _, _ = reused(world)

        self.assertEqual((code, line["state"]), (1, "not_met"))

    def test_nothing_read_is_not_yet(self):
        nothing = {"state": "not_yet", "job": NET, "saving_run": None, "reading_run": None,
                   "reading_job": None, "key": None, "wall_seconds": None, "budget_seconds": 240.0}
        with self.subTest("no merge run"):
            code, line, _, _ = reused(ReuseWorld({101: green(200, restored_log("K1"))}, merge=False))
            self.assertEqual((code, line), (75, nothing))
        with self.subTest("only a saving run"):
            code, line, _, _ = reused(ReuseWorld({100: green(100, saved_log("K1"))}))
            self.assertEqual((code, line), (75, dict(nothing, saving_run=100, key="K1")))
        with self.subTest("a running run ends the walk"):
            world = ReuseWorld({
                100: green(100, saved_log("K1")),
                101: ("in_progress", "success", 100, ""),
                102: green(200, restored_log("K1"))})
            result = reused(world)
            self.assertEqual((result[0], result[1]["state"]), (75, "not_yet"))
            self.assertNotIn(LOGS.format(1020), result.read)

    def test_a_red_job_neither_saves_nor_reads(self):
        with self.subTest("a red saving job"):
            world = ReuseWorld({
                100: ("success", "failure", 100, saved_log("K1")),
                101: green(200, restored_log("K1"))})
            result = reused(world)
            self.assertEqual(result[0], 75)
            self.assertNotIn(LOGS.format(1000), result.read)
        with self.subTest("a red reading job"):
            world = ReuseWorld({
                100: green(100, saved_log("K1")),
                101: ("success", "failure", 100, restored_log("K1")),
                102: green(210, restored_log("K1"))})
            code, line, _, _ = reused(world)
            self.assertEqual((code, line["reading_run"]), (0, 102))

    def test_a_job_without_an_id_is_exit_2(self):
        bare = {key: value for key, value in make_job(100).items() if key != "id"}
        world = ReuseWorld({100: green(100, saved_log("K1")), 101: green(200, restored_log("K1"))},
                           jobs={100: bare})

        code, line, err, _ = reused(world)

        self.assertEqual((code, line), (2, None))
        self.assertTrue(err.startswith("job-time: "), err)

    def test_a_red_run_with_a_green_job_neither_saves_nor_reads(self):
        with self.subTest("a red saving run"):
            world = ReuseWorld({
                100: ("failure", "success", 100, saved_log("K1")),
                101: green(200, restored_log("K1"))})
            result = reused(world)
            self.assertEqual(result[0], 75)
            self.assertIsNone(result[1]["saving_run"])
            self.assertFalse([path for path in result.got if "runs/100/jobs" in path])
            self.assertNotIn(LOGS.format(1000), result.read)
        with self.subTest("a red reading run"):
            world = ReuseWorld({
                100: green(100, saved_log("K1")),
                101: ("failure", "success", 100, restored_log("K1")),
                102: green(210, restored_log("K1"))})
            result = reused(world)
            code, line = result[0], result[1]
            self.assertEqual(code, 0)
            self.assertEqual((line["reading_run"], line["reading_job"], line["wall_seconds"]),
                             (102, 1020, 210.0))
            self.assertNotIn(LOGS.format(1010), result.read)

    def test_a_rerun_does_not_erase_the_save_of_an_earlier_attempt(self):
        world = ReuseWorld(
            {100: green(150, saved_log("K")),
             101: green(180, restored_log("K")),
             102: green(200, miss_log())},
            reruns={100: [("success", 90, restored_log("K"))]})

        code, line, _, _ = reused(world)

        self.assertEqual(code, 0)
        self.assertEqual((line["saving_run"], line["reading_run"], line["reading_job"], line["wall_seconds"]),
                         (100, 101, 1010, 180.0))

    def test_every_green_attempt_is_read_but_a_red_one_is_not(self):
        world = ReuseWorld(
            {100: green(100, saved_log("K")), 101: green(200, miss_log())},
            reruns={100: [("failure", 90, saved_log("X")), ("success", 95, miss_log())],
                    101: [("success", 120, restored_log("K"))]})

        result = reused(world)

        self.assertEqual((result[0], result[1]["reading_run"], result[1]["reading_job"]), (0, 101, 1011))
        self.assertNotIn(LOGS.format(1001), result.read)

    def test_a_run_whose_latest_attempt_is_red_is_skipped(self):
        world = ReuseWorld(
            {100: green(100, saved_log("K")), 101: green(200, restored_log("K"))},
            reruns={101: [("failure", 90, restored_log("K"))]})

        result = reused(world)

        self.assertEqual(result[0], 75)
        self.assertNotIn(LOGS.format(1010), result.read)

    def test_cache_lines_of_another_step_are_not_evidence(self):
        with self.subTest("a cold job whose test prints restore lines"):
            world = ReuseWorld({100: green(100, saved_log("K")),
                                101: green(120, miss_log() + other_step_log("K"))})
            self.assertEqual(reused(world)[0], 75)
        with self.subTest("a save printed by another step"):
            world = ReuseWorld({100: green(100, other_step_log("K")), 101: green(120, restored_log("K"))})
            code, line, _, _ = reused(world)
            self.assertEqual((code, line["saving_run"]), (75, None))

    def test_only_a_key_saved_since_the_merge_is_a_reuse(self):
        with self.subTest("a store from before the merge"):
            world = ReuseWorld({100: green(100, saved_log("K1")), 101: green(120, restored_log("K0"))})
            code, line, _, _ = reused(world)
            self.assertEqual((code, line["saving_run"], line["key"]), (75, 100, "K1"))
            self.assertEqual((line["reading_run"], line["reading_job"]), (None, None))
        with self.subTest("a later run restoring the saved key"):
            world = ReuseWorld({
                100: green(100, saved_log("K1")),
                101: green(120, restored_log("K0")),
                102: green(220, restored_log("K1"))})
            code, line, _, _ = reused(world)
            self.assertEqual(code, 0)
            self.assertEqual((line["saving_run"], line["reading_run"], line["reading_job"],
                              line["key"], line["wall_seconds"]), (100, 102, 1020, "K1", 220.0))


class CacheKeysTest(unittest.TestCase):
    def keys(self, log):
        return job_time.cache_keys(log, job_time.windows(make_job(100)))

    def test_only_confirmed_restores_and_saves_count(self):
        keys = self.keys
        self.assertEqual(keys(restored_log("K") + saved_log("S")), ("K", "S"))
        self.assertEqual(keys(miss_log()), (None, None))
        self.assertEqual(keys(logged('Restoring a cache with the key "K".',
                                     "Failed to restore the cache.")), (None, None))
        self.assertEqual(keys(logged('Saving a new cache with the key "S".',
                                     "Could not save the new cache.", at=105)), (None, None))
        self.assertEqual(keys(logged('Restoring a cache with the key "K".',
                                     "Failed to restore the cache.",
                                     "Finished restoring the cache.")), (None, None))
        self.assertEqual(keys(logged('Saving a new cache with the key "S".',
                                     "Could not save the new cache.",
                                     "Saved the new cache.", at=105)), (None, None))
        self.assertEqual(keys(logged('Restoring a cache with the key "K" and scoped to "refs/heads/main".',
                                     "Finished restoring the cache.")), ("K", None))
        self.assertEqual(keys(logged('Cache hit occurred on the "primary-key".')), (None, None))

    def test_a_save_in_a_post_step_without_a_group_header_counts(self):
        # The runner prints no `##[group]` header for a post step: the log goes from the last
        # main step's header straight to the bare `Post job cleanup.` line.
        log = logged("##[group]Run nix build --no-link .#checks", "built", at=95) + logged(
            "Post job cleanup.", 'Saving a new cache with the key "S".', "Saved the new cache.", at=105)
        self.assertEqual(self.keys(log), (None, "S"))

    def test_only_the_cache_steps_time_windows_count(self):
        keys = self.keys
        self.assertEqual(keys(other_step_log("K")), (None, None))
        self.assertEqual(keys(miss_log() + other_step_log("K")), (None, None))
        self.assertEqual(keys(other_step_log("X") + restored_log("K") + other_step_log("Y")
                              + saved_log("S") + logged("##[group]Complete job", "Saved the new cache.",
                                                        at=120)),
                         ("K", "S"))
        self.assertEqual(keys(logged("##[group]Run some/other-action@v1", 'Saving a new cache with the key "S".',
                                     "Saved the new cache.", at=60)), (None, None))
        with self.subTest("the end second of a step is inside, the next second is not"):
            self.assertEqual(keys(logged('Saving a new cache with the key "S".', "Saved the new cache.",
                                         at=110)), (None, "S"))
            self.assertEqual(keys(logged('Saving a new cache with the key "S".', "Saved the new cache.",
                                         at=111)), (None, None))
        with self.subTest("a line without a stamp takes the one before it"):
            self.assertEqual(keys(logged('Saving a new cache with the key "S".', at=105)
                                  + "Saved the new cache.\n"), (None, "S"))

    def test_a_job_without_cache_steps_has_no_evidence_and_one_without_steps_is_a_payload_error(self):
        job = dict(make_job(100), steps=[make_step("Checkout", 0, 5)])
        self.assertEqual(job_time.cache_keys(restored_log("K") + saved_log("S"), job_time.windows(job)),
                         (None, None))
        bare = {key: value for key, value in make_job(100).items() if key != "steps"}
        with self.assertRaises(job_time.forge_api.ForgeError):
            job_time.windows(bare)
        reversed_step = dict(make_job(100), steps=[make_step(CACHE_STEP_NAME, 20, 10)])
        with self.assertRaises(job_time.forge_api.ForgeError):
            job_time.windows(reversed_step)

    def test_the_cache_step_is_the_one_ci_names_and_runs_the_cache_action(self):
        steps = step_blocks("dotnet-solution")
        self.assertIn(job_time.CACHE_STEP, steps)
        self.assertTrue(any("uses: nix-community/cache-nix-action@" in line
                            for line in steps[job_time.CACHE_STEP]))


class UnreadableInputTest(unittest.TestCase):
    """A payload the reader cannot trust is exit 2, never a dropped run or a KeyError."""

    def bad_jobs(self, run_id=101):
        late = make_job(200, run_id=run_id)
        yield "unreadable completed_at", dict(late, completed_at="not a time")
        yield "missing started_at", {k: v for k, v in late.items() if k != "started_at"}
        yield "reversed timestamps", dict(late, started_at=late["completed_at"],
                                          completed_at=late["started_at"])

    def test_a_green_job_with_unreadable_times_is_exit_2_not_a_dropped_run(self):
        for label, job in self.bad_jobs():
            with self.subTest(label=label):
                world = World({run_id: 300 if run_id == 101 else 200 for run_id in range(100, 112)},
                              jobs={101: job})
                code, line, err, _ = observed(world)
                self.assertEqual((code, line), (2, None))
                self.assertTrue(err.startswith("job-time: "), err)

    def test_file_reads_a_green_job_with_unreadable_times_as_exit_2(self):
        for label, job in self.bad_jobs(111):
            with self.subTest(label=label):
                runs = [make_run(run_id) for run_id in range(101, 112)]
                gets = {f"{LISTING}&status=completed&per_page=50": {"workflow_runs": runs}}
                for run_id in range(101, 112):
                    gets[JOBS.format(run_id)] = {"jobs": [job if run_id == 111 else
                                                          make_job(200, run_id=run_id)]}
                code, line, err, _ = call(["file", "--repo", "o/r", "--branch", "main"], gets)
                self.assertEqual((code, line), (2, None))
                self.assertTrue(err.startswith("job-time: "), err)

    def test_a_run_without_a_conclusion_key_is_exit_2_but_a_null_conclusion_is_read(self):
        runs = [make_run(run_id) for run_id in range(101, 112)]
        del runs[0]["conclusion"]
        gets = {f"{LISTING}&status=completed&per_page=50": {"workflow_runs": runs}}
        code, line, err, _ = call(["file", "--repo", "o/r", "--branch", "main"], gets)
        self.assertEqual((code, line), (2, None))
        self.assertTrue(err.startswith("job-time: "), err)

        world = World({run_id: 200 for run_id in range(100, 112)})
        world_runs = world.runs()
        del world_runs[5]["conclusion"]
        pages = {f"{LISTING}&created=>={stamp(START)}&per_page=100": [{"workflow_runs": world_runs}]}
        code, line, err, _ = call(
            ["observed", "--repo", "o/r", "--branch", "main", "--merge", MERGE, "--runs", "10"],
            world.gets(), pages)
        self.assertEqual((code, line), (2, None))
        self.assertTrue(err.startswith("job-time: "), err)

        pending = [make_run(run_id, conclusion=None, status="in_progress") for run_id in range(101, 103)]
        gets = {f"{LISTING}&status=completed&per_page=50": {"workflow_runs": pending}}
        code, line, _, _ = call(["file", "--repo", "o/r", "--branch", "main"], gets)
        self.assertEqual((code, line["action"]), (0, "too_few"))


class ArgumentTest(unittest.TestCase):
    def test_bad_arguments_exit_2_with_nothing_on_stdout(self):
        base = ["observed", "--repo", "o/r", "--branch", "main", "--merge", MERGE, "--runs", "10"]
        for flag, value in (("--repo", "bad"), ("--merge", "xyz"), ("--runs", "0")):
            argv = list(base)
            argv[argv.index(flag) + 1] = value
            with self.subTest(flag=flag):
                code, out, err, _ = call(argv)
                self.assertEqual((code, out), (2, None))
                self.assertTrue(err.startswith("job-time: "), err)

        code, out, err, _ = call(["file", "--repo", "bad", "--branch", "main"])
        self.assertEqual((code, out), (2, None))
        self.assertTrue(err.startswith("job-time: "), err)

    def test_reused_refuses_bad_arguments(self):
        base = ["reused", "--repo", "o/r", "--branch", "main", "--merge", MERGE]
        for flag, value in (("--repo", "bad"), ("--merge", "xyz")):
            argv = list(base)
            argv[argv.index(flag) + 1] = value
            with self.subTest(flag=flag):
                code, out, err, _ = call(argv)
                self.assertEqual((code, out), (2, None))
                self.assertTrue(err.startswith("job-time: "), err)


FAKE_GH = """#!{python}
import json, os, sys

answers = json.load(open(os.environ["JOB_TIME_FAKE_GH"]))
path = sys.argv[-1]
if path not in answers:
    sys.exit(1)
answer = answers[path]
if isinstance(answer, str):
    sys.stdout.write(answer)
else:
    print(json.dumps(answer))
"""


class WrapperTest(unittest.TestCase):
    def test_the_check_is_committed_executable_with_no_command_row(self):
        staged = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "ls-files", "-s", WRAPPER],
            capture_output=True, text=True, check=True).stdout
        table = (REPO_ROOT / "lib/agent-tools.nix").read_text()

        self.assertTrue(staged.startswith("100755"), staged)
        self.assertNotIn('"job-time"', table)

    def test_the_check_runs_observed_against_the_forge(self):
        world = World({run_id: 200 for run_id in range(100, 104)})
        answers = {**world.gets(), **{path: pages for path, pages in world.pages().items()}}
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            gh = tmp / "gh"
            gh.write_text(FAKE_GH.format(python=sys.executable))
            gh.chmod(0o755)
            known = tmp / "answers.json"
            known.write_text(json.dumps(answers))

            done = subprocess.run(
                [str(REPO_ROOT / WRAPPER), "--repo", "o/r", "--branch", "main", "--merge", MERGE,
                 "--runs", "10"],
                cwd=REPO_ROOT, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60,
                env={**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}",
                     "JOB_TIME_FAKE_GH": str(known)})

        self.assertEqual(done.returncode, 75, done.stderr)
        line = json.loads(done.stdout)
        self.assertEqual((line["state"], line["job"], line["budget_seconds"]),
                         ("not_yet", NET, 240.0))
        self.assertEqual([row["run"] for row in line["runs"]], [101, 102, 103])


    def test_the_reuse_check_is_committed_executable_and_runs_reused(self):
        staged = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "ls-files", "-s", REUSE_WRAPPER],
            capture_output=True, text=True, check=True).stdout
        self.assertTrue(staged.startswith("100755"), staged)

        world = ReuseWorld({100: green(100, saved_log("K1")), 101: green(200, restored_log("K1"))})
        answers = {**world.gets(), **world.pages(), **world.logs()}
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            gh = tmp / "gh"
            gh.write_text(FAKE_GH.format(python=sys.executable))
            gh.chmod(0o755)
            known = tmp / "answers.json"
            known.write_text(json.dumps(answers))

            done = subprocess.run(
                [str(REPO_ROOT / REUSE_WRAPPER), "--repo", "o/r", "--branch", "main", "--merge", MERGE],
                cwd=REPO_ROOT, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60,
                env={**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}",
                     "JOB_TIME_FAKE_GH": str(known)})

        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["reading_run"], 101)


class JobTimeWorkflowTest(unittest.TestCase):
    """The job that files the job-time issue when a push run of CI on main completes."""

    def test_runs_when_a_push_run_of_ci_on_main_completes_with_issue_write_and_no_other_write(self):
        self.assertEqual(
            ["  workflow_run:", "    workflows:", "      - CI", "    types:", "      - completed",
             "    branches:", "      - main"],
            [line for line in _top_level_block("on", JOB_TIME_WORKFLOW) if line.strip()],
        )
        # `workflows:` names the workflow by its `name:`.
        self.assertIn("name: CI", WORKFLOW.read_text(encoding="utf-8").splitlines())
        self.assertEqual(
            "github.event.workflow_run.event == 'push'",
            job_if_expression("job-time", JOB_TIME_WORKFLOW),
        )
        self.assertEqual(
            {"actions": "read", "contents": "read", "issues": "write"},
            workflow_permissions(JOB_TIME_WORKFLOW),
        )
        overrides = {
            key: job_permission_lines(block)
            for key, block in job_blocks(JOB_TIME_WORKFLOW).items()
            if job_permission_lines(block)
        }
        self.assertEqual({}, overrides)

    def test_readings_run_one_after_another(self):
        self.assertEqual(
            ["  group: job-time", "  cancel-in-progress: false", "  queue: max"],
            [line for line in _top_level_block("concurrency", JOB_TIME_WORKFLOW) if line.strip()],
        )

    def test_the_job_stores_the_token_then_reads_the_job_time_through_the_command(self):
        self.assertEqual({"Job Time": "job-time"}, job_names(JOB_TIME_WORKFLOW))
        steps = step_blocks("job-time", JOB_TIME_WORKFLOW)
        self.assertEqual(
            ["Checkout", "Store the workflow token for gh", "Read the job time"], list(steps)
        )
        cleanup_token = step_blocks("cleanup-issue", CLEANUP_WORKFLOW)[
            "Store the workflow token for gh"
        ]
        self.assertEqual(
            [line for line in cleanup_token if line.strip()],
            [line for line in steps["Store the workflow token for gh"] if line.strip()],
        )
        read_step = steps["Read the job time"]
        self.assertEqual(
            [
                "      - name: Read the job time",
                "        run: PYTHONPATH=python python3 -m agent_tools.delivery.job_time file"
                " --repo \"$GITHUB_REPOSITORY\" --branch \"$GITHUB_REF_NAME\"",
            ],
            [line for line in read_step if line.strip()],
        )
        # No `env:` on the command step: no token reaches the command.
        self.assertIsNone(step_env(read_step))
        text = JOB_TIME_WORKFLOW.read_text(encoding="utf-8")
        for key in ("defaults:", "shell:", "working-directory:", "continue-on-error:"):
            self.assertNotIn(key, text)
        self.assertEqual(
            ["    name: Job Time", "    if: github.event.workflow_run.event == 'push'",
             "    runs-on: ubuntu-24.04", "    timeout-minutes: 10", "    steps:"],
            [line for line in job_blocks(JOB_TIME_WORKFLOW)["job-time"]
             if line.startswith("    ") and not line.startswith("     ")],
        )
        self.assertEqual([], green_without_work(job_blocks(JOB_TIME_WORKFLOW)["job-time"], None))

    def test_the_job_is_not_a_required_context(self):
        self.assertNotIn("Job Time", required_contexts())
        self.assertEqual(JOB_TIME_WORKFLOW, required_jobs()["Job Time"][0])


if __name__ == "__main__":
    unittest.main()
