"""fail-proof (issue 2139): prove that the tests a change adds or changes fail without the change.

A project that declares `bindings.workflow.tests` (`{paths, run, results}`) names the globs of its
test files, a command of `bindings.commands` that runs named tests, and where that run's result
is read: a repository-relative file or another command, whose stdout is the one common form

    {"tests": [{"name": str, "passed": bool, "seconds": number}]}

where a row may also carry `"ran": false`, written only when false, for a target in which no test ran,
and `"untouched": true`, written only when true, for a test the change neither adds nor edits; a row without it is one
the change adds or edits, so an adapter that cannot tell them apart keeps every stop

Every call prints one JSON object on one stdout line with a `verdict`. Exit 0 for `proved`,
`passing` and `unmeasured`, 1 for `error`, 2 for usage.

    fail-proof prove --repo-root <path> --integration-branch <name> (--head <sha> | --branch <name>)
                     --run-dir <path> [--documents <json>]

`--branch` names the local branch whose tip is the head: the engine's build steps pass it, since a head an agent
step reported is model text, which never rides this command's line.

1. With no `tests` member, `prove` prints `{"verdict": "unmeasured", "measured": false, "reason":
   "no tests declaration", "tests": [], "passing": []}`; with no changed test it says so the same way, and so it does
   when the run with the change exits 0 with an empty list of tests (the adapter selected no test case of the changed
   paths, a comment or an unused import in a test file): that is not a run that failed.
2. The paths changed between the merge base of the integration branch (`origin/<name>` when the
   remote-tracking ref exists, else the local branch) and `--head` are listed without rename
   detection and split by the `paths` globs, matched as the resolver matches every contract glob.
   A deleted path is never a test to run.
3. The work is in one detached throwaway checkout of the head, `<run-dir>/fail-proof/checkout-<head>`,
   made with `git worktree add`, so the project's own worktree is never touched. The checkout and its
   results file are removed on every exit of the call. A call that was killed cannot remove them, so every call
   starts by removing what a killed one left under `<run-dir>/fail-proof/`: each checkout directory and each
   registration that names a path there, with `git worktree remove --force --force` and the deletion of only that
   registration's administrative directory, never `git worktree prune`, which would take every registration whose
   directory is missing.
4. Run one is the declared command with its argv, then the base sha, then the changed test paths,
   its `cwd` moved from the project root onto the checkout, stdin closed, only the environment
   variable names its entry declares (and `PATH`, `HOME`, `LANG`, `TMPDIR`) passed through. It gives
   each test's `seconds` and whether it passes with the change. The non-test part is then removed with git alone:
   `git checkout <base> -- <path>` for a path the base had, `git rm` for a path the change added.
   Run two is the same command on a second, clean checkout of the head, so nothing run one built or edited reaches it.
5. A run whose results cannot be read as the common form (no file, no tests, a malformed entry, a duplicate name),
   whatever its exit status, a run that reports no tests but exits otherwise than 0, or whose run without the change
   does (the error names the test paths the run was given), a row
   marked `"ran": false` (the error names its target), a test that does not pass with the change, and a test of run
   one that run two does not report, are an `error`: a target in which no test ran is never read as failing without the
   change; a command that fails to start, or a run cut short, can never read as a proof. A results
   file is read and cleared only where no symbolic link lies on its path.
6. `--documents` is the answer of the implementer's `prove-answer` step (the engine's `documents` input): a JSON list of
   `{"test", "behaviour"}`, each naming a test that passes without the change and the existing behaviour it covers.
   It reaches the command on standard input (`stdin_args`), since it is model text. A malformed list is an `error`; an
   entry whose `test` or `behaviour` is blank documents nothing, so its test is still undocumented.
7. The verdict is `proved` when every test the change adds or edits fails without the change or is documented, else `passing` with the names
   of the tests that still pass, undocumented, in `passing` and, as `named`, the restated findings the engine's stop
   `test-passes` names. A documented test that passes without the change keeps `fails_without_change` false and
   carries the behaviour as `documents` on its row. `measured` is true for both. A row marked untouched never makes the
   verdict passing: it keeps `"untouched": true`, and when it passes without the change its name is in `warnings`, which
   every measured result carries (empty when none) and the engine stores with the step's result in the run record
   (issue 2251, ADR-delivery-039).
8. A measured result of a `--branch` call is kept for the checks run (issue 2140), through `suite_record.write_proof`, in
   `<git common dir>/agent-fail-proof/<escaped branch>.json` (the branch percent-encoded whole): `{verdict, head, tests}`
   with the 40-hex head and every test row, replaced whole by each measured proof of that branch. An `unmeasured`
   or `error` result leaves the file as it is, and a `--head` call writes none. A file that cannot be written is the `error` verdict.
"""

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
from pathlib import Path

from agent_tools.delivery import never_rise, stdin_args
from agent_tools.project_contract import resolve_project
from agent_tools.verification import suite_record

RUN_SECONDS = 1500
GIT_SECONDS = 120
KEPT_ENV = ("PATH", "HOME", "LANG", "TMPDIR")
MAX_FORM_BYTES = 4 * 1024 * 1024
CHUNK = 200
HEAD = re.compile(r"[0-9a-f]{40}")
NO_DECLARATION = "no tests declaration"
NO_CHANGED_TEST = "no changed test"


class ProofError(Exception):
    """A step that could not give a proof; its message is the reason."""


class NoTestsSelected(ProofError):
    """A run that exited 0 and reported an empty list of tests: it selected no test case of the paths it was given."""


def git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    env = {key: value for key, value in os.environ.items()
           if key not in never_rise.SELECTION_VARIABLES}
    try:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                              timeout=GIT_SECONDS, env=env, check=False)
    except (OSError, subprocess.SubprocessError) as error:
        raise ProofError(f"git {args[0]}: {error}") from None
    if check and done.returncode != 0:
        raise ProofError(f"git {args[0]}: {done.stderr.strip() or done.returncode}")
    return done


def tip_of(root: Path, branch: str) -> str:
    for ref in (f"refs/remotes/origin/{branch}", f"refs/heads/{branch}"):
        done = git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False)
        if done.returncode == 0 and HEAD.fullmatch(done.stdout.strip()):
            return done.stdout.strip()
    raise ProofError(f"the integration branch {branch!r} names no commit")


def local_tip(root: Path, branch: str) -> str:
    done = git(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}^{{commit}}", check=False)
    if done.returncode != 0 or not HEAD.fullmatch(done.stdout.strip()):
        raise ProofError(f"the branch {branch!r} names no commit")
    return done.stdout.strip()


def changed_paths(root: Path, base: str, head: str) -> list[tuple[str, str]]:
    """The (status letter, path) of each path changed from `base` to `head`, with no rename detection."""
    done = git(root, "--literal-pathspecs", "diff", "--name-status", "--no-renames", "-z", base, head)
    fields = done.stdout.split("\0")
    return [(fields[index][0], fields[index + 1]) for index in range(0, len(fields) - 1, 2)]


def add_checkout(root: Path, checkout: Path, head: str) -> None:
    git(root, "worktree", "add", "--detach", "--force", str(checkout), head)


def remove_checkout(root: Path, checkout: Path) -> None:
    git(root, "worktree", "remove", "--force", str(checkout), check=False)
    shutil.rmtree(checkout, ignore_errors=True)


def registered_under(root: Path, directory: Path) -> list[Path]:
    """The paths of the worktrees `root`'s repository registers under `directory`, missing ones too."""
    done = git(root, "worktree", "list", "--porcelain")
    paths = [Path(line[len("worktree "):]) for line in done.stdout.splitlines() if line.startswith("worktree ")]
    base = os.path.realpath(directory)
    return [path for path in paths if os.path.realpath(path).startswith(base + os.sep)]


def drop_registration(root: Path, checkout: Path) -> None:
    """Delete the administrative directory of the registration that names `checkout`, and no other."""
    common = Path(git(root, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip())
    for admin in (common / "worktrees").glob("*"):
        try:
            named = (admin / "gitdir").read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if os.path.realpath(Path(named).parent) == os.path.realpath(checkout):
            shutil.rmtree(admin, ignore_errors=True)


def clear_leftovers(root: Path, fail_proof_dir: Path) -> None:
    """Remove what a killed proof left under `fail_proof_dir`: its checkouts and the registrations that name them."""
    found = {os.path.realpath(path): path for path in fail_proof_dir.glob("checkout-*")}
    for path in registered_under(root, fail_proof_dir):
        found.setdefault(os.path.realpath(path), path)
    for path in found.values():
        git(root, "worktree", "remove", "--force", "--force", str(path), check=False)
        shutil.rmtree(path, ignore_errors=True)
        drop_registration(root, path)


def command_env(entry: dict) -> dict[str, str]:
    names = (*KEPT_ENV, *entry.get("env", ()))
    return {name: os.environ[name] for name in names if name in os.environ}


def run_command(checkout: Path, root: Path, entry: dict, extra: list[str],
                what: str) -> tuple[bytes, int]:
    """Run a contract command in the checkout; its stdout and exit status. The status is not judged here."""
    cwd = checkout / Path(entry["cwd"]).relative_to(root)
    try:
        done = subprocess.run([*entry["argv"], *extra], cwd=cwd, env=command_env(entry),
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=RUN_SECONDS,
                              check=False)
    except subprocess.TimeoutExpired:
        raise ProofError(f"{what} timed out after {RUN_SECONDS} s") from None
    except OSError as error:
        raise ProofError(f"{what} could not start: {error}") from None
    return done.stdout, done.returncode


def read_form(raw: bytes, what: str, exit_code: int, test_paths: list[str]) -> dict[str, dict]:
    """The tests of the common form by name; anything else is a `ProofError`. `test_paths` are the paths the run was
    given: an empty list of tests names them, and a row with `ran` false names its target."""
    try:
        form = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ProofError(f"{what} wrote no readable results (exit {exit_code})") from None
    tests = form.get("tests") if isinstance(form, dict) else None
    if not isinstance(tests, list) or not tests:
        reason = f"{what} reported no tests for {', '.join(test_paths)} (exit {exit_code})"
        raise NoTestsSelected(reason) if isinstance(tests, list) and exit_code == 0 else ProofError(reason)
    found: dict[str, dict] = {}
    for entry in tests:
        seconds = entry.get("seconds") if isinstance(entry, dict) else None
        if not (isinstance(entry, dict) and isinstance(entry.get("name"), str) and entry["name"]
                and isinstance(entry.get("passed"), bool)
                and isinstance(seconds, (int, float)) and not isinstance(seconds, bool)
                and math.isfinite(seconds) and seconds >= 0 and isinstance(entry.get("ran", True), bool)
                and isinstance(entry.get("untouched", False), bool)):
            raise ProofError(f"{what} reported a test that is not name, passed and seconds")
        if entry.get("ran", True) is False:
            raise ProofError(f"{what} ran no tests in {entry['name']} (exit {exit_code})")
        if entry["name"] in found:
            raise ProofError(f"{what} reported {entry['name']} twice")
        found[entry["name"]] = {"passed": entry["passed"], "seconds": seconds,
                                "untouched": entry.get("untouched", False)}
    return found


def results_file(checkout: Path, declared: dict, what: str) -> Path:
    """The declared results file in the checkout; a symbolic link anywhere on its path is a `ProofError`, so that neither
    the deletion nor the read leaves the checkout."""
    here = checkout
    for part in Path(declared["results"]["file"]).parts:
        here = here / part
        if here.is_symlink():
            raise ProofError(f"{what}'s results file {declared['results']['file']} goes through a symbolic link")
    return here


def results_of(checkout: Path, root: Path, snapshot: dict, declared: dict, what: str,
               exit_code: int, test_paths: list[str]) -> dict[str, dict]:
    commands = snapshot["bindings"]["commands"]
    results = declared["results"]
    if "command" in results:
        raw, code = run_command(checkout, root, commands[results["command"]], [],
                                f"{what}'s results command")
        return read_form(raw, f"{what}'s results command", code, test_paths)
    here = results_file(checkout, declared, what)
    try:
        if here.stat().st_size > MAX_FORM_BYTES:
            raise ProofError(f"{what}'s results file is over {MAX_FORM_BYTES // 1024 // 1024} MiB")
        raw = here.read_bytes()
    except OSError:
        raise ProofError(f"{what} wrote no results file {results['file']} (exit {exit_code})") from None
    return read_form(raw, f"{what}'s results file", exit_code, test_paths)


def clear_results_file(checkout: Path, declared: dict, what: str) -> None:
    """A results file an earlier run left must not be read as this run's."""
    if "file" in declared["results"]:
        results_file(checkout, declared, what).unlink(missing_ok=True)


def remove_change(checkout: Path, base: str, paths: list[tuple[str, str]]) -> None:
    """The non-test part of the change, taken out of the checkout with git alone."""
    restore = [path for status, path in paths if status != "A"]
    drop = [path for status, path in paths if status == "A"]
    for start in range(0, len(restore), CHUNK):
        git(checkout, "--literal-pathspecs", "checkout", base, "--", *restore[start:start + CHUNK])
    for start in range(0, len(drop), CHUNK):
        git(checkout, "--literal-pathspecs", "rm", "-q", "-f", "--", *drop[start:start + CHUNK])


def read_documents(raw: object) -> dict[str, str]:
    """The behaviour each documented test covers, by test name; a list that is not `{test, behaviour}` strings is a `ProofError`."""
    if not (isinstance(raw, list) and all(
            isinstance(one, dict) and set(one) == {"test", "behaviour"}
            and all(isinstance(one[key], str) for key in one) for one in raw)):
        raise ProofError("--documents is not a list of {test, behaviour} texts")
    return {one["test"]: one["behaviour"] for one in raw if one["test"].strip() and one["behaviour"].strip()}


def unmeasured(reason: str) -> dict:
    return {"verdict": "unmeasured", "measured": False, "reason": reason, "tests": [], "passing": []}


def proof_path(root: Path, branch: str) -> Path:
    """The hand-off file of a branch: `<git common dir>/agent-fail-proof/<escaped branch>.json`."""
    common = Path(git(root, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip())
    return common / "agent-fail-proof" / f"{urllib.parse.quote(branch, safe='')}.json"


def prove(repo_root: str, integration_branch: str, head: str | None, run_dir: str,
          branch: str | None = None, documents: object = None) -> dict:
    snapshot = resolve_project.resolve(repo_root)
    declared = snapshot["bindings"]["workflow"].get("tests")
    if declared is None:
        return unmeasured(NO_DECLARATION)
    root = Path(snapshot["project"]["root"])
    fail_proof_dir = Path(os.path.abspath(run_dir)) / "fail-proof"
    clear_leftovers(root, fail_proof_dir)
    keep_for = None
    if head is None:
        head = local_tip(root, branch or "")
        keep_for = branch
    base = git(root, "merge-base", tip_of(root, integration_branch), head).stdout.strip()
    changed = changed_paths(root, base, head)
    is_test = {path: resolve_project.any_path_matches([path], declared["paths"])
               for _status, path in changed}
    test_paths = sorted(path for status, path in changed if is_test[path] and status != "D")
    if not test_paths:
        return unmeasured(NO_CHANGED_TEST)
    non_test = [(status, path) for status, path in changed if not is_test[path]]
    documented = read_documents([] if documents is None else documents)
    entry = snapshot["bindings"]["commands"][declared["run"]]
    checkout = fail_proof_dir / f"checkout-{head}"
    fail_proof_dir.mkdir(parents=True, exist_ok=True)
    try:
        add_checkout(root, checkout, head)
        clear_results_file(checkout, declared, "the run with the change")
        _out, code = run_command(checkout, root, entry, [base, *test_paths],
                                 "the run with the change")
        try:
            with_change = results_of(checkout, root, snapshot, declared, "the run with the change", code, test_paths)
        except NoTestsSelected:
            return unmeasured(f"{NO_CHANGED_TEST} case: the run selected none of {', '.join(test_paths)}")
        failing = sorted(name for name, row in with_change.items() if not row["passed"])
        if failing:
            raise ProofError(f"{', '.join(failing)} does not pass with the change")
        # The run without the change starts from a clean checkout: what the first run built or edited must not reach it.
        remove_checkout(root, checkout)
        add_checkout(root, checkout, head)
        remove_change(checkout, base, non_test)
        clear_results_file(checkout, declared, "the run without the change")
        _out, code = run_command(checkout, root, entry, [base, *test_paths],
                                 "the run without the change")
        without = results_of(checkout, root, snapshot, declared, "the run without the change", code, test_paths)
        unreported = sorted(set(with_change) - set(without))
        if unreported:
            raise ProofError(f"the run without the change did not report {', '.join(unreported)}")
    finally:
        remove_checkout(root, checkout)
        try:
            fail_proof_dir.rmdir()
        except OSError:
            pass
    tests = [{"name": name, "passes_with_change": True,
              "fails_without_change": not without[name]["passed"],
              "seconds": row["seconds"]} for name, row in sorted(with_change.items())]
    for row in tests:
        if with_change[row["name"]]["untouched"]:
            row["untouched"] = True
        if not row["fails_without_change"] and row["name"] in documented:
            row["documents"] = documented[row["name"]]
    passing = [row["name"] for row in tests
               if not row["fails_without_change"] and "documents" not in row and "untouched" not in row]
    warnings = [row["name"] for row in tests if not row["fails_without_change"] and "untouched" in row]
    result = {"verdict": "passing" if passing else "proved", "measured": True, "reason": "",
              "tests": tests, "passing": passing, "warnings": warnings}
    if passing:
        result["named"] = [{"finding": name, "restates": "a test that passes without the change"} for name in passing]
    if keep_for is not None:
        try:
            suite_record.write_proof(proof_path(root, keep_for), head, result)
        except OSError as error:
            raise ProofError(f"the proof could not be kept for the checks run: {error}") from None
    return result


def json_list(text: str) -> object:
    try:
        return json.loads(text)
    except ValueError:
        raise argparse.ArgumentTypeError("not JSON") from None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fail-proof", description="Prove that a change's tests fail without the change.")
    commands = parser.add_subparsers(dest="command", required=True)
    sub = commands.add_parser("prove", help="prove the tests a head adds or changes")
    sub.add_argument("--repo-root", required=True)
    sub.add_argument("--integration-branch", required=True)
    which = sub.add_mutually_exclusive_group(required=True)
    which.add_argument("--head", type=lambda text: text if HEAD.fullmatch(text)
                       else parser.error("--head must be 40 lowercase hex"))
    which.add_argument("--branch")
    sub.add_argument("--documents", type=json_list)
    sub.add_argument("--run-dir", "--root-dir", dest="run_dir", required=True)  # `--root-dir`: the engine's `run.root_dir` input
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(stdin_args.expand(argv, parser))
    try:
        result = prove(args.repo_root, args.integration_branch, args.head, args.run_dir, args.branch,
                       args.documents)
    except resolve_project.ContractError as error:
        resolve_project.emit_json({"verdict": "error", "measured": False, "error": {
            "code": error.code, "repair_id": error.repair_id, "violations": error.violations}})
        return 1
    except ProofError as error:
        resolve_project.emit_json({"verdict": "error", "measured": False, "reason": str(error),
                                   "tests": [], "passing": []})
        return 1
    resolve_project.emit_json(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
