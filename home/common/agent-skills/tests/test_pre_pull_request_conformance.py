"""The `conformance` recipe runs the same argv as the CI Conformance step, and one run names every broken rule."""

from __future__ import annotations

import json
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

from .conformance_test_support import (
    REPO_ROOT,
    ReportAssertions,
    commit_all,
    fixture,
    make_root,
    run,
)

TIER = "integration"  # commits a real git repository and runs the conformance engine


def recipe_lines(name: str) -> list[str]:
    lines = (REPO_ROOT / "justfile").read_text("utf-8").splitlines()
    for index, line in enumerate(lines):
        if line.startswith(name + ":"):
            body: list[str] = []
            for follower in lines[index + 1:]:
                if not follower.startswith((" ", "\t")):
                    break
                body.append(follower.strip())
            return body
    raise AssertionError(f"the justfile has no {name} recipe")


def conformance_tail(command: str) -> list[str]:
    """The arguments `conformance` gets: after `--command conformance` in a `nix shell` line, after `exec conformance` in the recipe."""
    tokens = shlex.split(command)
    for marker in ("--command", "exec"):
        if marker in tokens and tokens[tokens.index(marker) + 1:][:1] == ["conformance"]:
            return tokens[tokens.index(marker) + 2:]
    raise AssertionError(f"neither --command nor exec is followed by conformance in: {command}")


def ci_run_line() -> str:
    lines = (REPO_ROOT / ".github/workflows/conformance.yaml").read_text("utf-8").splitlines()
    for index, line in enumerate(lines):
        if line.strip() == "- name: Run conformance":
            following = lines[index + 1].strip()
            return following.removeprefix("run: ")
    raise AssertionError("the CI workflow has no Run conformance step")

QUOTED_FLAKE = '{{quote(justfile_directory() + "#agent-platform")}}'


class PrePullRequestConformanceTest(ReportAssertions, unittest.TestCase):
    def test_the_conformance_command_fails_the_gating_rule_and_reports_the_size_in_one_run(self):
        with fixture() as tmp:
            root = make_root(tmp)
            (root / "big.py").write_text("x = 1\n" * 1501, "utf-8")
            (root / "tests").mkdir()
            (root / "tests/test_skipped.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n"
                "    @unittest.skip('x')\n    def test_a(self):\n"
                "        self.assertEqual(1, 1)\n", "utf-8")
            commit_all(root, "two broken rules")
            code, out, err = run(*conformance_tail(recipe_lines("conformance")[0]), cwd=root)
        self.assertEqual(code, 1, err)
        report = json.loads(out)
        check = next(c for c in report["checks"] if c["id"] == "verification.violations.never_rise")
        self.assertEqual(check["status"], "failed")
        self.assertEqual(check["reason_code"], "violation_count_rose")
        self.assertEqual(check["facts"]["rules"], ["B23"])
        self.assertEqual(check["facts"]["findings"], ["B17 big.py:1501 0->1501"])
        self.assert_validates(report)

    def test_the_recipe_runs_conformance_as_the_ci_workflow_does(self):
        lines = recipe_lines("conformance")
        ci = ci_run_line()
        self.assertEqual(len(lines), 1)
        self.assertEqual(ci.count(".#agent-platform"), 1)
        self.assertEqual(lines[0].count(QUOTED_FLAKE), 2)  # the noted build and the build it runs, both of the CI's flake attribute
        self.assertEqual(conformance_tail(lines[0]), conformance_tail(ci))
        self.assertEqual(conformance_tail(lines[0]), ["run", "--purpose", "ci", "--lint-times"])

    def test_a_checkout_path_with_an_apostrophe_still_reaches_nix_as_one_argument(self):
        with tempfile.TemporaryDirectory() as tmp:
            checkout = Path(tmp) / "Sam's Projects"
            checkout.mkdir()
            (checkout / "justfile").write_text((REPO_ROOT / "justfile").read_text("utf-8"), "utf-8")
            proc = subprocess.run(["just", "--dry-run", "conformance"], cwd=checkout, text=True,
                                  capture_output=True, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            rendered = proc.stderr
        flake = f"{checkout.resolve()}#agent-platform"
        built = rendered.split("--print-out-paths ", 1)[1].split(')" ||', 1)[0]
        noted = rendered.split("bound_doing build ", 1)[1].split(" -- nix build", 1)[0]
        self.assertEqual(shlex.split(built), [flake])
        self.assertEqual(shlex.split(noted), [flake])


if __name__ == "__main__":
    unittest.main()
