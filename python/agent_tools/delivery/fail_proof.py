"""fail-proof (issue 2139): prove that the tests a change adds or changes fail without the change.

A project that declares `bindings.workflow.tests` (`{paths, run, results}`) names the globs of its
test files, a command of `bindings.commands` that runs named tests, and where that run's result
is read: a repository-relative file or another command, whose stdout is the one common form

    {"tests": [{"name": str, "passed": bool, "seconds": number}]}

where a row may also carry `"ran": false`, written only when false, for a target in which no test ran, and then optionally `"reason"`, a
non-empty string saying why it ran none (the adapter's `AGENT_TOOLS_DOTNET` could not be built: issue 2526, or the skip reason a part's `suite-part: skipped` line gave: issue 2544), which the `reason` of an unmeasured result appends after the names (`no test ran in <names>: <reason>`),
and `"untouched": true`, written only when true, for a test the change neither adds nor edits; a row without it is one
the change adds or edits, so an adapter that cannot tell them apart keeps every stop;
a row may also carry `"text"`, a non-empty string (anything else is an `error`): the adapter's digest of the test's own
text, written only when it can tell. A result row keeps the `text` of the run with the change

Every call prints one JSON object on one stdout line with a `verdict`. Exit 0 for `proved`,
`passing` and `unmeasured`, 1 for `error`, 2 for usage, 75 for an `error` whose cause is that every build slot of
the host is held (item 3). An `error` result always carries `reason`, `tests`,
`passing` and `named` (`named` empty unless a sync conflict names its files, and then `files` and `tip`, the commit tried).
Every other verdict carries `named` too, empty when no test passes without the change, because the gate of `prove` reads it.

    fail-proof prove --repo-root <path> --integration-branch <name> (--head <sha> | --branch <name>)
                     --run-dir <path> [--documents <json>] [--accepted <json>]

`--branch` names the local branch whose tip is the head: the engine's build steps pass it, since a head an agent
step reported is model text, which never rides this command's line.

1. With no `tests` member, `prove` prints `{"verdict": "unmeasured", "measured": false, "reason":
   "no tests declaration", "tests": [], "passing": []}`; with no changed test it says so the same way, and so it does
   when the run with the change exits 0 with an empty list of tests (the adapter selected no test case of the changed
   paths, a comment or an unused import in a test file): that is not a run that failed.
2. The paths changed between the merge base of the integration branch (`origin/<name>` when the
   remote-tracking ref exists, else the local branch) and `--head` are listed without rename
   detection and split by the `paths` globs, matched as the resolver matches every contract glob.
   A deleted path is never a test to run, and neither is a path git's exact rename detection (similarity 100)
   finds renamed with no content change; a renamed file whose content also changed is one (issue 2340).
   A `--branch` call whose change holds a changed test first syncs the branch: with an `origin` remote it fetches the
   integration branch into `refs/remotes/origin/<name>`, and when the integration tip is not an ancestor of the branch
   tip it runs `git merge --no-ff --commit -m 'Merge <ref> into <branch>' <tip>` in the worktree the branch is checked out in, after
   refusing (an `error`) when an ignored local file lies at a path the tip adds or at a directory of one, which the merge would overwrite
   (`<ref>` is `origin/<name>` when that ref exists, else `<name>`). The merge base, the changed paths and the head are
   then read again from the merged tip (and from the fetched tip when nothing was merged), so the proof selects with the integration branch's code and measures only the
   branch's own tests. A branch that already holds the tip, a `--head` call, a change with no changed test and a stacked
   run (its `--run-dir` holds a `stack.json`: it takes in only its blocker's head until the blocker lands,
   ADR-delivery-040) are never merged; a stack record that cannot be read is an `error`. A merge that leaves unmerged
   paths is aborted and is the `error` verdict, before any checkout, with the conflicting `files`, `named` findings that
   restate each as a file that conflicts with `<ref>`, and a reason naming them; a branch checked out in no worktree, a
   merge already in progress there, a failed fetch and a merge that fails with no unmerged path (its merge state
   aborted), or whose abort fails (the merge is then still in progress), are each an `error` (issue 2262). After the sync the branch's records whose number the integration branch also uses are renumbered in the same worktree, one commit each (`branch_renumber`, issue 2733); a renumber it refuses, or a worktree it cannot renumber in, is an `error` naming the reason. The fetch is run once more after a pause when it lost a race for the
   tracking ref to another fetch of the repository or when the network failed it; a fetch that fails again is the `error`.
3. The work is in one detached throwaway checkout of the head, `<run-dir>/fail-proof/checkout-<head>`,
   made with `git worktree add`, so the proof's runs never touch the project's own worktree: only item 2's sync writes
   there, one merge commit (issue 2262). The checkout and its
   results file are removed on every exit of the call. A call that was killed cannot remove them, so every call
   starts by removing what a killed one left under `<run-dir>/fail-proof/`: each checkout directory and each
   registration that names a path there, with `git worktree remove --force --force` and the deletion of only that
   registration's administrative directory, never `git worktree prune`, which would take every registration whose
   directory is missing.
   The checkout runs are heavy, so a call with a tests declaration holds one of the host's build slots
   (`build_slot`, issue 2447, ADR-delivery-042) or uses the one its environment inherits, as a nested run inside the engine's heavy step does (the step holds a slot around its
   own process, not the whole walk), before it changes anything. A host that declares no `build_slots` has no bound. When every slot is held the call is not waited for: it
   prints the `fail-proof: no build slot of this host's N came free; nothing ran` line on stderr, the `error` result
   on stdout, clears no checkout, merges nothing, makes no checkout and exits 75.
4. Run one is the declared command with its argv, then the base sha, then the changed test paths,
   its `cwd` moved from the project root onto the checkout, stdin closed, only the environment
   variable names its entry declares (and `PATH`, `HOME`, `LANG`, `TMPDIR`) passed through. It gives
   each test's `seconds` and whether it passes with the change. The non-test part is then removed with git alone:
   `git checkout <base> -- <path>` for a path the base had, `git rm` for a path the change added.
   Run two is the same command on a second, clean checkout of the head, so nothing run one built or edited reaches it.
   Each run may take `FILE_SECONDS` per test path, at least `FLOOR_SECONDS`, and a set that needs more than
   `RUN_SECONDS` is an `error` naming its count before any sync or checkout (issue 2340).
5. A run whose results cannot be read as the common form (no file, no tests, a malformed entry, a duplicate name),
   whatever its exit status, a run that reports no tests but exits otherwise than 0, or whose run without the change
   does (the error names the test paths the run was given), a test that does not pass with the change, and a test of
   run one that run two does not report, are an `error`; a command that fails to start, or a run cut short, can never
   read as a proof. A row marked `"ran": false` in either run is no error and no verdict: it is unmeasured, never
   passing and never failing with the change, left out of `tests`, `passing` and every stop, listed in the result's
   `unmeasured` (written only when not empty) and named by `reason` (`no test ran in <names>`); a proof whose every row
   ran no test is `unmeasured` (issue 2262); the `error` of a test that fails with the change still lists such rows in
   `unmeasured`, and names the failing tests, sorted, in `failing`. A results
   file is read and cleared only where no symbolic link lies on its path.
6. `--documents` is the answer of the implementer's `prove-answer` step (the engine's `documents` input): a JSON list of
   `{"test", "behaviour"}` or `{"test", "behaviour", "text"}`, each naming a test that passes without the change and the
   existing behaviour it covers, with the `text` the row carried when it was documented.
   It reaches the command on standard input (`stdin_args`), since it is model text. A malformed list is an `error`; an
   entry whose `test` or `behaviour` is blank documents nothing, so its test is still undocumented.
7. A document applies to a row only when the names match and both carry an equal `text` or neither carries one; when
   only one carries a `text` it does not apply, so an edited documented test is named again.
   The verdict is `proved` when every test the change adds or edits fails without the change or is documented, else `passing` with the names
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
9. `--accepted` is the engine's `accepted` input (ADR-delivery-050): a JSON list of `{"test", "head"}`, each a test the lead
   accepted as failing with the change at `head`. It reaches the command on standard input (`stdin_args`), since it is
   model text. A malformed list is an `error`; an entry whose `test` is blank or whose `head` is not 40 lowercase hex
   accepts nothing. After the run with the change, a test that fails or ran nothing is kept when an entry names it, the
   entry's `head` is an ancestor of the proof's head, and `git diff --name-only --no-renames <head> <proof head>` changes
   none of the test's files: the proof's changed test paths its name starts with, or every one of them when none does
   (the test files that hold the accepted tests, not the code they exercise). A kept test is unmeasured like a row
   marked `"ran": false` (in no `tests`, `passing` or stop), is listed in `unmeasured` and in `accepted`, and `reason`
   names it as accepted at that head. Any other failing test is still the `error`. A proof whose every row is kept or ran
   nothing is `unmeasured` and makes no run without the change.
"""

import argparse
import fnmatch
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
import urllib.parse
from collections.abc import Sequence
from pathlib import Path, PurePosixPath

from agent_tools.delivery import branch_renumber, host_admission, issue_branch, never_rise, stacked_branch, stdin_args
from agent_tools.hosts import build_slot
from agent_tools.project_contract import resolve_project
from agent_tools.verification import suite_record

RUN_SECONDS = 1500  # the ceiling of one run, however many test paths it is given
FILE_SECONDS = 15
FLOOR_SECONDS = 300
DOTNET_BUILD_SECONDS = 1200  # added to a run that selects a `tests/test_*_on_dotnet*` path: its adapter builds the .NET tool inside the run (issue 2526)
DOTNET_TESTS = "tests/test_*_on_dotnet*"  # no suffix: this source names no language
GIT_SECONDS = 120
KEPT_ENV = ("PATH", "HOME", "LANG", "TMPDIR")
MAX_FORM_BYTES = 4 * 1024 * 1024
CHUNK = 200
HEAD = re.compile(r"[0-9a-f]{40}")
NO_DECLARATION = "no tests declaration"
NO_CHANGED_TEST = "no changed test"
NO_TEST_RAN = "no test ran in"
NO_BUILD_SLOT_EXIT = 75
NO_BUILD_SLOT = "fail-proof: no build slot of this host's {count} came free; nothing ran"


class ProofError(Exception):
    """A step that could not give a proof; its message is the reason. `unmeasured` names the rows of the run that ran no
    test, kept in the error result beside the genuine failure."""

    unmeasured: list[str] = []
    failing: list[str] = []


class NoTestsSelected(ProofError):
    """A run that exited 0 and reported an empty list of tests: it selected no test case of the paths it was given."""


def run_limit(count: int, paths: Sequence[str] = ()) -> int:
    """The seconds one run of `count` test paths may take: FILE_SECONDS each, never under FLOOR_SECONDS, and
    DOTNET_BUILD_SECONDS more when one of `paths` is a `_on_dotnet` test, whose build of the .NET tool counts against
    the run. A set that needs more than RUN_SECONDS is a ProofError naming its count."""
    needed = count * FILE_SECONDS
    if needed > RUN_SECONDS:
        raise ProofError(f"{count} test files to prove need {needed} s at {FILE_SECONDS} s each, over the "
                         f"{RUN_SECONDS} s ceiling (at most {RUN_SECONDS // FILE_SECONDS} files): split the change")
    builds = DOTNET_BUILD_SECONDS if any(fnmatch.fnmatchcase(path, DOTNET_TESTS) for path in paths) else 0
    return max(FLOOR_SECONDS, needed) + builds


def git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    """Run git; its output is read as bytes and decoded with `os.fsdecode`, never in text mode: text mode turns a
    carriage return into a line feed even in NUL-delimited output, so two paths that differ only by one of them would
    read as one, and `os.fsdecode` round-trips every path git can name."""
    env = {key: value for key, value in os.environ.items()
           if key not in never_rise.SELECTION_VARIABLES}
    try:
        raw = subprocess.run(["git", "-C", str(root), *args], capture_output=True,
                             timeout=GIT_SECONDS, env=env, check=False)
    except (OSError, subprocess.SubprocessError) as error:
        raise ProofError(f"git {args[0]}: {error}") from None
    done = subprocess.CompletedProcess(raw.args, raw.returncode, os.fsdecode(raw.stdout), os.fsdecode(raw.stderr))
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


class SyncConflict(ProofError):
    """The merge of the integration branch into a behind branch left unmerged paths; it is aborted."""

    def __init__(self, reason: str, files: list[str], ref: str, tip: str):
        super().__init__(reason)
        self.files, self.ref, self.tip = files, ref, tip


def worktree_of(root: Path, branch: str) -> Path | None:
    """The worktree the repository has `branch` checked out in, None when it is checked out in none."""
    here = None
    for line in git(root, "worktree", "list", "--porcelain").stdout.splitlines():
        if line.startswith("worktree "):
            here = Path(line[len("worktree "):])
        elif line == f"branch refs/heads/{branch}":
            return here
    return None


def fetch_integration(root: Path, integration_branch: str) -> None:
    """Fetch the integration branch into its remote-tracking ref, once more after a pause when the network failed it or
    when it lost a race for that ref to another fetch of the same repository (as `issue_branch.fetch_origin` does); a
    fetch that fails again is a `ProofError`."""
    args = ("fetch", "--quiet", "origin", f"+refs/heads/{integration_branch}:refs/remotes/origin/{integration_branch}")
    done = git(root, *args, check=False)
    if done.returncode != 0 and (issue_branch.network_failure(done.stderr) or issue_branch.lost_race(done.stderr)):
        time.sleep(issue_branch.FETCH_RETRY_PAUSE)
        done = git(root, *args, check=False)
    if done.returncode != 0:
        raise ProofError(f"git fetch: {done.stderr.strip() or done.returncode}")


def same_name(left: str, right: str) -> bool:
    """Whether two path components are one name where the filesystem ignores case and Unicode normalization (APFS
    does both, and git's `core.precomposeunicode` hides the second): equal once normalized (NFC) and case-folded."""
    return unicodedata.normalize("NFC", left).casefold() == unicodedata.normalize("NFC", right).casefold()


def disk_spellings(worktree: Path, name: str, listed: dict[str, list[str]]) -> list[str]:
    """The paths under `worktree` whose components are the same names as those of `name` (`same_name`): where git
    ignores case the file a path names may be spelt otherwise on disk, and `ls-files` matches the spelling exactly.
    Only a real directory is entered; `listed` caches each directory's entries."""
    found = [""]
    for part in PurePosixPath(name).parts:
        stepped = []
        for prefix in found:
            if prefix and (worktree / prefix).is_symlink():
                continue
            if prefix not in listed:
                try:
                    listed[prefix] = os.listdir(worktree / prefix)
                except OSError:
                    listed[prefix] = []
            stepped.extend(f"{prefix}/{entry}" if prefix else entry
                           for entry in listed[prefix] if same_name(entry, part))
        found = stepped
    return found


def ignored_at_added_paths(worktree: Path, tip: str) -> list[str]:
    """The ignored local files of `worktree` at a path `tip` adds since the merge base: the merge (whose strategy
    overwrites an ignored file whatever `--no-overwrite-ignore` says) would destroy them. A file that lies where a
    leading directory of an added path must be is one too: the merge deletes it to make room for the directory."""
    base = git(worktree, "merge-base", "HEAD", tip).stdout.strip()
    added = [name for name in git(worktree, "--literal-pathspecs", "diff", "--name-only", "--no-renames",
                                  "--diff-filter=A", "-z", base, tip).stdout.split("\0") if name]
    parents = {str(parent) for name in added for parent in PurePosixPath(name).parents if str(parent) != "."}
    if git(worktree, "config", "--type=bool", "core.ignorecase", check=False).stdout.strip() == "true":
        spellings: dict[str, list[str]] = {}
        added = [spelling for name in added for spelling in (name, *disk_spellings(worktree, name, spellings))]
        parents = {spelling for name in parents for spelling in (name, *disk_spellings(worktree, name, spellings))}
    added = sorted({*added, *(parent for parent in parents
                              if (worktree / parent).is_symlink()
                              or (os.path.lexists(worktree / parent) and not (worktree / parent).is_dir()))})
    found: list[str] = []
    for start in range(0, len(added), CHUNK):
        listed = git(worktree, "--literal-pathspecs", "ls-files", "-z", "--others", "--ignored", "--exclude-standard",
                     "--", *added[start:start + CHUNK]).stdout
        found.extend(name for name in listed.split("\0") if name)
    return found


def sync_branch(root: Path, branch: str, integration_branch: str) -> str | None:
    """Merge the integration branch into `branch` where it is checked out when its tip is not already in `branch`: the
    new head, or None when nothing was merged. A merge that leaves unmerged paths is aborted and is a `SyncConflict`."""
    if "origin" in git(root, "remote").stdout.split():
        fetch_integration(root, integration_branch)
    tip = tip_of(root, integration_branch)
    contained = git(root, "merge-base", "--is-ancestor", tip, f"refs/heads/{branch}", check=False)
    if contained.returncode == 0:
        return None
    if contained.returncode != 1:
        raise ProofError(f"git merge-base: {contained.stderr.strip() or contained.returncode}")
    remote = git(root, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{integration_branch}",
                 check=False).returncode == 0
    ref = f"origin/{integration_branch}" if remote else integration_branch
    worktree = worktree_of(root, branch)
    if worktree is None:
        raise ProofError(f"the branch {branch} is behind {ref} and is checked out in no worktree to merge it in")
    if git(worktree, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode == 0:
        raise ProofError(f"a merge is already in progress in {worktree}: conclude or abort it first")
    overwritten = ignored_at_added_paths(worktree, tip)
    if overwritten:
        raise ProofError(f"merging {ref} into {branch} would overwrite the ignored local file "
                         f"{', '.join(overwritten)} in {worktree}: move it away first")
    # `--commit` so a `branch.<name>.mergeOptions` of `--no-commit` cannot leave the tip unchanged.
    merged = git(worktree, "merge", "--no-ff", "--commit", "-m", f"Merge {ref} into {branch}", tip, check=False)
    if merged.returncode == 0:
        head = local_tip(root, branch)
        if git(root, "merge-base", "--is-ancestor", tip, head, check=False).returncode != 0:
            raise ProofError(f"git merge of {ref} into {branch} left the branch without {ref}'s tip")
        return head
    unmerged = git(worktree, "diff", "--name-only", "-z", "--diff-filter=U", check=False).stdout
    files = [name for name in unmerged.split("\0") if name]
    if git(worktree, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode == 0:
        aborted = git(worktree, "merge", "--abort", check=False)
        if aborted.returncode != 0:
            raise ProofError(f"git merge --abort failed in {worktree}, so its merge of {ref} is still in progress: "
                             f"abort it first ({aborted.stderr.strip() or aborted.returncode})")
    if files:
        raise SyncConflict(f"the branch {branch} conflicts with {ref} in {', '.join(files)}: merge {ref} into it in "
                           f"{worktree}, resolve those files, commit and continue", files, ref, tip)
    raise ProofError(f"git merge: {merged.stderr.strip() or merged.stdout.strip() or merged.returncode}")


def renumbered_head(root: Path, branch: str, integration_branch: str, head: str) -> str:
    """`head` after the branch's records whose number the integration branch also uses are renumbered in the worktree
    `branch` is checked out in: the last renumber commit, `head` itself when none or when the branch has no worktree."""
    worktree = worktree_of(root, branch)
    if worktree is None:
        return head
    try:
        moves = branch_renumber.renumber_taken(str(worktree), tip_of(root, integration_branch))
    except branch_renumber.Refused as refused:
        raise ProofError(refused.detail) from None
    return moves[-1]["commit"] if moves else head


def changed_paths(root: Path, base: str, head: str) -> list[tuple[str, str]]:
    """The (status letter, path) of each path changed from `base` to `head`, with no rename detection."""
    done = git(root, "--literal-pathspecs", "diff", "--name-status", "--no-renames", "-z", base, head)
    fields = done.stdout.split("\0")
    return [(fields[index][0], fields[index + 1]) for index in range(0, len(fields) - 1, 2)]


def pure_renames(root: Path, base: str, head: str) -> set[str]:
    """The new paths of the files renamed from `base` to `head` with no content change."""
    done = git(root, "--literal-pathspecs", "diff", "--name-only", "-z", "--find-renames=100%",
               "--diff-filter=R", base, head)
    return {name for name in done.stdout.split("\0") if name}


def select_tests(root: Path, base: str, head: str, globs: list[str]
                 ) -> tuple[list[tuple[str, str]], dict[str, bool], list[str]]:
    """(changed paths, whether each is a test, the test paths to run): a deleted or purely renamed path is not run."""
    changed = changed_paths(root, base, head)
    is_test = {path: resolve_project.any_path_matches([path], globs) for _status, path in changed}
    renamed = pure_renames(root, base, head)
    return changed, is_test, sorted(path for status, path in changed
                                    if is_test[path] and status != "D" and path not in renamed)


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
    # The build slot the call holds rides along with its descriptor (`run_command` passes it), so a verify run the adapter starts takes no second one (ADR-delivery-042).
    names = (*KEPT_ENV, build_slot.ENV, build_slot.DIR_ENV, *entry.get("env", ()))
    return {name: os.environ[name] for name in names if name in os.environ}


def run_command(checkout: Path, root: Path, entry: dict, extra: list[str],
                what: str, seconds: int = RUN_SECONDS) -> tuple[bytes, int]:
    """Run a contract command in the checkout; its stdout and exit status. The status is not judged here."""
    cwd = checkout / Path(entry["cwd"]).relative_to(root)
    try:
        done = subprocess.run([*entry["argv"], *extra], cwd=cwd, env=command_env(entry),
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=seconds,
                              check=False, pass_fds=build_slot.fds())
    except subprocess.TimeoutExpired:
        raise ProofError(f"{what} timed out after {seconds} s") from None
    except OSError as error:
        raise ProofError(f"{what} could not start: {error}") from None
    return done.stdout, done.returncode


def read_form(raw: bytes, what: str, exit_code: int, test_paths: list[str]) -> dict[str, dict]:
    """The tests of the common form by name; anything else is a `ProofError`. `test_paths` are the paths the run was
    given: an empty list of tests names them. A row keeps its `ran`, false for a target in which no test ran."""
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
                and isinstance(entry.get("untouched", False), bool)
                and ("text" not in entry or isinstance(entry["text"], str) and entry["text"].strip())
                and ("reason" not in entry or isinstance(entry["reason"], str) and entry["reason"].strip())):
            raise ProofError(f"{what} reported a test that is not name, passed and seconds")
        if entry["name"] in found:
            raise ProofError(f"{what} reported {entry['name']} twice")
        found[entry["name"]] = {"passed": entry["passed"], "seconds": seconds, "ran": entry.get("ran", True),
                                "untouched": entry.get("untouched", False), "text": entry.get("text"),
                                "reason": entry.get("reason")}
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


def read_documents(raw: object) -> dict[str, tuple[str, str | None]]:
    """The behaviour and the text each documented test covers, by test name (the text None when the entry names none); a
    list that is not `{test, behaviour}` or `{test, behaviour, text}` strings is a `ProofError`."""
    if not (isinstance(raw, list) and all(
            isinstance(one, dict) and set(one) in ({"test", "behaviour"}, {"test", "behaviour", "text"})
            and all(isinstance(one[key], str) for key in one) for one in raw)):
        raise ProofError("--documents is not a list of {test, behaviour} or {test, behaviour, text} texts")
    return {one["test"]: (one["behaviour"], one.get("text")) for one in raw
            if one["test"].strip() and one["behaviour"].strip()}


def read_accepted(raw: object) -> list[tuple[str, str]]:
    """The (test, head) of each acceptance that can accept: a list that is not `{test, head}` strings is a `ProofError`; an
    entry with a blank test or a head that is not 40-hex accepts nothing."""
    if not (isinstance(raw, list) and all(
            isinstance(one, dict) and set(one) == {"test", "head"} and all(isinstance(one[key], str) for key in one)
            for one in raw)):
        raise ProofError("--accepted is not a list of {test, head} texts")
    return [(one["test"], one["head"]) for one in raw if one["test"].strip() and HEAD.fullmatch(one["head"])]


def kept_accepted(root: Path, accepted: list[tuple[str, str]], names: list[str], head: str,
                  test_paths: list[str]) -> dict[str, str]:
    """The head each of `names` is accepted at: an entry names it, the entry's head is an ancestor of `head`, and no
    file of the test changed from that head to `head` (ADR-delivery-050; `test_paths` are the proof's changed tests)."""
    changed_since: dict[str, set[str] | None] = {}
    kept: dict[str, str] = {}
    for name in names:
        files = {path for path in test_paths if name.startswith(path)} or set(test_paths)
        for test, since in accepted:
            if test != name:
                continue
            if since not in changed_since:
                ancestor = git(root, "merge-base", "--is-ancestor", since, head, check=False).returncode == 0
                changed_since[since] = {path for _status, path in changed_paths(root, since, head)} if ancestor else None
            if changed_since[since] is not None and not changed_since[since] & files:
                kept[name] = since
                break
    return kept


def accepted_reason(kept: dict[str, str]) -> str:
    return "; ".join(f"{', '.join(sorted(name for name in kept if kept[name] == since))} accepted at {since}"
                     for since in sorted(set(kept.values())))


def unmeasured_result(idle: list[str], kept: dict[str, str], with_change: dict[str, dict],
                      without: dict[str, dict]) -> dict:
    """The `unmeasured` verdict of a proof whose every row ran no test or was accepted."""
    reason = "; ".join(part for part in (no_test_ran(idle, with_change, without) if idle else "",
                                         accepted_reason(kept)) if part)
    return {**unmeasured(reason), "unmeasured": sorted({*idle, *kept}), **({"accepted": sorted(kept)} if kept else {})}


def no_test_ran(names: list[str], *runs: dict[str, dict]) -> str:
    """`no test ran in <names>`, with `: <reason>` for the reasons the rows of `names` in `runs` carry (issue 2526)."""
    why = sorted({row["reason"] for run in runs for name in names if (row := run.get(name)) and row["reason"]})
    return f"{NO_TEST_RAN} {', '.join(names)}" + (f": {'; '.join(why)}" if why else "")


def unmeasured(reason: str) -> dict:
    return {"verdict": "unmeasured", "measured": False, "reason": reason, "tests": [], "passing": [], "named": []}


def proof_path(root: Path, branch: str) -> Path:
    """The hand-off file of a branch: `<git common dir>/agent-fail-proof/<escaped branch>.json`."""
    common = Path(git(root, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip())
    return common / "agent-fail-proof" / f"{urllib.parse.quote(branch, safe='')}.json"


def prove(repo_root: str, integration_branch: str, head: str | None, run_dir: str,
          branch: str | None = None, documents: object = None, accepted: object = None) -> dict:
    snapshot = resolve_project.resolve(repo_root)
    if snapshot["bindings"]["workflow"].get("tests") is None:
        return unmeasured(NO_DECLARATION)
    # The call is heavy: it holds one of the host's build slots, or uses the inherited one, and is refused with
    # `NoBuildSlot`, not waited for, when every slot is held. That comes before its first change: the clearing of
    # another call's checkouts and the merge of the integration branch (ADR-delivery-042).
    with build_slot.hold(build_slot.declared(), on_wait=lambda: None, on_waited=lambda: None, wait_limit=0):
        return _prove(snapshot, integration_branch, head, run_dir, branch, documents, accepted)


def _prove(snapshot: dict, integration_branch: str, head: str | None, run_dir: str,
           branch: str | None, documents: object, accepted: object) -> dict:
    declared = snapshot["bindings"]["workflow"]["tests"]
    root = Path(snapshot["project"]["root"])
    fail_proof_dir = Path(os.path.abspath(run_dir)) / "fail-proof"
    clear_leftovers(root, fail_proof_dir)
    keep_for = None
    if head is None:
        head = local_tip(root, branch or "")
        keep_for = branch
    base = git(root, "merge-base", tip_of(root, integration_branch), head).stdout.strip()
    changed, is_test, test_paths = select_tests(root, base, head, declared["paths"])
    if not test_paths:
        return unmeasured(NO_CHANGED_TEST)
    limit = run_limit(len(test_paths), test_paths)
    if keep_for is not None:
        try:
            stacked = stacked_branch.read(Path(run_dir))
        except stacked_branch.StackError as error:
            raise ProofError(str(error)) from None
        synced = None if stacked is not None else sync_branch(root, keep_for, integration_branch)
        if stacked is None:  # the fetch may have moved the integration tip even where nothing was merged
            head = renumbered_head(root, keep_for, integration_branch, synced or head)
            base = git(root, "merge-base", tip_of(root, integration_branch), head).stdout.strip()
            changed, is_test, test_paths = select_tests(root, base, head, declared["paths"])
            if not test_paths:
                return unmeasured(NO_CHANGED_TEST)
            limit = run_limit(len(test_paths), test_paths)
    non_test = [(status, path) for status, path in changed if not is_test[path]]
    documented = read_documents([] if documents is None else documents)
    acceptances = read_accepted([] if accepted is None else accepted)
    entry = snapshot["bindings"]["commands"][declared["run"]]
    checkout = fail_proof_dir / f"checkout-{head}"
    fail_proof_dir.mkdir(parents=True, exist_ok=True)
    try:
        add_checkout(root, checkout, head)
        clear_results_file(checkout, declared, "the run with the change")
        _out, code = run_command(checkout, root, entry, [base, *test_paths],
                                 "the run with the change", seconds=limit)
        try:
            with_change = results_of(checkout, root, snapshot, declared, "the run with the change", code, test_paths)
        except NoTestsSelected:
            return unmeasured(f"{NO_CHANGED_TEST} case: the run selected none of {', '.join(test_paths)}")
        failing = sorted(name for name, row in with_change.items() if row["ran"] and not row["passed"])
        idle = sorted(name for name, row in with_change.items() if not row["ran"])
        kept = kept_accepted(root, acceptances, sorted({*failing, *idle}), head, test_paths) if acceptances else {}
        failing = [name for name in failing if name not in kept]
        idle = [name for name in idle if name not in kept]
        if failing:
            reason = f"{', '.join(failing)} does not pass with the change"
            error = ProofError(f"{reason}; {no_test_ran(idle, with_change)}" if idle else reason)
            error.unmeasured, error.failing = idle, failing
            raise error
        with_change = {name: row for name, row in with_change.items() if name not in kept}
        if kept and not any(row["ran"] for row in with_change.values()):
            return unmeasured_result(idle, kept, with_change, {})
        # The run without the change starts from a clean checkout: what the first run built or edited must not reach it.
        remove_checkout(root, checkout)
        add_checkout(root, checkout, head)
        remove_change(checkout, base, non_test)
        clear_results_file(checkout, declared, "the run without the change")
        _out, code = run_command(checkout, root, entry, [base, *test_paths],
                                 "the run without the change", seconds=limit)
        without = results_of(checkout, root, snapshot, declared, "the run without the change", code, test_paths)
        unreported = sorted(set(with_change) - set(without))
        if unreported:
            raise ProofError(f"the run without the change did not report {', '.join(unreported)}")
        ran_nothing = sorted(name for name, row in with_change.items()
                             if not row["ran"] or not without[name]["ran"])
    finally:
        remove_checkout(root, checkout)
        try:
            fail_proof_dir.rmdir()
        except OSError:
            pass
    tests = [{"name": name, "passes_with_change": True,
              "fails_without_change": not without[name]["passed"],
              "seconds": row["seconds"],
              **({} if row["text"] is None else {"text": row["text"]})}
             for name, row in sorted(with_change.items()) if name not in ran_nothing]
    if len(ran_nothing) == len(with_change):
        return unmeasured_result(ran_nothing, kept, with_change, without)
    for row in tests:
        name = row["name"]
        if with_change[name]["untouched"]:
            row["untouched"] = True
        if not row["fails_without_change"] and name in documented \
                and documented[name][1] == with_change[name]["text"]:
            row["documents"] = documented[name][0]
    passing = [row["name"] for row in tests
               if not row["fails_without_change"] and "documents" not in row and "untouched" not in row]
    warnings = [row["name"] for row in tests if not row["fails_without_change"] and "untouched" in row]
    result = {"verdict": "passing" if passing else "proved", "measured": True, "reason": "",
              "tests": tests, "passing": passing, "warnings": warnings, "named": []}
    if passing:
        result["named"] = [{"finding": name, "restates": "a test that passes without the change"} for name in passing]
    if ran_nothing or kept:
        left = unmeasured_result(ran_nothing, kept, with_change, without)
        result.update({key: left[key] for key in ("unmeasured", "reason", "accepted") if key in left})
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
    sub.add_argument("--accepted", type=json_list)
    sub.add_argument("--run-dir", "--root-dir", dest="run_dir", required=True)  # `--root-dir`: the engine's `run.root_dir` input
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(stdin_args.expand(argv, parser))
    try:
        result = prove(args.repo_root, args.integration_branch, args.head, args.run_dir, args.branch,
                       args.documents, args.accepted)
    except resolve_project.ContractError as error:
        resolve_project.emit_json({"verdict": "error", "measured": False, "reason": str(error),
                                   "tests": [], "passing": [], "named": [], "error": {
                                       "code": error.code, "repair_id": error.repair_id,
                                       "violations": error.violations}})
        return 1
    except SyncConflict as error:
        resolve_project.emit_json({"verdict": "error", "measured": False, "reason": str(error),
                                   "tests": [], "passing": [], "files": error.files, "tip": error.tip,
                                   "named": [{"finding": name, "restates": f"a file that conflicts with {error.ref}"}
                                             for name in error.files]})
        return 1
    except build_slot.NoBuildSlot as error:
        line = NO_BUILD_SLOT.format(count=error.count)
        print(line, file=sys.stderr)
        resolve_project.emit_json({"verdict": "error", "measured": False, "reason": line,
                                   "tests": [], "passing": [], "named": []})
        return NO_BUILD_SLOT_EXIT
    except (host_admission.DeclarationError, OSError) as error:  # the host declaration or the slot directory is unusable
        resolve_project.emit_json({"verdict": "error", "measured": False,
                                   "reason": f"the host's build slots cannot be used: {error}",
                                   "tests": [], "passing": [], "named": []})
        return 1
    except ProofError as error:
        resolve_project.emit_json({"verdict": "error", "measured": False, "reason": str(error),
                                   "tests": [], "passing": [], "named": [],
                                   **({"unmeasured": error.unmeasured} if error.unmeasured else {}),
                                   **({"failing": error.failing} if error.failing else {})})
        return 1
    resolve_project.emit_json(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
