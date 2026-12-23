"""The `suite-upkeep file` command of `agent_tools.delivery.suite_upkeep` (issue 2140).

A real git repository holds a project's two record files at a commit; the registry, the project source and the
forge are stubbed, so the command is measured end to end through `main` without a network.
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

from agent_tools.delivery import suite_upkeep
from agent_tools.verification import verify_exec

TIER = "nightly"  # quarantined retired legacy daemon / console browser test

REPO = "octo/widgets"
TIMINGS, CATCHES = "record/timings.json", "record/catches.json"
SECONDS = {"tests/a.py": 100.0, "tests/b.py": 90.0, "tests/c.py": 80.0, "tests/alone.py": 75.0,
           "tests/d.py": 70.0, "tests/e.py": 60.0, "tests/f.py": 40.0, "tests/g.py": 30.0,
           "tests/h.py": 20.0, "tests/i.py": 10.0}
SHARED = {"proof": "1" * 40, "failed": ["tests/a.py", "tests/b.py"]}
ALONE = {"proof": "2" * 40, "failed": ["tests/alone.py::Case.test_one", "tests/alone.py::Case.test_two"]}
BOT = {"user": {"login": "github-actions[bot]"}, "author_association": "NONE"}
OUTSIDER = {"user": {"login": "stranger"}, "author_association": "NONE"}


def git(root, *args):
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def snapshot(record, slug=REPO):
    tests = {"paths": ["tests/*.py"], "run": "test", "results": {"file": "r.json"}}
    if record:
        tests["record"] = {"timings": TIMINGS, "catches": CATCHES, "case_separator": "::"}
    return {"bindings": {"tracker": {"kind": "github", "repo_slug": slug}, "workflow": {"tests": tests}}}


class FileTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        git(self.root, "init", "-q")
        git(self.root, "config", "user.email", "t@example.test")
        git(self.root, "config", "user.name", "t")
        git(self.root, "config", "commit.gpgsign", "false")
        self.commit_record(SECONDS, [SHARED, ALONE])

    def commit_record(self, timings, faults):
        (self.root / "record").mkdir(exist_ok=True)
        (self.root / TIMINGS).write_text(json.dumps(timings), encoding="utf-8")
        (self.root / CATCHES).write_text(json.dumps(faults), encoding="utf-8")
        git(self.root, "add", "record")
        git(self.root, "commit", "-q", "-m", "record")
        self.commit = git(self.root, "rev-parse", "HEAD")

    def file(self, *extra, issues=(), projects=None):
        """Run `suite-upkeep file`; (exit code, stdout lines, the issues created)."""
        projects = projects or [("octo/widgets", snapshot(True))]
        entries = [{"project_id": name, "root": str(self.root)} for name, _ in projects]
        by_name = dict(projects)

        @contextlib.contextmanager
        def source(entry):
            yield verify_exec.Source(by_name[entry["project_id"]], self.root, self.commit, "main")

        out = io.StringIO()
        with mock.patch.object(suite_upkeep.agent_platform, "read_registry", return_value=entries), \
                mock.patch.object(suite_upkeep.verify_exec, "project_source", source), \
                mock.patch.object(suite_upkeep.forge_api, "api_get", return_value=None), \
                mock.patch.object(suite_upkeep.forge_api, "api_pages", return_value=[list(issues)]), \
                mock.patch.object(suite_upkeep.forge_api, "create_issue", return_value=77) as create, \
                contextlib.redirect_stdout(out):
            code = suite_upkeep.main(["file", "--host", "eleven-m5", *extra])
        return code, [json.loads(line) for line in out.getvalue().splitlines()], create.call_args_list

    def test_a_recorded_project_files_one_issue_naming_its_five_slowest_tests_with_no_alone_catch_and_an_empty_list_files_none(self):
        code, lines, created = self.file()
        self.assertEqual(code, 0)
        self.assertEqual(len(created), 1)
        (slug, title, body), _ = created[0]
        self.assertEqual(slug, REPO)
        self.assertEqual(body.splitlines()[0], suite_upkeep.MARKER)
        shown = [line for line in body.splitlines() if line.startswith("| tests/")]
        self.assertEqual(shown, ["| tests/a.py | 100.0 |", "| tests/b.py | 90.0 |", "| tests/c.py | 80.0 |",
                                 "| tests/d.py | 70.0 |", "| tests/e.py | 60.0 |"])
        self.assertIn("5 slowest", title)
        self.assertEqual([(line["repo"], line["action"], line["issue"]) for line in lines],
                         [(REPO, "filed", 77)])

        covered = [{"proof": f"{n:040x}", "failed": [name]} for n, name in enumerate(SECONDS, 1)]
        self.commit_record(SECONDS, covered)
        code, lines, created = self.file()
        self.assertEqual((code, created, [line["action"] for line in lines]), (0, [], ["empty"]))

        self.commit_record(SECONDS, [SHARED, ALONE])
        marked = {"number": 5, "body": f"{suite_upkeep.MARKER}\nlisted", **BOT}
        code, lines, created = self.file(issues=[marked])
        self.assertEqual((code, created, [(l["action"], l["issue"]) for l in lines]), (0, [], [("open", 5)]))
        code, _, created = self.file(issues=[{**marked, **OUTSIDER}])
        self.assertEqual(len(created), 1)

        code, lines, created = self.file("--report")
        self.assertEqual((created, lines[0]["action"], lines[0]["listed"]),
                         ([], "due", ["tests/a.py", "tests/b.py", "tests/c.py", "tests/d.py", "tests/e.py"]))

        code, lines, created = self.file(projects=[("octo/plain", snapshot(False, "octo/plain")),
                                                   ("octo/widgets", snapshot(True))], issues=[marked])
        self.assertEqual([(l["repo"], l["action"]) for l in lines],
                         [("octo/plain", "skipped"), (REPO, "open")])

    def test_a_record_of_another_shape_skips_its_project_and_the_next_project_is_still_read(self):
        for timings, faults in (([1.0], []), ({"tests/a.py": "slow"}, []), (SECONDS, {"proof": "1"}),
                                (SECONDS, [{"proof": "1" * 40, "failed": "tests/a.py"}])):
            with self.subTest(timings=timings, faults=faults):
                self.commit_record(timings, faults)
                code, lines, created = self.file(projects=[("octo/widgets", snapshot(True)),
                                                           ("octo/plain", snapshot(False, "octo/plain"))])
                self.assertEqual((code, created), (0, []))
                self.assertEqual([(line["repo"], line["action"]) for line in lines],
                                 [(REPO, "skipped"), ("octo/plain", "skipped")])


if __name__ == "__main__":
    unittest.main()
