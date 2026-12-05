"""Tests for `agent_tools.delivery.fail_proof` (issue 2139): the proof that a change's tests fail without it.

The project is a real git repository with a shell adapter that writes the common form. The
resolver is the seam: its snapshot is stood in for, since adopting a whole project proves nothing
about the proof.
"""

import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import fail_proof
from agent_tools.verification import suite_record

TIER = "integration"  # every case builds a git repository and runs a shell adapter as a child

GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
           "GIT_AUTHOR_NAME": "t", "GIT_COMMITTER_NAME": "t",
           "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_EMAIL": "t@example.invalid"}

# One entry per test file it is given: `tests/dep.sh` passes only where `src/feature.txt` exists,
# `tests/indep.sh` always passes, and the seconds are the feature file's text (0.1 without it).
ADAPTER = """#!/bin/sh
printf '%s\\n' "$*" >> "$PROOF_LOG"
base="$1"; shift
mkdir -p out
had=0
[ -f artifact ] && had=1
touch artifact
seconds=0.1
[ -f src/feature.txt ] && seconds=$(cat src/feature.txt)
sep=''
printf '{"tests": [' > out/results.json
for file in "$@"; do
  case "$file" in
    tests/dep.sh) if [ -f src/feature.txt ]; then passed=true; else passed=false; fi ;;
    tests/art.sh) if [ "$had" = 0 ]; then passed=true; else passed=false; fi ;;
    *) passed=true ;;
  esac
  [ "$file" = tests/gone.sh ] && [ ! -f src/feature.txt ] && continue
  extra=''
  if [ -f src/feature.txt ]; then case " $UNTOUCHED " in *" $file "*) extra=', "untouched": true' ;; esac; fi
  printf '%s{"name": "%s", "passed": %s, "seconds": %s%s}' "$sep" "$file" "$passed" "$seconds" "$extra" >> out/results.json
  sep=','
done
printf ']}' >> out/results.json
"""
EMPTY_ADAPTER = "#!/bin/sh\nexit 3\n"


def git(root, *args):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_ENV)
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                          timeout=60, check=True, env=env).stdout.strip()


def snapshot(root, tests, adapter="adapter.sh"):
    commands = {"prove": {"argv": ["sh", adapter], "cwd": str(root), "env": ["PROOF_LOG", "UNTOUCHED"]},
                "form": {"argv": ["sh", "-c", "cat out/results.json"], "cwd": str(root), "env": []}}
    return {"project": {"root": str(root), "id": "example/fixture"},
            "bindings": {"commands": commands, "workflow": {"tests": tests} if tests else {}}}


class ProveTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "project"
        self.root.mkdir()
        self.run_dir = Path(tmp.name).resolve() / "run"
        self.log = Path(tmp.name).resolve() / "calls.log"
        git(self.root, "init", "-q", "-b", "main")
        self.write("adapter.sh", ADAPTER)
        self.write("src/lib.txt", "old\n")
        self.write("tests/old.sh", "old\n")
        git(self.root, "add", ".")
        git(self.root, "commit", "-q", "-m", "tip")
        self.tip = git(self.root, "rev-parse", "HEAD")
        git(self.root, "checkout", "-q", "-b", "issue")
        self.write("src/lib.txt", "new\n")
        self.write("src/feature.txt", "7.5")
        self.write("tests/dep.sh", "dep\n")
        self.write("tests/indep.sh", "indep\n")
        git(self.root, "add", ".")
        git(self.root, "commit", "-q", "-m", "change")
        self.head = git(self.root, "rev-parse", "HEAD")

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def prove(self, tests, expect=0, documents=None, which=None, untouched=""):
        out = io.StringIO()
        with mock.patch.object(fail_proof.resolve_project, "resolve",
                               return_value=snapshot(self.root, tests)), \
                mock.patch.dict(os.environ, {"PROOF_LOG": str(self.log), "UNTOUCHED": untouched}), \
                contextlib.redirect_stdout(out):
            code = fail_proof.main(["prove", "--repo-root", str(self.root),
                                    "--integration-branch", "main",
                                    *(which or ["--head", self.head]),
                                    "--run-dir", str(self.run_dir),
                                    *([] if documents is None else ["--documents", json.dumps(documents)])])
        self.assertEqual(code, expect, out.getvalue())
        return json.loads(out.getvalue())

    def declared(self, **change):
        return {"paths": ["tests/*"], "run": "prove", "results": {"file": "out/results.json"},
                **change}

    def test_each_changed_test_gets_its_outcome_without_the_change_and_its_seconds(self):
        before = (git(self.root, "status", "--porcelain"), git(self.root, "rev-parse", "HEAD"))
        result = self.prove(self.declared())
        by_name = {row["name"]: row for row in result["tests"]}
        self.assertEqual(sorted(by_name), ["tests/dep.sh", "tests/indep.sh"])
        self.assertEqual(by_name["tests/dep.sh"], {
            "name": "tests/dep.sh", "passes_with_change": True,
            "fails_without_change": True, "seconds": 7.5})
        self.assertEqual(by_name["tests/indep.sh"], {
            "name": "tests/indep.sh", "passes_with_change": True,
            "fails_without_change": False, "seconds": 7.5})
        self.assertEqual((result["verdict"], result["measured"], result["passing"]),
                         ("passing", True, ["tests/indep.sh"]))
        # The command ran twice, each with the base sha then the changed test paths only.
        calls = self.log.read_text(encoding="utf-8").splitlines()
        expected = f"{self.tip} tests/dep.sh tests/indep.sh"
        self.assertEqual(calls, [expected, expected])
        # Nothing survives the call: no checkout, no registration, the worktree as it was.
        self.assertEqual(list(self.run_dir.rglob("checkout-*")), [])
        self.assertEqual(git(self.root, "worktree", "list", "--porcelain").count("worktree "), 1)
        self.assertEqual((git(self.root, "status", "--porcelain"),
                          git(self.root, "rev-parse", "HEAD")), before)
        # A project without the member is unmeasured, and says which declaration is missing.
        result = self.prove(None)
        self.assertEqual((result["verdict"], result["measured"], result["reason"], result["tests"]),
                         ("unmeasured", False, "no tests declaration", []))
        self.assertEqual(len(self.log.read_text(encoding="utf-8").splitlines()), 2)

    def test_an_untouched_test_that_passes_without_the_change_is_a_warning_and_never_a_stop(self):
        result = self.prove(self.declared(), untouched="tests/indep.sh")
        self.assertEqual((result["verdict"], result["passing"], result["warnings"]),
                         ("proved", [], ["tests/indep.sh"]))
        self.assertNotIn("named", result)
        by_name = {row["name"]: row for row in result["tests"]}
        self.assertEqual(by_name["tests/indep.sh"], {
            "name": "tests/indep.sh", "passes_with_change": True,
            "fails_without_change": False, "seconds": 7.5, "untouched": True})
        self.assertNotIn("untouched", by_name["tests/dep.sh"])
        result = self.prove(self.declared(), untouched="tests/dep.sh")
        self.assertEqual((result["verdict"], result["passing"], result["warnings"]),
                         ("passing", ["tests/indep.sh"], []))
        by_name = {row["name"]: row for row in result["tests"]}
        self.assertTrue(by_name["tests/dep.sh"]["untouched"])
        self.assertTrue(by_name["tests/dep.sh"]["fails_without_change"])

    def test_a_measured_proof_of_a_branch_is_kept_with_its_head_for_the_checks_run(self):
        kept = Path(git(self.root, "rev-parse", "--path-format=absolute", "--git-common-dir")) \
            / "agent-fail-proof" / "issue.json"
        self.prove(self.declared(), which=["--head", self.head])
        self.assertFalse(kept.exists())
        result = self.prove(self.declared(), which=["--branch", "issue"])
        proof = suite_record.read_proof(kept)
        self.assertEqual((proof["verdict"], proof["head"]), ("passing", self.head))
        self.assertEqual(proof["tests"], result["tests"])
        self.assertEqual({row["name"]: row["fails_without_change"] for row in proof["tests"]},
                         {"tests/dep.sh": True, "tests/indep.sh": False})
        before = kept.read_bytes()
        self.prove(None, which=["--branch", "issue"])
        self.assertEqual(kept.read_bytes(), before)

    def test_a_hand_off_file_that_cannot_be_written_is_an_error_verdict_not_a_traceback(self):
        kept = Path(git(self.root, "rev-parse", "--path-format=absolute", "--git-common-dir")) \
            / "agent-fail-proof" / "issue.json"
        kept.mkdir(parents=True)
        result = self.prove(self.declared(), which=["--branch", "issue"], expect=1)
        self.assertEqual((result["verdict"], result["measured"]), ("error", False))
        self.assertIn("could not be kept", result["reason"])

    def test_a_document_with_a_blank_behaviour_documents_nothing(self):
        for behaviour in ("", "  \n"):
            result = self.prove(self.declared(), documents=[{"test": "tests/indep.sh", "behaviour": behaviour}])
            self.assertEqual((result["verdict"], result["passing"]), ("passing", ["tests/indep.sh"]))
        result = self.prove(self.declared(), documents=[{"test": "tests/indep.sh", "behaviour": "it already held"}])
        self.assertEqual((result["verdict"], result["passing"]), ("proved", []))

    def test_every_test_failing_without_the_change_is_proved(self):
        git(self.root, "rm", "-q", "-f", "tests/indep.sh")
        git(self.root, "commit", "-q", "-m", "drop")
        self.head = git(self.root, "rev-parse", "HEAD")
        result = self.prove(self.declared())
        self.assertEqual((result["verdict"], result["passing"]), ("proved", []))
        self.assertEqual([row["name"] for row in result["tests"]], ["tests/dep.sh"])

    def test_a_test_the_removed_run_does_not_report_is_an_error_not_a_proof(self):
        self.write("tests/gone.sh", "gone\n")
        git(self.root, "rm", "-q", "-f", "tests/indep.sh")
        git(self.root, "add", ".")
        git(self.root, "commit", "-q", "-m", "gone")
        self.head = git(self.root, "rev-parse", "HEAD")
        result = self.prove(self.declared(), expect=1)
        self.assertEqual((result["verdict"], result["measured"]), ("error", False))
        self.assertIn("tests/gone.sh", result["reason"])
        self.assertEqual(list(self.run_dir.rglob("checkout-*")), [])

    def test_the_run_without_the_change_starts_from_a_clean_checkout(self):
        # Run one leaves `artifact` untracked in its checkout; tests/art.sh passes only where none was there at the start.
        self.write("tests/art.sh", "art\n")
        git(self.root, "add", ".")
        git(self.root, "commit", "-q", "-m", "art")
        self.head = git(self.root, "rev-parse", "HEAD")
        result = self.prove(self.declared())
        art = next(row for row in result["tests"] if row["name"] == "tests/art.sh")
        self.assertFalse(art["fails_without_change"], result)

    def test_a_results_file_through_a_linked_parent_is_an_error_and_deletes_nothing_outside(self):
        victim = self.root.parent / "victim"
        victim.mkdir()
        (victim / "results.json").write_text("keep", encoding="utf-8")
        (self.root / "out").symlink_to(victim)
        git(self.root, "add", ".")
        git(self.root, "commit", "-q", "-m", "linked parent")
        self.head = git(self.root, "rev-parse", "HEAD")
        result = self.prove(self.declared(), expect=1)
        self.assertEqual(result["verdict"], "error")
        self.assertIn("symbolic link", result["reason"])
        self.assertEqual((victim / "results.json").read_text(encoding="utf-8"), "keep")
        self.assertEqual(list(self.run_dir.rglob("checkout-*")), [])

    def test_a_run_that_writes_no_form_is_an_error_and_nothing_survives(self):
        self.write("adapter.sh", EMPTY_ADAPTER)
        git(self.root, "commit", "-q", "-am", "broken adapter")
        self.head = git(self.root, "rev-parse", "HEAD")
        result = self.prove(self.declared(), expect=1)
        self.assertEqual(result["verdict"], "error")
        self.assertFalse(result["measured"])
        self.assertEqual(list(self.run_dir.rglob("checkout-*")), [])
        self.assertEqual(git(self.root, "worktree", "list", "--porcelain").count("worktree "), 1)

    def test_a_results_command_is_read_in_the_checkout(self):
        result = self.prove(self.declared(results={"command": "form"}))
        self.assertEqual((result["verdict"], result["passing"]), ("passing", ["tests/indep.sh"]))


if __name__ == "__main__":
    unittest.main()
