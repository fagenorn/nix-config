"""The instruction-size report measures the implementer, reviewer and manager texts (#2482).

Over the shipped tree, each engine profile names its files and is non-zero; over two throwaway git
revisions, a grown step prompt shows in the matching profile's size at both and its growth.
Run: just agent-workflow-tests
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from agent_tools import instruction_load
from agent_tools.skill_lint import Snapshot

TIER = "fast"

REPO_ROOT = Path(__file__).resolve().parents[1]
PROCEDURES = "python/agent_tools/delivery/procedures"
MANAGER_CONTRACT = "python/agent_tools/console/manager-contract.md"
HERMETIC_GIT = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
                "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}

# A model whose profiles are empty, so the report needs no skill tree; the matrix has no sites.
MODEL = {"frame": "agent-guidance/AGENTS.md", "profiles": [], "excluded_sites": {}}
MATRIX = {"roles": {}, "dispatch_sites": [], "scenarios": {}}


def step(step_id, role, prompt):
    return {"id": step_id, "kind": "agent", "role": role, "prompt": prompt}


PROCEDURE = {"steps": [
    step("build", "implementer", "build.md"),
    step("fix", "implementer", "fix.md"),
    step("review", "reviewer", "review.md"),
    step("quick", "reviewer-lite", "quick.md"),
    step("plan", "planner", "plan.md"),
    {"id": "shell", "kind": "command"},
]}
BASE = {
    instruction_load.MODEL_PATH: json.dumps(MODEL).encode(),
    "home/common/agent-skills/model-matrix.json": json.dumps(MATRIX).encode(),
    "home/common/agent-guidance/AGENTS.md": b"frame\n",
    f"{PROCEDURES}/one.json": json.dumps(PROCEDURE).encode(),
    f"{PROCEDURES}/build.md": b"build one two\n",
    f"{PROCEDURES}/fix.md": b"fix\n",
    f"{PROCEDURES}/review.md": b"review text\n",
    f"{PROCEDURES}/quick.md": b"quick\n",
    f"{PROCEDURES}/plan.md": b"a planner prompt no profile counts\n",
    # A reply schema is no procedure: its step-shaped content must not list a prompt.
    f"{PROCEDURES}/build.reply.json": json.dumps({"steps": [step("r", "implementer", "reply-only.md")]}).encode(),
    f"{PROCEDURES}/reply-only.md": b"never counted\n",
    "home/common/claude-code/agents/implementer.md": b"implementer role\n",
    "home/common/claude-code/agents/reviewer.md": b"reviewer role\n",
    "home/common/claude-code/agents/reviewer-lite.md": b"lite role\n",
    MANAGER_CONTRACT: b"manager rules here\n",
}


def disk_snapshot(root):
    def read(path):
        target = root / path
        return target.read_bytes() if target.is_file() else None

    def list_files(prefix):
        return sorted(p.relative_to(root).as_posix() for p in (root / prefix).rglob("*")
                      if p.is_file())

    return Snapshot(read=read, list_files=list_files)


class ShippedTreeTest(unittest.TestCase):
    def test_each_engine_profile_counts_its_files_and_is_non_zero(self):
        snapshot = disk_snapshot(REPO_ROOT)
        profiles = instruction_load.engine_profiles(snapshot)
        self.assertEqual([p["id"] for p in profiles], ["implementer", "reviewer", "manager"])
        by_id = {p["id"]: p["files"] for p in profiles}
        agents = "home/common/claude-code/agents"
        self.assertIn(f"{agents}/implementer.md", by_id["implementer"])
        self.assertIn(f"{PROCEDURES}/direct-implement.md", by_id["implementer"])
        self.assertNotIn(f"{PROCEDURES}/direct-review.md", by_id["implementer"])
        self.assertLessEqual({f"{agents}/reviewer.md", f"{agents}/reviewer-lite.md",
                              f"{PROCEDURES}/direct-review.md",
                              f"{PROCEDURES}/direct-review-lite.md"}, set(by_id["reviewer"]))
        self.assertEqual(by_id["manager"], [MANAGER_CONTRACT])
        for profile in profiles:
            sized = instruction_load.measure_engine_profile(profile, snapshot.read)
            self.assertGreater(sized["bytes"], 0, profile["id"])
            self.assertTrue(all(not f["absent"] and f["bytes"] > 0 for f in sized["files"]),
                            profile["id"])


class TwoRevisionsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name)
        self.git("init", "-q", "-b", "main")
        self.base = self.commit(BASE, "base")
        self.head = self.commit({f"{PROCEDURES}/fix.md": b"fix grew by a few words\n"}, "head")

    def git(self, *args):
        env = {**os.environ, **HERMETIC_GIT}
        return subprocess.run(["git", "-C", str(self.repo), "-c", "commit.gpgsign=false", *args],
                              env=env, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, files, message, remove=()):
        for relative in remove:
            (self.repo / relative).unlink()
        for relative, data in files.items():
            path = self.repo / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def report(self, head=None):
        env = {**os.environ, **HERMETIC_GIT}
        completed = subprocess.run(
            [sys.executable, "-m", "agent_tools.instruction_load", "report", "--root",
             str(self.repo), "--base", self.base, "--head", head or self.head, "--format", "json"],
            env=env, capture_output=True, text=True, check=False)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return json.loads(completed.stdout), completed

    def test_a_grown_step_prompt_shows_in_its_profile_at_both_revisions(self):
        data, _ = self.report()
        by_id = {p["id"]: p for p in data["engine_profiles"]}
        # Hand-computed: implementer role 17 + build.md 14 + fix.md 4 (head: 24) bytes.
        self.assertEqual(by_id["implementer"]["base"], {"bytes": 35, "words": 6})
        self.assertEqual(by_id["implementer"]["head"], {"bytes": 55, "words": 11})
        self.assertEqual(by_id["implementer"]["delta"], {"bytes": 20, "words": 5})
        # reviewer role 14 + lite role 10 + review.md 12 + quick.md 6.
        self.assertEqual(by_id["reviewer"]["base"], {"bytes": 42, "words": 7})
        self.assertEqual(by_id["reviewer"]["delta"], {"bytes": 0, "words": 0})
        self.assertEqual(by_id["manager"]["head"], {"bytes": 19, "words": 3})
        self.assertNotIn(f"{PROCEDURES}/reply-only.md", [f["path"] for f in by_id["implementer"]["files"]])

    def test_a_prompt_dropped_or_renamed_at_head_is_measured_at_base(self):
        procedure = {"steps": [step("build", "implementer", "build.md"),
                               step("review", "reviewer", "look.md"),
                               step("quick", "reviewer-lite", "quick.md")]}
        dropped = self.commit({f"{PROCEDURES}/one.json": json.dumps(procedure).encode(),
                               f"{PROCEDURES}/look.md": b"review text\n"},
                              "drop fix, rename review", remove=[f"{PROCEDURES}/fix.md",
                                                                 f"{PROCEDURES}/review.md"])
        data, _ = self.report(dropped)
        by_id = {p["id"]: p for p in data["engine_profiles"]}
        # implementer: role 17 + build 14 + fix 4 at base; fix is gone at head (a 4 B, 1 word shrink).
        self.assertEqual(by_id["implementer"]["base"], {"bytes": 35, "words": 6})
        self.assertEqual(by_id["implementer"]["delta"], {"bytes": -4, "words": -1})
        # reviewer: the renamed review.md / look.md (12 B each) is no growth.
        self.assertEqual(by_id["reviewer"]["base"], {"bytes": 42, "words": 7})
        self.assertEqual(by_id["reviewer"]["delta"], {"bytes": 0, "words": 0})
        files = {f["path"]: f for f in by_id["reviewer"]["files"]}
        self.assertTrue(files[f"{PROCEDURES}/look.md"]["base"]["absent"])
        self.assertTrue(files[f"{PROCEDURES}/review.md"]["head"]["absent"])

    def test_the_markdown_report_lists_the_three_profiles_with_both_sizes(self):
        env = {**os.environ, **HERMETIC_GIT}
        completed = subprocess.run(
            [sys.executable, "-m", "agent_tools.instruction_load", "report", "--root",
             str(self.repo), "--base", self.base, "--head", self.head],
            env=env, capture_output=True, text=True, check=False)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("## Engine profiles", completed.stdout)
        row = next(line for line in completed.stdout.splitlines()
                   if line.startswith("| implementer | 35 | 55 | +20 |"))
        self.assertIn("| 6 | 11 | +5 |", row)
        for profile in ("reviewer", "manager"):
            self.assertIn(f"| {profile} |", completed.stdout)


if __name__ == "__main__":
    unittest.main()
