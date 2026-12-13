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
import sys
import tempfile
import threading
import time
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import fail_proof
from agent_tools.hosts import build_slot
from agent_tools.delivery import stacked_branch
from agent_tools.verification import suite_record

TIER = "integration"  # every case builds a git repository and runs a shell adapter as a child

REPO_ROOT = Path(__file__).resolve().parents[1]
BUILD_HOLDER = REPO_ROOT / "tests/fixtures/build-slot/holder.py"
COMMITTED_DECLARATION = REPO_ROOT / "home/common/agent-skills/host-declaration.json"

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
  case " $FAIL " in *" $file "*) passed=false ;; esac
  suffix=''
  case " $NO_RUN " in
    *" $file "*) if [ -f src/feature.txt ]; then passed=false; else passed=true; fi; suffix=', "ran": false' ;;
  esac
  [ "$file" = tests/gone.sh ] && [ ! -f src/feature.txt ] && continue
  extra=''
  if [ -f src/feature.txt ]; then case " $UNTOUCHED " in *" $file "*) extra=', "untouched": true' ;; esac; fi
  text=''
  for pair in $TEXTS; do
    case "$pair" in "$file="*) text=", \\"text\\": \\"${pair#*=}\\"" ;; esac
  done
  printf '%s{"name": "%s", "passed": %s, "seconds": %s%s%s%s}' "$sep" "$file" "$passed" "$seconds" "$suffix" "$extra" "$text" >> out/results.json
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
    commands = {"prove": {"argv": ["sh", adapter], "cwd": str(root),
                          "env": ["PROOF_LOG", "NO_RUN", "FAIL", "UNTOUCHED", "TEXTS"]},
                "form": {"argv": ["sh", "-c", "cat out/results.json"], "cwd": str(root), "env": []}}
    return {"project": {"root": str(root), "id": "example/fixture"},
            "bindings": {"commands": commands, "workflow": {"tests": tests} if tests else {}}}


class ProveFixture:
    """The git repository, the shell adapter and the helpers every proof case builds on."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "project"
        self.root.mkdir()
        self.run_dir = Path(tmp.name).resolve() / "run"
        self.log = Path(tmp.name).resolve() / "calls.log"
        self.home = Path(tmp.name).resolve() / "home"  # no host declaration, so no build bound, unless a case writes one
        self.home.mkdir()
        scoped = mock.patch.dict(os.environ, {"HOME": str(self.home),
                                              build_slot.DIR_ENV: str(Path(tmp.name).resolve() / "build-slots")})
        scoped.start()
        self.addCleanup(scoped.stop)
        os.environ.pop(build_slot.ENV, None)
        git(self.root, "init", "-q", "-b", "main")
        self.write("adapter.sh", ADAPTER)
        self.write("src/lib.txt", "old\n")
        self.write("tests/old.sh", "one\ntwo\nthree\nfour\n")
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

    def move_main(self, name, text):
        """Commit `name` on `main` alone, leaving `issue` behind it; the new tip of `main`."""
        git(self.root, "checkout", "-q", "main")
        self.write(name, text)
        git(self.root, "add", ".")
        git(self.root, "commit", "-q", "-m", "main")
        tip = git(self.root, "rev-parse", "HEAD")
        git(self.root, "checkout", "-q", "issue")
        return tip

    def prove(self, tests, expect=0, documents=None, which=None, no_run="", fail="", untouched="", texts="",
              accepted=None):
        out = io.StringIO()
        with mock.patch.object(fail_proof.resolve_project, "resolve",
                               return_value=snapshot(self.root, tests)), \
                mock.patch.dict(os.environ, {"PROOF_LOG": str(self.log), "NO_RUN": no_run, "FAIL": fail,
                                             "UNTOUCHED": untouched, "TEXTS": texts, **GIT_ENV}), \
                contextlib.redirect_stdout(out):
            code = fail_proof.main(["prove", "--repo-root", str(self.root),
                                    "--integration-branch", "main",
                                    *(which or ["--head", self.head]),
                                    "--run-dir", str(self.run_dir),
                                    *([] if documents is None else ["--documents", json.dumps(documents)]),
                                    *([] if accepted is None else ["--accepted", json.dumps(accepted)])])
        self.assertEqual(code, expect, out.getvalue())
        return json.loads(out.getvalue())

    def declared(self, **change):
        return {"paths": ["tests/*"], "run": "prove", "results": {"file": "out/results.json"},
                **change}

    def branch_from_main(self, name, *moves):
        """Commit on a new branch off `main` what `moves` does at the root; the new head."""
        git(self.root, "checkout", "-q", "-b", name, "main")
        for move in moves:
            move()
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "x")
        return git(self.root, "rev-parse", "HEAD")

    def hold_the_only_host_slot(self):
        """Declare one host build slot and start a holder of it; the holder's `AGENT_BUILD_SLOT` value."""
        target = self.home / ".agents/share/host-declaration.json"
        target.parent.mkdir(parents=True)
        target.write_text(json.dumps({**json.loads(COMMITTED_DECLARATION.read_text()), "build_slots": 1}),
                          encoding="utf-8")
        ready = self.home / "holder-ready"
        holder = subprocess.Popen([sys.executable, str(BUILD_HOLDER), "1", str(ready)],
                                  env={**os.environ, "PYTHONPATH": str(REPO_ROOT / "python")})
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        deadline = time.monotonic() + 30
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        return holder, ready.read_text(encoding="utf-8")


class ProveTest(ProveFixture, unittest.TestCase):
    def test_a_fail_proof_that_carries_a_holders_value_is_refused_while_the_slot_is_full_where_the_process_tables_answer(self):
        _, token = self.hold_the_only_host_slot()
        with mock.patch.dict(os.environ, {build_slot.ENV: token}), contextlib.redirect_stderr(io.StringIO()):
            self.prove(self.declared(), expect=75)
        self.assertFalse(self.log.exists())

    def test_a_fail_proof_outside_an_engine_run_is_refused_while_the_host_build_slots_are_full(self):
        holder, _ = self.hold_the_only_host_slot()
        self.move_main("src/other.txt", "other\n")  # the integration branch is ahead, so a call for the branch would merge it
        leftover = self.run_dir / "fail-proof" / "checkout-leftover"  # what a killed call left, or another call's checkout
        leftover.mkdir(parents=True)

        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            refused = self.prove(self.declared(), which=["--branch", "issue"], expect=75)
        self.assertEqual((refused["verdict"], refused["measured"]), ("error", False))
        self.assertIn("no build slot", refused["reason"])
        self.assertIn(refused["reason"], errors.getvalue())
        self.assertFalse(self.log.exists())  # the adapter never ran
        self.assertEqual(list(self.run_dir.rglob("checkout-*")), [leftover])  # nothing was cleared
        self.assertEqual(git(self.root, "rev-parse", "issue"), self.head)  # nothing was merged
        self.assertEqual(git(self.root, "worktree", "list", "--porcelain").count("worktree "), 1)

        # A process that holds the slot itself, as a descendant of the holder does, is admitted.
        holder.kill()
        holder.wait()
        with build_slot.hold(1, on_wait=lambda: None, on_waited=lambda: None, wait_limit=30):
            measured = self.prove(self.declared())
        self.assertEqual((measured["verdict"], measured["measured"], measured["passing"]),
                         ("passing", True, ["tests/indep.sh"]))
        self.assertEqual(len(self.log.read_text(encoding="utf-8").splitlines()), 2)

    def test_the_adapter_inherits_the_build_slot_and_an_unusable_host_declaration_or_slot_directory_is_an_error_verdict(self):
        with mock.patch.dict(os.environ, {build_slot.ENV: "file:token"}):
            kept = fail_proof.command_env({})
        self.assertEqual((kept[build_slot.ENV], kept[build_slot.DIR_ENV]),
                         ("file:token", os.environ[build_slot.DIR_ENV]))

        target = self.home / ".agents/share/host-declaration.json"
        target.parent.mkdir(parents=True)
        target.write_text("{", encoding="utf-8")
        invalid = self.prove(self.declared(), expect=1)
        self.assertEqual((invalid["verdict"], invalid["measured"]), ("error", False))
        self.assertIn("build slots cannot be used", invalid["reason"])

        target.write_text(json.dumps({**json.loads(COMMITTED_DECLARATION.read_text()), "build_slots": 1}),
                          encoding="utf-8")
        plain = self.home / "not-a-directory"
        plain.write_text("x", encoding="utf-8")
        with mock.patch.dict(os.environ, {build_slot.DIR_ENV: str(plain)}):
            unusable = self.prove(self.declared(), expect=1)
        self.assertIn("build slots cannot be used", unusable["reason"])
        self.assertFalse(self.log.exists())

    def test_a_test_file_only_renamed_is_not_proved_and_one_renamed_with_edits_is(self):
        self.move_main("tests/same.sh", "same\n")
        tip = self.move_main("tests/edit.sh", "edit\n")

        def move():
            git(self.root, "mv", "tests/same.sh", "tests/same_moved.sh")
            git(self.root, "mv", "tests/edit.sh", "tests/edit_moved.sh")
            with (self.root / "tests/edit_moved.sh").open("a", encoding="utf-8") as handle:
                handle.write("more\n")

        moves_head = self.branch_from_main("moves", move)
        result = self.prove(self.declared(), which=["--head", moves_head])
        self.assertEqual([row["name"] for row in result["tests"]], ["tests/edit_moved.sh"])
        self.assertEqual(self.log.read_text(encoding="utf-8").splitlines(), [f"{tip} tests/edit_moved.sh"] * 2)

    def test_a_change_whose_only_test_change_is_a_pure_rename_is_unmeasured(self):
        onlymove_head = self.branch_from_main(
            "onlymove", lambda: git(self.root, "mv", "tests/old.sh", "tests/old_moved.sh"),
            lambda: self.write("src/lib.txt", "newer\n"))
        result = self.prove(self.declared(), which=["--head", onlymove_head])
        self.assertEqual((result["verdict"], result["measured"], result["reason"], result["tests"]),
                         ("unmeasured", False, "no changed test", []))
        self.assertFalse(self.log.exists())

    def test_a_pure_rename_of_a_non_test_file_is_still_removed_for_the_run_without_the_change(self):
        self.move_main("src/pre.txt", "2.5")
        srcmove_head = self.branch_from_main(
            "srcmove", lambda: git(self.root, "mv", "src/pre.txt", "src/feature.txt"),
            lambda: self.write("tests/dep.sh", "dep\n"))
        result = self.prove(self.declared(), which=["--head", srcmove_head])
        self.assertEqual(result["verdict"], "proved")
        self.assertEqual(result["tests"], [{"name": "tests/dep.sh", "passes_with_change": True,
                                            "fails_without_change": True, "seconds": 2.5}])

    def test_a_pure_rename_does_not_hide_a_rename_with_edits_whose_path_differs_only_by_a_carriage_return(self):
        self.move_main("tests/s1.sh", "a\nb\nc\nd\n")
        tip = self.move_main("tests/s2.sh", "e\nf\ng\nh\n")
        pure, edited = "tests/x\ry.sh", "tests/x\ny.sh"

        def move():
            git(self.root, "mv", "tests/s1.sh", pure)
            git(self.root, "mv", "tests/s2.sh", edited)
            with (self.root / edited).open("a", encoding="utf-8") as handle:
                handle.write("i\n")

        head = self.branch_from_main("crlf", move)
        _changed, _is_test, selected = fail_proof.select_tests(self.root, tip, head, ["tests/*"])
        self.assertEqual(selected, [edited])

    def test_a_synced_branch_reselects_without_the_renames_the_new_base_makes_pure(self):
        git(self.root, "mv", "tests/old.sh", "tests/old_moved.sh")
        self.write("tests/old_moved.sh", "one\ntwo\nthree\nfour\nfive\n")
        git(self.root, "add", ".")
        git(self.root, "commit", "-q", "-m", "move with an edit")
        before = fail_proof.select_tests(self.root, self.tip, git(self.root, "rev-parse", "HEAD"), ["tests/*"])[2]
        self.assertEqual(before, ["tests/dep.sh", "tests/indep.sh", "tests/old_moved.sh"])
        main_tip = self.move_main("tests/old.sh", "one\ntwo\nthree\nfour\nfive\n")
        result = self.prove(self.declared(), which=["--branch", "issue"])
        self.assertEqual(sorted(row["name"] for row in result["tests"]), ["tests/dep.sh", "tests/indep.sh"])
        self.assertEqual(self.log.read_text(encoding="utf-8").splitlines(),
                         [f"{main_tip} tests/dep.sh tests/indep.sh"] * 2)
        self.assertTrue(git(self.root, "log", "-1", "--format=%s", "issue").startswith("Merge "))

    def test_a_synced_branch_whose_record_main_also_numbers_is_renumbered_before_the_proof_runs(self):
        record = "docs/areas/console/adr/134-{}.md"
        self.move_main(record.format("a"), "# ADR-console-134 \u2014 a\n")
        self.write(record.format("b"), "# ADR-console-134 \u2014 b\n")
        self.write("docs/cite.md", "See ADR-console-134.\n")
        git(self.root, "add", ".")
        git(self.root, "commit", "-q", "-m", "add b")

        result = self.prove(self.declared(), which=["--branch", "issue"])

        self.assertEqual(result["verdict"], "passing")
        self.assertEqual(git(self.root, "log", "-1", "--format=%s", "issue"),
                         "Renumber ADR-console-134 to ADR-console-135 after taking in main")
        self.assertEqual((self.root / "docs/cite.md").read_text(encoding="utf-8"), "See ADR-console-135.\n")
        self.assertEqual(git(self.root, "status", "--porcelain"), "")

    def test_a_synced_branch_whose_renumber_is_refused_is_an_error_naming_the_reason_and_runs_nothing(self):
        record = "docs/areas/console/adr/134-{}.md"
        self.move_main(record.format("a"), "# ADR-console-134 \u2014 a\n")
        self.write(record.format("b"), "# ADR-console-999 \u2014 b\n")
        git(self.root, "add", ".")
        git(self.root, "commit", "-q", "-m", "add b")

        result = self.prove(self.declared(), which=["--branch", "issue"], expect=1)

        self.assertEqual(result["verdict"], "error")
        self.assertIn("adr-number refused: header_mismatch", result["reason"])
        self.assertFalse(self.log.exists())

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
        self.assertEqual(result["named"], [])  # the gate of `prove` reads it after any proof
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
        result = self.prove(self.declared(), which=["--branch", "issue"],
                            texts="tests/dep.sh=d tests/indep.sh=i")
        proof = suite_record.read_proof(kept)
        self.assertEqual((proof["verdict"], proof["head"]), ("passing", self.head))
        self.assertEqual(proof["tests"], result["tests"])
        self.assertEqual({row["name"]: row["text"] for row in proof["tests"]},
                         {"tests/dep.sh": "d", "tests/indep.sh": "i"})
        self.assertEqual({row["name"]: row["fails_without_change"] for row in proof["tests"]},
                         {"tests/dep.sh": True, "tests/indep.sh": False})
        before = kept.read_bytes()
        self.prove(None, which=["--branch", "issue"])
        self.assertEqual(kept.read_bytes(), before)

    def test_a_row_that_ran_no_test_is_unmeasured_and_neither_passes_nor_fails(self):
        result = self.prove(self.declared(), no_run="tests/indep.sh")
        self.assertEqual((result["verdict"], result["measured"], result["passing"]), ("proved", True, []))
        self.assertEqual([row["name"] for row in result["tests"]], ["tests/dep.sh"])
        self.assertEqual(result["unmeasured"], ["tests/indep.sh"])
        self.assertEqual(result["reason"], "no test ran in tests/indep.sh")

    def test_a_proof_whose_every_row_ran_no_test_is_unmeasured(self):
        kept = Path(git(self.root, "rev-parse", "--path-format=absolute", "--git-common-dir")) \
            / "agent-fail-proof" / "issue.json"
        result = self.prove(self.declared(), which=["--branch", "issue"], no_run="tests/dep.sh tests/indep.sh")
        self.assertEqual((result["verdict"], result["measured"], result["tests"], result["passing"]),
                         ("unmeasured", False, [], []))
        self.assertEqual(result["unmeasured"], ["tests/dep.sh", "tests/indep.sh"])
        self.assertEqual(result["reason"], "no test ran in tests/dep.sh, tests/indep.sh")
        self.assertFalse(kept.exists())

    def test_a_first_run_that_fails_a_test_and_has_a_row_that_ran_no_test_names_both_in_the_error(self):
        result = self.prove(self.declared(), expect=1, no_run="tests/indep.sh", fail="tests/dep.sh")
        self.assertEqual((result["verdict"], result["measured"], result["tests"]), ("error", False, []))
        self.assertIn("tests/dep.sh does not pass with the change", result["reason"])
        self.assertIn("no test ran in tests/indep.sh", result["reason"])
        self.assertEqual(result["unmeasured"], ["tests/indep.sh"])

    def test_every_error_result_carries_a_reason_and_named(self):
        result = self.prove(self.declared(), expect=1, fail="tests/dep.sh")
        self.assertEqual(result["verdict"], "error")
        self.assertTrue(isinstance(result["reason"], str) and result["reason"])
        self.assertEqual(result["named"], [])
        out = io.StringIO()
        refusal = fail_proof.resolve_project.ContractError("unsupported_schema", "fix-contract", [])
        with mock.patch.object(fail_proof.resolve_project, "resolve", side_effect=refusal), \
                contextlib.redirect_stdout(out):
            code = fail_proof.main(["prove", "--repo-root", str(self.root), "--integration-branch", "main",
                                    "--head", self.head, "--run-dir", str(self.run_dir)])
        self.assertEqual(code, 1)
        result = json.loads(out.getvalue())
        self.assertEqual((result["verdict"], result["reason"], result["named"], result["tests"], result["passing"]),
                         ("error", "unsupported_schema: fix-contract", [], [], []))
        self.assertEqual(result["error"], {"code": "unsupported_schema", "repair_id": "fix-contract",
                                           "violations": []})

    def test_a_proof_whose_rows_all_ran_carries_no_unmeasured_member(self):
        result = self.prove(self.declared())
        self.assertNotIn("unmeasured", result)
        self.assertEqual(result["reason"], "")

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

    def test_a_document_applies_only_to_the_text_it_names(self):
        result = self.prove(self.declared(), texts="tests/indep.sh=b",
                            documents=[{"test": "tests/indep.sh", "behaviour": "it already held", "text": "a"}])
        self.assertEqual((result["verdict"], result["passing"]), ("passing", ["tests/indep.sh"]))
        result = self.prove(self.declared(), texts="tests/indep.sh=b",
                            documents=[{"test": "tests/indep.sh", "behaviour": "it already held", "text": "b"}])
        self.assertEqual(result["verdict"], "proved")
        by_name = {row["name"]: row for row in result["tests"]}
        self.assertEqual(by_name["tests/indep.sh"], {
            "name": "tests/indep.sh", "passes_with_change": True, "fails_without_change": False,
            "seconds": 7.5, "text": "b", "documents": "it already held"})

    def test_a_document_and_a_row_of_which_only_one_carries_text_do_not_match(self):
        result = self.prove(self.declared(), texts="tests/indep.sh=b",
                            documents=[{"test": "tests/indep.sh", "behaviour": "it already held"}])
        self.assertEqual((result["verdict"], result["passing"]), ("passing", ["tests/indep.sh"]))
        result = self.prove(self.declared(),
                            documents=[{"test": "tests/indep.sh", "behaviour": "it already held", "text": "b"}])
        self.assertEqual((result["verdict"], result["passing"]), ("passing", ["tests/indep.sh"]))

    def test_a_row_text_that_is_not_a_non_empty_string_is_an_error(self):
        result = self.prove(self.declared(), texts="tests/indep.sh=", expect=1)
        self.assertEqual(result["verdict"], "error")
        self.assertIn("not name, passed and seconds", result["reason"])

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

    def test_a_branch_behind_its_integration_branch_is_merged_with_it_and_proved_at_the_merge(self):
        main_tip = self.move_main("tests/main.sh", "main\n")
        result = self.prove(self.declared(), which=["--branch", "issue"])
        new_head = git(self.root, "rev-parse", "HEAD")
        self.assertEqual(git(self.root, "rev-list", "--parents", "-n", "1", "HEAD"),
                         f"{new_head} {self.head} {main_tip}")
        self.assertEqual(git(self.root, "log", "-1", "--format=%s"), "Merge main into issue")
        self.assertEqual(git(self.root, "status", "--porcelain"), "")
        self.assertEqual(sorted(row["name"] for row in result["tests"]), ["tests/dep.sh", "tests/indep.sh"])
        calls = self.log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(calls, [f"{main_tip} tests/dep.sh tests/indep.sh"] * 2)
        kept = Path(git(self.root, "rev-parse", "--path-format=absolute", "--git-common-dir")) \
            / "agent-fail-proof" / "issue.json"
        self.assertEqual(suite_record.read_proof(kept)["head"], new_head)

    def test_a_merge_with_the_integration_branch_that_conflicts_is_an_error_naming_the_files_before_any_proof(self):
        main_tip = self.move_main("src/lib.txt", "main\n")
        result = self.prove(self.declared(), which=["--branch", "issue"], expect=1)
        self.assertEqual((result["verdict"], result["measured"], result["tests"], result["files"]),
                         ("error", False, [], ["src/lib.txt"]))
        self.assertEqual(result["tip"], main_tip)  # the commit tried, for a resolver that must merge that one
        self.assertEqual(result["named"],
                         [{"finding": "src/lib.txt", "restates": "a file that conflicts with main"}])
        self.assertIn("src/lib.txt", result["reason"])
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), self.head)
        self.assertEqual(git(self.root, "status", "--porcelain"), "")
        self.assertFalse((self.root / ".git" / "MERGE_HEAD").exists())
        self.assertFalse(self.log.exists())
        self.assertEqual(list(self.run_dir.rglob("checkout-*")), [])
        kept = Path(git(self.root, "rev-parse", "--path-format=absolute", "--git-common-dir")) \
            / "agent-fail-proof" / "issue.json"
        self.assertFalse(kept.exists())

    def test_a_merge_option_that_asks_for_no_commit_still_ends_in_a_merge_commit_that_is_proved(self):
        main_tip = self.move_main("tests/main.sh", "main\n")
        git(self.root, "config", "branch.issue.mergeOptions", "--no-commit")
        self.prove(self.declared(), which=["--branch", "issue"])
        new_head = git(self.root, "rev-parse", "HEAD")
        self.assertEqual(git(self.root, "rev-list", "--parents", "-n", "1", "HEAD"),
                         f"{new_head} {self.head} {main_tip}")
        self.assertFalse((self.root / ".git" / "MERGE_HEAD").exists())
        self.assertEqual(self.log.read_text(encoding="utf-8").splitlines(),
                         [f"{main_tip} tests/dep.sh tests/indep.sh"] * 2)

    def test_an_ignored_local_file_at_a_path_the_integration_branch_starts_tracking_is_kept(self):
        (self.root / ".git" / "info" / "exclude").write_text("src/kept.txt\n", encoding="utf-8")
        git(self.root, "checkout", "-q", "main")
        self.write("src/kept.txt", "tracked on main\n")
        self.write("tests/main.sh", "main\n")
        git(self.root, "add", "-f", "src/kept.txt", "tests/main.sh")
        git(self.root, "commit", "-q", "-m", "main")
        git(self.root, "checkout", "-q", "issue")
        self.write("src/kept.txt", "local only\n")
        result = self.prove(self.declared(), which=["--branch", "issue"], expect=1)
        self.assertEqual(result["verdict"], "error")
        self.assertIn("src/kept.txt", result["reason"])
        self.assertEqual((self.root / "src" / "kept.txt").read_text(encoding="utf-8"), "local only\n")
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), self.head)
        self.assertFalse((self.root / ".git" / "MERGE_HEAD").exists())

    def test_an_ignored_local_file_where_a_directory_of_an_added_path_must_be_is_kept(self):
        (self.root / ".git" / "info" / "exclude").write_text("cache\n", encoding="utf-8")
        git(self.root, "checkout", "-q", "main")
        self.write("cache/data.txt", "upstream\n")
        self.write("tests/main.sh", "main\n")
        git(self.root, "add", "-f", "cache/data.txt", "tests/main.sh")
        git(self.root, "commit", "-q", "-m", "main")
        git(self.root, "checkout", "-q", "issue")
        self.write("cache", "precious local\n")
        result = self.prove(self.declared(), which=["--branch", "issue"], expect=1)
        self.assertEqual(result["verdict"], "error")
        self.assertIn("cache", result["reason"])
        self.assertEqual((self.root / "cache").read_text(encoding="utf-8"), "precious local\n")
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), self.head)
        self.assertFalse((self.root / ".git" / "MERGE_HEAD").exists())

    def test_an_ignored_local_file_that_differs_from_an_added_path_only_by_case_is_kept_where_git_ignores_case(self):
        git(self.root, "config", "core.ignorecase", "true")
        (self.root / ".git" / "info" / "exclude").write_text("*.log\ncache\n", encoding="utf-8")
        for added, local, text in (("Out.log", "out.log", "precious local\n"), ("Cache/x", "cache", "precious dir\n")):
            with self.subTest(added=added):
                git(self.root, "checkout", "-q", "main")
                self.write(added, "upstream\n")
                self.write("tests/main.sh", "main\n")
                git(self.root, "add", "-f", added, "tests/main.sh")
                git(self.root, "commit", "-q", "-m", f"main {added}")
                git(self.root, "checkout", "-q", "issue")
                (self.root / local).write_text(text, encoding="utf-8")
                result = self.prove(self.declared(), which=["--branch", "issue"], expect=1)
                self.assertEqual(result["verdict"], "error")
                self.assertIn(local, result["reason"])
                self.assertEqual((self.root / local).read_text(encoding="utf-8"), text)
                self.assertEqual(git(self.root, "rev-parse", "HEAD"), self.head)
                self.assertFalse((self.root / ".git" / "MERGE_HEAD").exists())
                (self.root / local).unlink()

    def keeps_ignored_local_file_spelt_otherwise_in_unicode(self, added, local):
        """The integration tip adds `added` (its bytes written to the index as given) over an ignored local file spelt
        `local`: the same name once Unicode normalization is ignored. Where git ignores case the filesystem may too."""
        git(self.root, "config", "core.ignorecase", "true")
        (self.root / ".git" / "info" / "exclude").write_text("*.log\n", encoding="utf-8")
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(GIT_ENV)
        git(self.root, "checkout", "-q", "main")
        self.write("tests/main.sh", "main\n")
        blob = git(self.root, "hash-object", "-w", "tests/main.sh")
        subprocess.run(["git", "-C", str(self.root), "update-index", "--add", "-z", "--index-info"],
                       input=f"100644 {blob}\t{added}\0".encode("utf-8"), check=True, env=env, timeout=60)
        git(self.root, "add", "tests/main.sh")
        git(self.root, "commit", "-q", "-m", "main")
        git(self.root, "checkout", "-q", "issue")
        on_disk = os.path.join(os.fsencode(self.root), local.encode("utf-8"))
        with open(on_disk, "w", encoding="utf-8") as out:
            out.write("precious local\n")
        result = self.prove(self.declared(), which=["--branch", "issue"], expect=1)
        self.assertEqual(result["verdict"], "error")
        self.assertIn(unicodedata.normalize("NFC", local), unicodedata.normalize("NFC", result["reason"]))
        with open(on_disk, encoding="utf-8") as kept:
            self.assertEqual(kept.read(), "precious local\n")
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), self.head)
        self.assertFalse((self.root / ".git" / "MERGE_HEAD").exists())

    def test_an_ignored_local_file_in_decomposed_unicode_is_kept_when_the_tip_adds_it_composed(self):
        self.keeps_ignored_local_file_spelt_otherwise_in_unicode(
            unicodedata.normalize("NFC", "café.log"), unicodedata.normalize("NFD", "café.log"))

    def test_an_ignored_local_file_in_composed_unicode_is_kept_when_the_tip_adds_it_decomposed(self):
        self.keeps_ignored_local_file_spelt_otherwise_in_unicode(
            unicodedata.normalize("NFD", "café.log"), unicodedata.normalize("NFC", "café.log"))

    def test_an_ignored_local_directory_that_holds_other_files_does_not_stop_the_merge(self):
        (self.root / ".git" / "info" / "exclude").write_text("cache\n", encoding="utf-8")
        git(self.root, "checkout", "-q", "main")
        self.write("cache/data.txt", "upstream\n")
        self.write("tests/main.sh", "main\n")
        git(self.root, "add", "-f", "cache/data.txt", "tests/main.sh")
        git(self.root, "commit", "-q", "-m", "main")
        git(self.root, "checkout", "-q", "issue")
        self.write("cache/other.txt", "local\n")
        self.prove(self.declared(), which=["--branch", "issue"])
        self.assertEqual((self.root / "cache" / "other.txt").read_text(encoding="utf-8"), "local\n")
        self.assertEqual((self.root / "cache" / "data.txt").read_text(encoding="utf-8"), "upstream\n")

    def test_a_fetch_that_advances_a_stale_tracking_ref_to_a_commit_the_branch_holds_reselects_the_tests(self):
        main_tip = self.move_main("tests/main.sh", "main\n")
        git(self.root, "merge", "-q", "--no-ff", "-m", "take main", "main")
        origin = self.root.parent / "origin.git"
        git(self.root.parent, "init", "-q", "--bare", "-b", "main", str(origin))
        git(self.root, "remote", "add", "origin", str(origin))
        git(self.root, "push", "-q", "origin", "main")
        git(self.root, "update-ref", "refs/remotes/origin/main", self.tip)
        mock_pause = mock.patch.object(fail_proof.time, "sleep")
        with mock_pause:
            result = self.prove(self.declared(), which=["--branch", "issue"])
        self.assertEqual(sorted(row["name"] for row in result["tests"]), ["tests/dep.sh", "tests/indep.sh"])
        self.assertEqual(self.log.read_text(encoding="utf-8").splitlines(),
                         [f"{main_tip} tests/dep.sh tests/indep.sh"] * 2)

    def test_a_merge_abort_that_fails_after_a_conflict_is_an_error_saying_the_merge_is_still_in_progress(self):
        self.move_main("src/lib.txt", "main\n")
        real = fail_proof.git

        def refusing(root, *args, check=True):
            if args[:2] == ("merge", "--abort"):
                return subprocess.CompletedProcess(args, 128, "", "boom")
            return real(root, *args, check=check)

        with mock.patch.object(fail_proof, "git", refusing):
            result = self.prove(self.declared(), which=["--branch", "issue"], expect=1)
        self.assertEqual(result["verdict"], "error")
        self.assertNotIn("files", result)
        self.assertIn("still in progress", result["reason"])
        self.assertTrue((self.root / ".git" / "MERGE_HEAD").exists())

    def test_a_branch_already_up_to_date_is_proved_with_no_merge_commit(self):
        count = git(self.root, "rev-list", "--count", "HEAD")
        self.prove(self.declared(), which=["--branch", "issue"])
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), self.head)
        self.assertEqual(git(self.root, "rev-list", "--count", "HEAD"), count)

    def test_a_head_call_is_never_synced(self):
        self.move_main("tests/main.sh", "main\n")
        self.prove(self.declared())
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), self.head)
        for line in self.log.read_text(encoding="utf-8").splitlines():
            self.assertTrue(line.startswith(self.tip), line)

    def test_a_behind_branch_whose_change_holds_no_test_is_not_merged(self):
        self.move_main("tests/main.sh", "main\n")
        git(self.root, "checkout", "-q", "-b", "plain", self.tip)
        self.write("src/lib.txt", "plain\n")
        git(self.root, "commit", "-q", "-am", "plain")
        plain_head = git(self.root, "rev-parse", "HEAD")
        result = self.prove(self.declared(), which=["--branch", "plain"])
        self.assertEqual((result["verdict"], result["reason"]), ("unmeasured", "no changed test"))
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), plain_head)

    def test_a_behind_branch_checked_out_in_no_worktree_is_an_error(self):
        git(self.root, "branch", "loose", "issue")
        self.move_main("tests/main.sh", "main\n")
        result = self.prove(self.declared(), which=["--branch", "loose"], expect=1)
        self.assertEqual(result["verdict"], "error")
        self.assertIn("checked out in no worktree", result["reason"])
        self.assertEqual(git(self.root, "rev-parse", "loose"), self.head)

    def test_a_merge_that_fails_with_no_conflict_is_an_error_and_leaves_no_merge(self):
        self.move_main("src/other.txt", "main\n")
        self.write("src/other.txt", "local\n")
        result = self.prove(self.declared(), which=["--branch", "issue"], expect=1)
        self.assertEqual(result["verdict"], "error")
        self.assertNotIn("files", result)
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), self.head)
        self.assertFalse((self.root / ".git" / "MERGE_HEAD").exists())
        self.assertEqual((self.root / "src" / "other.txt").read_text(encoding="utf-8"), "local\n")

    def test_a_merge_already_in_progress_is_an_error_and_is_left_as_it_is(self):
        self.move_main("src/other.txt", "main\n")
        git(self.root, "merge", "-q", "--no-ff", "--no-commit", "main")
        result = self.prove(self.declared(), which=["--branch", "issue"], expect=1)
        self.assertEqual(result["verdict"], "error")
        self.assertIn("in progress", result["reason"])
        self.assertTrue((self.root / ".git" / "MERGE_HEAD").exists())

    def test_a_stacked_run_s_branch_behind_its_integration_branch_is_not_merged(self):
        self.move_main("tests/main.sh", "main\n")
        count = git(self.root, "rev-list", "--count", "HEAD")
        self.run_dir.mkdir(parents=True, exist_ok=True)
        stacked_branch.write(self.run_dir, stacked_branch.Stack(7, "7-20261205T000000Z-0001", "issue-7", self.tip))
        result = self.prove(self.declared(), which=["--branch", "issue"])
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), self.head)
        self.assertEqual(git(self.root, "rev-list", "--count", "HEAD"), count)
        self.assertEqual(sorted(row["name"] for row in result["tests"]), ["tests/dep.sh", "tests/indep.sh"])
        for line in self.log.read_text(encoding="utf-8").splitlines():
            self.assertTrue(line.startswith(self.tip), line)

    def test_an_unreadable_stack_record_is_an_error_before_any_merge(self):
        self.move_main("tests/main.sh", "main\n")
        self.run_dir.mkdir(parents=True, exist_ok=True)
        (self.run_dir / "stack.json").write_text("{}", encoding="utf-8")
        result = self.prove(self.declared(), which=["--branch", "issue"], expect=1)
        self.assertEqual(result["verdict"], "error")
        self.assertIn("stack.json", result["reason"])
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), self.head)
        self.assertFalse(self.log.exists())

    def behind_with_origin(self):
        """`issue` behind `main`, both pushed to an `origin` remote; the new tip of `main`."""
        main_tip = self.move_main("tests/main.sh", "main\n")
        origin = self.root.parent / "origin.git"
        git(self.root.parent, "init", "-q", "--bare", "-b", "main", str(origin))
        git(self.root, "remote", "add", "origin", str(origin))
        git(self.root, "push", "-q", "origin", "main")
        return main_tip

    def prove_with_failing_fetches(self, stderr, failures):
        """A `--branch` proof whose first `failures` fetches fail with `stderr`; the result, the fetch count and the
        pauses taken."""
        real = fail_proof.git
        fetches, pauses = [], []

        def flaky(root, *args, check=True):
            if args[:1] == ("fetch",):
                fetches.append(args)
                if len(fetches) <= failures:
                    failed = subprocess.CompletedProcess(args, 128, "", stderr)
                    if check:
                        raise fail_proof.ProofError(f"git fetch: {stderr}")
                    return failed
            return real(root, *args, check=check)

        with mock.patch.object(fail_proof, "git", flaky), \
                mock.patch.object(fail_proof, "time", mock.Mock(sleep=pauses.append)):
            result = self.prove(self.declared(), which=["--branch", "issue"], expect=0 if failures < 2 else 1)
        return result, fetches, pauses

    def test_a_fetch_that_lost_a_race_for_the_tracking_ref_is_run_once_more(self):
        main_tip = self.behind_with_origin()
        result, fetches, pauses = self.prove_with_failing_fetches(
            "error: cannot lock ref 'refs/remotes/origin/main': is at aaa but expected bbb", 1)
        self.assertEqual((result["verdict"], len(fetches), len(pauses)), ("passing", 2, 1))
        self.assertEqual(git(self.root, "rev-parse", "HEAD^2"), main_tip)

    def test_a_fetch_the_network_failed_is_run_once_more(self):
        self.behind_with_origin()
        result, fetches, pauses = self.prove_with_failing_fetches("fatal: unable to access: Connection timed out", 1)
        self.assertEqual((result["verdict"], len(fetches), len(pauses)), ("passing", 2, 1))

    def test_a_fetch_that_fails_again_is_an_error_after_one_retry(self):
        self.behind_with_origin()
        result, fetches, pauses = self.prove_with_failing_fetches("error: but expected bbb", 2)
        self.assertEqual((result["verdict"], len(fetches), len(pauses)), ("error", 2, 1))
        self.assertIn("git fetch", result["reason"])
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), self.head)

    def test_a_pause_another_thread_takes_during_the_proof_is_not_the_fetch_retry_pause(self):
        self.behind_with_origin()
        stop = threading.Event()

        def sleeper():
            while not stop.is_set():
                time.sleep(0.001)

        thread = threading.Thread(target=sleeper, daemon=True)
        thread.start()
        try:
            result, fetches, pauses = self.prove_with_failing_fetches("error: but expected bbb", 1)
        finally:
            stop.set()
            thread.join()
        self.assertEqual((result["verdict"], len(fetches), len(pauses)), ("passing", 2, 1))

    def test_a_fetch_that_fails_for_another_reason_is_an_error_with_no_retry(self):
        self.behind_with_origin()
        result, fetches, pauses = self.prove_with_failing_fetches("fatal: repository not found", 2)
        self.assertEqual((result["verdict"], len(fetches), len(pauses)), ("error", 1, 0))

    def test_a_run_that_times_out_names_the_limit_scaled_to_its_files(self):
        real = subprocess.run
        seen = []

        def fake(argv, **kwargs):
            if argv[:2] == ["sh", "adapter.sh"]:
                seen.append(kwargs["timeout"])
                raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
            return real(argv, **kwargs)

        with mock.patch.object(fail_proof.subprocess, "run", side_effect=fake):
            result = self.prove(self.declared(), expect=1)
        self.assertEqual((result["verdict"], result["reason"]),
                         ("error", "the run with the change timed out after 300 s"))
        self.assertEqual(seen, [300])

    def test_a_set_beyond_the_ceiling_stops_before_any_sync_or_run_naming_its_count(self):
        for number in range(101):
            self.write(f"tests/t{number:03d}.sh", "t\n")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "many")
        before = git(self.root, "rev-parse", "issue")
        self.move_main("src/other.txt", "other\n")
        result = self.prove(self.declared(), expect=1, which=["--branch", "issue"])
        self.assertEqual(result["reason"], "103 test files to prove need 1545 s at 15 s each, "
                                           "over the 1500 s ceiling (at most 100 files): split the change")
        self.assertEqual(git(self.root, "rev-parse", "issue"), before)
        self.assertFalse(self.log.exists())
        self.assertEqual(list(self.run_dir.rglob("checkout-*")), [])

    def test_run_2204_shape_proves_only_its_76_changed_files_within_the_ceiling(self):
        git(self.root, "checkout", "-q", "main")
        for number in range(63):
            self.write(f"tests/r{number:02d}.sh", f"r{number:02d}\n")
        for number in range(10):
            self.write(f"tests/e{number:02d}.sh", f"e{number:02d}\n")
        for number in range(6):
            self.write(f"tests/m{number:02d}.sh", f"m{number:02d}\n")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "many")
        tip = git(self.root, "rev-parse", "HEAD")
        git(self.root, "checkout", "-q", "issue")

        def append(name):
            with (self.root / name).open("a", encoding="utf-8") as handle:
                handle.write("edited\n")

        def move():
            for number in range(63):
                git(self.root, "mv", f"tests/r{number:02d}.sh", f"tests/r{number:02d}_moved.sh")
            for number in range(10):
                append(f"tests/e{number:02d}.sh")
            for number in range(6):
                git(self.root, "mv", f"tests/m{number:02d}.sh", f"tests/m{number:02d}_moved.sh")
                append(f"tests/m{number:02d}_moved.sh")
            for number in range(60):
                self.write(f"tests/a{number:02d}.sh", f"a{number:02d}\n")

        shape_head = self.branch_from_main("shape", move)
        expected = sorted([f"tests/e{n:02d}.sh" for n in range(10)]
                          + [f"tests/m{n:02d}_moved.sh" for n in range(6)]
                          + [f"tests/a{n:02d}.sh" for n in range(60)])
        self.assertEqual(len(expected), 76)
        real = subprocess.run
        timeouts = []

        def recording(argv, **kwargs):
            if argv[:2] == ["sh", "adapter.sh"]:
                timeouts.append(kwargs["timeout"])
            return real(argv, **kwargs)

        with mock.patch.object(fail_proof.subprocess, "run", side_effect=recording):
            result = self.prove(self.declared(), which=["--head", shape_head])
        self.assertEqual(sorted(row["name"] for row in result["tests"]), expected)
        self.assertEqual(self.log.read_text(encoding="utf-8").splitlines(),
                         [f"{tip} {' '.join(expected)}"] * 2)
        self.assertEqual(timeouts, [1140, 1140])


class AcceptedProofTest(ProveFixture, unittest.TestCase):
    """ADR-delivery-050: a test the lead accepted as failing at an earlier head is kept unmeasured."""

    def commit(self, message, **files):
        for name, text in files.items():
            self.write(name.replace("__", "/").replace("_dot_", "."), text)
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", message)
        return git(self.root, "rev-parse", "HEAD")

    def test_an_accepted_failing_test_is_kept_unmeasured_until_a_fix_edits_its_file_or_another_test_fails(self):
        git(self.root, "rm", "-q", "-f", "tests/indep.sh")
        accepted_at = self.commit("only dep")
        entry = {"test": "tests/dep.sh", "head": accepted_at}
        fix = self.commit("review fix", src__lib_dot_txt="fixed\n")
        failing = "tests/dep.sh"
        # Without the acceptance the failing test is the error, and it is named in `failing`.
        result = self.prove(self.declared(), expect=1, fail=failing, which=["--head", fix])
        self.assertEqual((result["verdict"], result["failing"]), ("error", ["tests/dep.sh"]))
        # A later commit that changes only a non-test file keeps it, unmeasured.
        result = self.prove(self.declared(), fail=failing, which=["--head", fix], accepted=[entry])
        self.assertEqual((result["verdict"], result["measured"], result["tests"], result["passing"]),
                         ("unmeasured", False, [], []))
        self.assertEqual((result["unmeasured"], result["accepted"]), (["tests/dep.sh"], ["tests/dep.sh"]))
        self.assertIn(f"tests/dep.sh accepted at {accepted_at}", result["reason"])
        # The head it was accepted at keeps it too.
        result = self.prove(self.declared(), fail=failing, which=["--head", accepted_at], accepted=[entry])
        self.assertEqual(result["verdict"], "unmeasured")
        # A commit that edits the test's file is the error again.
        edited = self.commit("edit the test", tests__dep_dot_sh="dep edited\n")
        result = self.prove(self.declared(), expect=1, fail=failing, which=["--head", edited], accepted=[entry])
        self.assertEqual((result["verdict"], result["failing"]), ("error", ["tests/dep.sh"]))
        # A commit that adds another failing test names it, and only it.
        git(self.root, "checkout", "-q", "-b", "added", fix)
        added = self.commit("another test", tests__other_dot_sh="other\n")
        result = self.prove(self.declared(), expect=1, fail="tests/dep.sh tests/other.sh", which=["--head", added],
                            accepted=[entry])
        self.assertEqual((result["verdict"], result["failing"]), ("error", ["tests/other.sh"]))

    def test_a_kept_test_beside_a_measured_one_leaves_the_proof_proved_with_the_kept_test_named_and_recorded(self):
        entry = {"test": "tests/indep.sh", "head": self.head}
        fix = self.commit("review fix", src__lib_dot_txt="fixed\n")
        result = self.prove(self.declared(), fail="tests/indep.sh", which=["--branch", "issue"], accepted=[entry])
        self.assertEqual((result["verdict"], result["measured"], result["passing"]), ("proved", True, []))
        self.assertEqual([row["name"] for row in result["tests"]], ["tests/dep.sh"])
        self.assertEqual((result["unmeasured"], result["accepted"]), (["tests/indep.sh"], ["tests/indep.sh"]))
        self.assertEqual(result["reason"], f"tests/indep.sh accepted at {self.head}")
        kept = Path(git(self.root, "rev-parse", "--path-format=absolute", "--git-common-dir")) \
            / "agent-fail-proof" / "issue.json"
        proof = suite_record.read_proof(kept)
        self.assertEqual((proof["verdict"], proof["head"]), ("proved", fix))
        self.assertEqual([row["name"] for row in proof["tests"]], ["tests/dep.sh"])

    def test_an_acceptance_that_is_malformed_blank_or_not_of_an_ancestor_head_accepts_nothing(self):
        git(self.root, "rm", "-q", "-f", "tests/indep.sh")
        accepted_at = self.commit("only dep")
        fix = self.commit("review fix", src__lib_dot_txt="fixed\n")
        git(self.root, "checkout", "-q", "-b", "aside", accepted_at)
        aside = self.commit("aside", src__aside_dot_txt="a\n")
        for bad in ([{"test": "tests/dep.sh"}], {"test": "tests/dep.sh", "head": accepted_at}, ["tests/dep.sh"]):
            result = self.prove(self.declared(), expect=1, accepted=bad, which=["--head", fix])
            self.assertIn("--accepted is not a list", result["reason"])
        for entry in ({"test": "  ", "head": accepted_at}, {"test": "tests/dep.sh", "head": "abc"},
                      {"test": "tests/dep.sh", "head": aside}):
            result = self.prove(self.declared(), expect=1, fail="tests/dep.sh", accepted=[entry], which=["--head", fix])
            self.assertEqual((result["verdict"], result["failing"]), ("error", ["tests/dep.sh"]))


class RunLimitTest(unittest.TestCase):
    def test_a_set_with_an_on_dotnet_test_gets_the_build_allowance_beyond_the_ceiling_of_its_files(self):
        # The adapter builds the .NET tool inside the timed run (issue 2526), so a cold build must not eat the tests' time.
        paths = ["tests/test_a.py", "tests/test_x_on_dotnet.py"]
        self.assertEqual(fail_proof.run_limit(2, paths), 300 + fail_proof.DOTNET_BUILD_SECONDS)
        self.assertEqual(fail_proof.run_limit(2, ["tests/test_a.py", "tests/test_b.py"]), 300)

    def test_the_limit_is_the_floor_then_grows_per_file_up_to_the_ceiling_and_stops_past_it(self):
        self.assertEqual([fail_proof.run_limit(count) for count in (1, 20, 21, 76, 100)],
                         [300, 300, 315, 1140, 1500])
        with self.assertRaises(fail_proof.ProofError) as raised:
            fail_proof.run_limit(101)
        self.assertEqual(str(raised.exception),
                         "101 test files to prove need 1515 s at 15 s each, "
                         "over the 1500 s ceiling (at most 100 files): split the change")


if __name__ == "__main__":
    unittest.main()
