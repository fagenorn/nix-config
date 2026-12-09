"""The narrowed `verified-tree run` (issue 2062): it reruns the failed ids, the touched tests from the pre-fix head and
the `pre_commit` guards, and carries the other passes.

Each test drives `python -m agent_tools.verification.verified_tree run --head --commit --digest` in the
throwaway repository of `tests/test_verified_tree.py`, whose `RunTest` this module's class extends.
"""
import json
import subprocess
import sys

from agent_tools.verification import verified_tree
from tests import test_verified_tree as verified

TIER = "integration"  # every case builds a git repository and runs verified-tree and verify-slot as child processes

GUARD = {"guard": {"pre_commit": True}}
MEMBER = "tests/test_a.py"


class NarrowedRunTest(verified.RunTest):
    """The narrowed `run`: it reruns the failed ids, the touched-tests commands and the guards, and carries the rest."""

    JSON_CHECK = ("import json;t=open('data.json').read();"
                  "(print('data.json is not two-space indented'),sys.exit(1)) "
                  "if t!=json.dumps(json.loads(t),indent=2)+chr(10) else None")

    def indented(self, indent, **value):
        return json.dumps({"a": 1, **value}, indent=indent) + "\n"

    def touched_code(self):
        """A touched-tests command: it writes a selection, logs the base and members it was given, and fails
        naming `MEMBER` as the suite runner does while `broken.txt` holds `x`."""
        return ("import json;"
                "open(os.environ['VERIFIED_TREE_SELECTION'],'w').write(json.dumps({'base':'origin/main','selected':['t.py']}));"
                f"open({str(self.log)!r},'a').write('base='+os.environ.get('VERIFIED_TREE_BASE','-')"
                "+' members='+os.environ.get('VERIFIED_TREE_MEMBERS','-')+chr(10));"
                "broken=os.path.exists('broken.txt') and open('broken.txt').read().strip()=='x';"
                f"print('suite-runner: failed {MEMBER}' if broken else '');sys.exit(1 if broken else 0)")

    def unattributed_code(self, selection="{'base':'origin/main','selected':['t.py']}", exit_code="1"):
        """A touched-tests command that fails while `broken.txt` holds `x` and names no failed member."""
        return ("import json;"
                f"open(os.environ['VERIFIED_TREE_SELECTION'],'w').write(json.dumps({selection}));"
                f"open({str(self.log)!r},'a').write('base='+os.environ.get('VERIFIED_TREE_BASE','-')"
                "+' members='+os.environ.get('VERIFIED_TREE_MEMBERS','-')+chr(10));"
                "broken=os.path.exists('broken.txt') and open('broken.txt').read().strip()=='x';"
                f"print('build failed' if broken else '');sys.exit({exit_code} if broken else 0)")

    def first_failed(self, extra_files=None):
        """A first run whose `test` fails naming data.json; returns its answer."""
        self.declare({"lint": "", "test": self.JSON_CHECK})
        self.branch_change({"data.json": self.indented(4), "x.py": "if True:\n    pass\n",
                            **(extra_files or {})})
        first = self.answer(self.run_verified())
        self.assertEqual(first["verdict"], "failed")
        return first

    def narrowed(self, first):
        head = self.git("rev-parse", "HEAD", cwd=self.worktree)
        return self.run_verified("--head", first["head"], "--commit", head,
                                 "--digest", verified_tree.results_digest(first["results"]))

    def rewritten(self, change):
        """The last verification file after `change(document)`, as another run at the same head would leave it."""
        last = verified_tree.last_path(self.worktree)
        document = json.loads(last.read_text())
        change(document)
        last.write_text(json.dumps(document) + "\n")
        return document

    def test_a_narrowed_run_runs_only_the_failed_ids_and_carries_the_passes(self):
        first = self.first_failed()
        self.branch_change({"data.json": self.indented(2)})
        logged = self.logged()
        answer = self.answer(self.narrowed(first))
        lint, test = answer["results"]
        where = str(self.worktree.resolve())
        self.assertEqual(answer["verdict"], "passed")
        self.assertEqual(self.logged(), logged + [f"{where} test"])
        self.assertEqual(lint, {**first["results"][0], "carried_from": first["head"]})
        self.assertEqual((test["status"], test["narrowed"], test["base"]), ("pass", True, first["head"]))
        done = subprocess.run(
            [sys.executable, "-m", "agent_tools.verification.verified_tree", "check"],
            cwd=self.worktree, capture_output=True, text=True, check=False, env=self.env)
        self.assertEqual(json.loads(done.stdout)["status"], "verified")

    def test_a_fix_reruns_the_failed_ids_the_touched_tests_on_the_failed_members_from_the_pre_fix_head_and_the_guards(self):
        self.declare({"lint": self.JSON_CHECK, "touched": self.touched_code(), "guard": "", "other": ""},
                     conditions=GUARD)
        self.branch_change({"data.json": self.indented(4), "broken.txt": "x\n"})
        first = self.answer(self.run_verified())
        self.assertEqual([r["status"] for r in first["results"]], ["fail", "fail", "pass", "pass"])
        self.assertEqual(first["results"][1]["failed"], [MEMBER])
        where = str(self.worktree.resolve())
        logged = self.logged()
        self.branch_change({"data.json": self.indented(2), "broken.txt": "ok\n"})
        answer = self.answer(self.narrowed(first))
        lint, touched, guard, other = answer["results"]
        self.assertEqual(self.logged(), logged + [
            f"{where} lint", f"{where} touched", f"base={first['head']} members={json.dumps([MEMBER])}",
            f"{where} guard"])
        self.assertEqual(answer["verdict"], "passed")
        for ran in (lint, touched, guard):
            self.assertEqual((ran["status"], ran["narrowed"], ran["base"]), ("pass", True, first["head"]))
        self.assertEqual(touched["selection"], {"base": "origin/main", "selected": ["t.py"]})
        self.assertEqual(other, {**first["results"][3], "carried_from": first["head"]})
        self.assertEqual(json.loads(self.recorded())["verification"], ["lint", "touched", "guard", "other"])
        stored = json.loads(verified_tree.last_path(self.worktree).read_text())
        self.assertEqual(stored["results"], answer["results"])

    def all_pass_first(self):
        """A first run that passes every id, `other` conditional on `data.json`; returns its answer."""
        scoped = {"other": {"when_changed": ["data.json"], "skip_reason": "no data change"}}
        self.declare({"lint": self.JSON_CHECK, "touched": self.touched_code(), "guard": "", "other": ""},
                     conditions={**GUARD, **scoped})
        self.branch_change({"data.json": self.indented(2)})
        first = self.answer(self.run_verified())
        self.assertEqual([r["status"] for r in first["results"]], ["pass", "pass", "pass", "pass"])
        return first

    def test_a_narrowed_run_from_an_all_pass_head_carries_only_a_conditional_pass_the_fix_cannot_affect(self):
        first = self.all_pass_first()
        where = str(self.worktree.resolve())
        logged = self.logged()
        self.branch_change({"other.txt": "a fix\n"})
        fix = self.git("rev-parse", "HEAD", cwd=self.worktree)
        answer = self.answer(self.narrowed(first))
        lint, touched, guard, other = answer["results"]
        self.assertEqual(answer["verdict"], "passed")
        self.assertEqual(answer["head"], fix)
        self.assertEqual(self.logged(), logged + [f"{where} lint", f"{where} touched", f"base={first['head']} members=-",
                                                  f"{where} guard"])
        for ran in (lint, touched, guard):
            self.assertEqual((ran["status"], ran["narrowed"], ran["base"]), ("pass", True, first["head"]))
            self.assertNotIn("carried_from", ran)
        self.assertEqual(other, {**first["results"][3], "carried_from": first["head"]})
        stored = json.loads(verified_tree.last_path(self.worktree).read_text())
        self.assertEqual((stored["head"], stored["results"]), (fix, answer["results"]))
        self.assertEqual(json.loads(self.recorded())["verification"], ["lint", "touched", "guard", "other"])

    def test_a_narrowed_run_from_an_all_pass_head_reruns_a_conditional_id_the_fix_touches(self):
        first = self.all_pass_first()
        self.branch_change({"data.json": self.indented(2, b=2)})
        answer = self.answer(self.narrowed(first))
        self.assertEqual(answer["verdict"], "passed")
        for ran in answer["results"]:
            self.assertEqual((ran["status"], ran["narrowed"], ran["base"]), ("pass", True, first["head"]), ran)

    def test_a_passing_touched_tests_id_runs_from_the_pre_fix_head_with_no_members_and_a_failure_stays_failed(self):
        self.declare({"lint": self.JSON_CHECK, "touched": self.touched_code(), "other": ""})
        self.branch_change({"data.json": self.indented(4)})
        first = self.answer(self.run_verified())
        self.assertEqual([r["status"] for r in first["results"]], ["fail", "pass", "pass"])
        where = str(self.worktree.resolve())
        logged = self.logged()
        self.branch_change({"data.json": self.indented(3), "other.txt": "outside\n"})
        answer = self.answer(self.narrowed(first))
        self.assertEqual(self.logged(), logged + [f"{where} lint", f"{where} touched",
                                                  f"base={first['head']} members=-"])
        self.assertEqual(answer["verdict"], "failed")
        self.assertEqual([r["status"] for r in answer["results"]], ["fail", "pass", "pass"])
        self.assertEqual(answer["results"][2], {**first["results"][2], "carried_from": first["head"]})

    def test_a_failed_touched_tests_id_that_still_fails_keeps_its_failed_members(self):
        self.declare({"lint": "", "touched": self.touched_code()})
        self.branch_change({"broken.txt": "x\n"})
        first = self.answer(self.run_verified())
        self.assertEqual([r["status"] for r in first["results"]], ["pass", "fail"])
        self.branch_change({"other.txt": "outside\n"})
        answer = self.answer(self.narrowed(first))
        self.assertEqual(answer["verdict"], "failed")
        self.assertEqual(answer["results"][1]["failed"], [MEMBER])
        self.assertEqual(answer["results"][1]["narrowed"], True)
        self.assertEqual(answer["results"][0]["carried_from"], first["head"])

    def reruns_the_whole_original_selection(self, code):
        self.declare({"lint": "", "touched": code})
        self.branch_change({"broken.txt": "x\n"})
        first = self.answer(self.run_verified())
        self.assertEqual(first["results"][1]["status"], "fail")
        self.branch_change({"other.txt": "outside\n"})
        answer = self.answer(self.narrowed(first))
        self.assertEqual(self.logged()[-1], "base=- members=-")
        self.assertEqual(answer["verdict"], "failed")
        self.assertNotIn("narrowed", answer["results"][1])
        self.branch_change({"broken.txt": "ok\n"})
        self.assertEqual(self.answer(self.narrowed(answer))["verdict"], "passed")

    def test_a_failed_touched_tests_id_that_names_no_member_reruns_its_whole_original_selection(self):
        self.reruns_the_whole_original_selection(self.unattributed_code())

    def test_a_failed_touched_tests_id_whose_selection_holds_a_dotnet_project_reruns_it_whole(self):
        code = self.unattributed_code(
            "{'base':'origin/main','selected':['t.py'],'dotnet':['A.Tests/A.Tests.csproj']}")
        self.reruns_the_whole_original_selection(code.replace("print('build failed'", f"print('suite-runner: failed {MEMBER}'"))

    def test_a_carried_pass_keeps_its_first_carried_from(self):
        first = self.first_failed()
        document = self.rewritten(lambda document: document["results"][0].update(carried_from="c" * 40))
        self.branch_change({"data.json": self.indented(2)})
        lint = self.answer(self.narrowed({**first, "results": document["results"]}))["results"][0]
        self.assertEqual(lint["carried_from"], "c" * 40)

    def test_a_narrowed_runs_results_are_not_stored_as_passes_of_its_tree(self):
        first = self.first_failed()
        self.branch_change({"data.json": self.indented(2)})
        narrowed = self.answer(self.narrowed(first))
        self.assertEqual(narrowed["verdict"], "passed")
        ledger = verified_tree.last_path(self.worktree).with_name(verified_tree.PASSES_NAME)
        stored = json.loads(ledger.read_text())["passes"]
        self.assertEqual({entry["tree"] for entry in stored}, {first["tree"]})  # the first run's lint pass only
        logged = self.logged()
        plain = self.answer(self.run_verified())
        self.assertEqual(plain["tree"], narrowed["tree"])
        self.assertEqual([entry["status"] for entry in plain["results"]], ["pass", "pass"])
        self.assertEqual(len(self.logged()), len(logged) + 2)

    def test_a_narrowed_run_whose_evidence_does_not_bind_runs_every_id_plainly(self):
        first = self.first_failed()
        last = verified_tree.last_path(self.worktree)
        stored = last.read_text()
        where = str(self.worktree.resolve())
        passes = last.with_name(verified_tree.PASSES_NAME)

        def other_head():
            self.branch_change({"data.json": self.indented(2)})
            earlier = self.git("rev-parse", "HEAD", cwd=self.worktree)
            self.branch_change({"data.json": self.indented(3)})
            return earlier

        def no_file():
            self.branch_change({"data.json": self.indented(2)})
            last.unlink()

        def a_no_slot_result():
            self.branch_change({"data.json": self.indented(2)})
            self.rewritten(lambda document: document["results"][0].update(no_slot=True))

        cases = {"another head": other_head, "no last verification file": no_file,
                 "a no_slot result": a_no_slot_result}
        for name, arrange in cases.items():
            with self.subTest(name):
                self.git("reset", "-q", "--hard", first["head"], cwd=self.worktree)
                last.write_text(stored)
                self.log.unlink(missing_ok=True)
                passes.unlink(missing_ok=True)  # each case starts from no earlier pass at its tree
                head = arrange()
                stored_results = json.loads(last.read_text())["results"] if last.exists() else []
                done = self.run_verified("--head", head or first["head"], "--commit",
                                         self.git("rev-parse", "HEAD", cwd=self.worktree),
                                         "--digest", verified_tree.results_digest(stored_results))
                answer = self.answer(done)
                self.assertEqual(self.logged(), [f"{where} lint", f"{where} test"])
                for entry in answer["results"]:
                    self.assertNotIn("carried_from", entry)
                    self.assertNotIn("narrowed", entry)

    def test_a_narrowed_run_whose_evidence_does_not_bind_runs_every_id_despite_a_pass_stored_at_its_tree(self):
        """Pins that a narrowed run whose evidence does not bind runs every id plainly, even when a pass is stored at
        its tree. Main has no stored passes to skip on, so it passes before and after; it fails if the skip
        short-cuts an unbound narrowed run."""
        self.declare({"lint": "", "test": ""})
        first = self.answer(self.run_verified())
        self.assertEqual([entry["status"] for entry in first["results"]], ["pass", "pass"])
        self.git("commit", "-q", "--allow-empty", "-m", "same tree", cwd=self.worktree)
        logged = self.logged()
        answer = self.answer(self.run_verified(
            "--head", first["head"], "--commit", self.git("rev-parse", "HEAD", cwd=self.worktree),
            "--digest", verified_tree.results_digest([])))
        where = str(self.worktree.resolve())
        self.assertEqual(self.logged(), logged + [f"{where} lint", f"{where} test"])
        self.assertEqual([entry["status"] for entry in answer["results"]], ["pass", "pass"])

    def test_a_narrowed_run_carries_nothing_when_the_stored_results_are_not_the_ones_graded(self):
        first = self.first_failed()
        self.rewritten(lambda document: document["results"][0].update(summary="another run"))
        self.branch_change({"data.json": self.indented(2)})
        logged = self.logged()
        answer = self.answer(self.narrowed(first))
        where = str(self.worktree.resolve())
        self.assertEqual(self.logged(), logged + [f"{where} lint", f"{where} test"])
        for entry in answer["results"]:
            self.assertNotIn("carried_from", entry)
            self.assertNotIn("narrowed", entry)

    def test_the_commands_of_a_run_see_the_override_variables_only_when_the_run_sets_them(self):
        self.env.update(VERIFIED_TREE_BASE="ambient", VERIFIED_TREE_MEMBERS='["ambient"]')
        self.declare({"touched": self.touched_code()})
        self.branch_change({"other.txt": "x\n"})
        self.answer(self.run_verified())
        self.assertEqual(self.logged()[1:], ["base=- members=-"])

    def test_a_narrowed_run_at_another_head_than_the_fix_is_an_error(self):
        first = self.first_failed()
        self.branch_change({"data.json": self.indented(2)})
        logged = self.logged()
        answer = self.answer(self.run_verified("--head", first["head"], "--commit", first["head"],
                                               "--digest", verified_tree.results_digest(first["results"])), 1)
        self.assertEqual(answer["verdict"], "error")
        self.assertTrue(answer["detail"].startswith("the narrowed verification would run at"))
        self.assertEqual(self.logged(), logged)

    def test_a_narrowed_run_given_only_one_of_its_flags_is_a_usage_error(self):
        self.declare({"lint": "", "test": ""})
        answer = self.answer(self.run_verified("--head", "a" * 40), 1)
        self.assertEqual(answer["verdict"], "error")
        self.assertTrue(answer["detail"].startswith("usage:"))


# RunTest's own tests are not repeated here: only the narrowed ones belong to this class.
for _name in [name for name in vars(verified.RunTest) if name.startswith("test_")]:
    setattr(NarrowedRunTest, _name, None)
