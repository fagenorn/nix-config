"""Run the agent workflow suite's members a branch touches, or the whole suite after a build when a build input changed (ADR-delivery-012).

Usage: `python -m agent_tools.delivery.touched_tests --base REF [--root DIR]
[--source-root DIR]... [--pair SOURCE=TEST]... [--cover SOURCE_GLOB=MEMBER_GLOB]...
[--cover-table PATH] [--new-test-judges PATH] [--suite-file PATH] [--recipes PATH]... [--rows PATH]... [--build-when GLOB]... [--online-only GLOB]... [--online-only-file PATH]... [--build-command CMD] [--env-from MEMBER=CMD]... [--results PATH]
[--env-after-build NAME=CMD]... [--member-env GLOB=NAME=CMD]... [--dotnet-tests [--dotnet-input SOURCE_GLOB=TEST_PROJECT]...]`

A project's `test-touched` recipe runs this module (it has no command-table row, after
`agent_tools.delivery.verification_command`). It reads no project policy: the base, the
source roots, the pairs, the covers, the globs and the build command are all flags. The members
are those of the `agent-workflow-tests` recipe in `<root>/<suite file>` (`--suite-file`, default
`justfile`), read with
`agent_tools.delivery.suite_runner.suite_members`: a path, a pattern or a `!` exception per
entry (`agent_tools.delivery.suite_patterns`), expanded against the files of `<root>`, or of the
tree being compared, so a new test file the pattern names is a member with no edit to the recipe. The changed paths are the lines of
`git diff --no-renames --name-only <base>...HEAD`, read from `<root>`.

Selection rules, in member order, then the pair tests in flag order, with no duplicates.
Apart from the pairs, only members are selected, so a nightly or unregistered test never is.

- touched: a changed path that is a member.
- named: for a changed `<dir>/<stem>.py` whose name does not start with `test_`, every member
  named `test_<stem>.py` or starting with `test_<stem>_`.
- importer: for a changed `.py` under a source root, the module is its path relative to the
  root with `/` turned into `.` and `.py` (or `/__init__.py`) dropped. A member is selected
  when its parsed source holds `import M`, `from M import ...` or `from P import name` where
  `P.name` is `M`. Submodules of `M`, a textual prefix, and a mention in a comment or a
  string do not count. A member that does not parse is skipped.
- path: a member whose text holds the changed path, or a member in the same directory whose
  text holds the changed path's file name.
- cover: a member matching one of a `--cover` value's member globs, when a changed path
  matches its source glob (`fnmatch`, so `*` also matches `/`). A cover never selects a
  non-member.
- cover table: see below.
- pair: for a changed `--pair` source, each of its tests, even when it is not a member.

Cover table: `--cover-table PATH` reads a JSON table (relative to the working directory) of
`{"steps": {NAME: {"sources": [GLOB, ...], "members": [GLOB, ...]}, ...},
"catch_all": {"sources": [GLOB, ...], "members": [GLOB, ...]}}`, every list non-empty, and no other
key. Each changed path is resolved on its own: a path matching a source glob (`fnmatch`) of one or
more steps selects the members matching those steps' member globs (the union when several match);
a path matching no step but a `catch_all` source glob selects the members matching the catch-all's
member globs; any other path gets nothing from the table. Like a cover, the table never selects a
non-member. A missing file, JSON that does not parse or a table of another shape is a usage error
(exit 2), as is a bad `--cover`. The selection file's `rules` gains `cover_table`, the parsed table,
only when the flag is given, and `compare` replays it (`rules.get`, so a record without it replays
with no table).

New test judges: `--new-test-judges PATH` reads the JSON list `agent_tools.delivery.new_test_judges` parses (a missing
file, JSON that does not parse or a list that is not non-empty strings is a usage error, exit 2). When
`git diff --no-renames --diff-filter=A <base>...HEAD` adds a test file (a `.py` path that is a member or is named
`test_*.py`), every listed judge that is a member is selected, so a new test file with no tier line or no timing
row fails there; a branch that adds none selects none. The selection file's `rules` gains `new_test_judges`, the
parsed list, only when the flag is given, and `compare` replays it (`rules.get`, so a record without it replays with
no judges).

Full rule: `full_because` is every changed path, in diff order, matching a `--build-when` glob
(`fnmatch`, so `*` also matches `/`), and the selection is full when it is not empty (a
table's `whole_because` also makes it full, without a build). A full selection with a
`full_because` builds first, after `test-touched: building with <command>: <path> changed` on
stderr (a non-zero build exit is the result with no suite run), then runs every member, then
the pair tests of changed pair sources that are not members. With no match no build runs and
the selection is the rules above. `--build-when` without `--build-command` is a usage error
(exit 2), as is a `--pair` or `--cover` value with no `=` or an empty side.

Online-only members: `--online-only GLOB` (`fnmatch`, repeatable) and the entries of each `--online-only-file PATH`
(repeatable; a JSON list of globs read by `local_suite.load_online_only`, `PATH` resolved against the root, a
usage error (exit 2) naming the option and path for a file that is missing or not one; the recipe passes `python/agent_tools/delivery/online_only.json`) name suite
members that run only within a time budget (the rest runs in the full suite, `just test`, and CI's `Agent Workflow Tests`). A
selected online-only member runs when the change edits it (a changed path that is a suite member, or a member a retry
carries in `VERIFIED_TREE_MEMBERS`), its seconds counting first against `ONLINE_ONLY_BUDGET_SECONDS`; the other selected
online-only members are taken fastest first (ties by path) while the total stays within the budget, from the
timings in `--timings PATH` (default `suite_runner.TIMINGS_FILE`, read by `suite_runner.load_timings`; `PATH` resolved against the
root, a usage error, exit 2, when it is missing or not a JSON object); a member with no row counts 0 s. A full selection (a build
input or the whole tier) keeps leaving every online-only member out but the ones the change edits. The budget is applied once, after every
merge, a retry's too, and the selection file's `selected` lists what runs. `rules` does not carry the globs: `compare` keeps
an online-only member in what each side picks, because the landing freshness decision needs the combination of a
branch and a moved base that meet only in that member to be seen as overlapping (CI runs it).

Table scope: `--recipes PATH` names a justfile and `--rows PATH` a Nix file holding a
`commands = { "name" = "module"; ... };` table; a changed one is compared at the merge base and
at HEAD (`git show`), and its path then leaves the touched, path and `--build-when` rules.
What it changes is the recipes (a recipe of one name defined per platform is one) or rows whose
text differs, added or removed ones included. They select the members that use them: a member
whose text holds the name as a whole word (not inside a longer `-`/`_` word), or one named
`test_<name with _>.py` or starting `test_<name with _>_`. A changed recipe also selects the members that use a caller of
it, found through the justfile's call graph taken to its closure: a recipe calls another when its
header after the colon names it, when a body line (backslash continuations joined) runs `just` or
`just_executable()` and names it, or when it uses a variable whose value, through the variables
that value names, runs just and names it; a blank line before an indented line stays in the
body, and the graph is the union of both revisions, so a renamed or removed recipe still reaches the callers
that name it; a variable that adds a runner variable to a value naming no recipe (another variable, a function
call) may call any recipe, so a change reaching one of its users selects the whole tier. `matched` states each caller as `<path>: <caller>
(calls <changed>)`. A recipe added or removed, or a row added, removed or changed in its value,
also selects the members whose text holds the table's path, the readers of the table. The
suite recipe is the exception: a member added to its list (the others unmoved) selects only the
added members. The whole tier is selected, as `whole_because` with the reason, when a justfile
line outside any recipe changes (a variable, an import or a setting), the suite recipe's header
or runner line changes or a member leaves or moves, a Nix line outside the commands table
changes, the table is missing at either revision, or the file was added or deleted. A change
that only moves comments or blank lines leaves the file to the ordinary rules. A whole-tier
selection from a table builds only when a `--build-when` glob matches a changed path outside a
narrowed table: a recipe or row change alone never builds, because `just conformance` builds the
platform package. The selection file gains `matched` (`<path>: <name>` per recipe or row, and
`<path>: agent-workflow-tests (adds <members>)`) and `whole_because` when they are not empty,
and stderr names them as `test-touched: matched <path>: <names>; ...` and
`test-touched: running the whole tier: <reasons>`.

Environment member: `--env-from MEMBER=CMD` names a test file that needs variables only a
build gives it. When MEMBER is selected, the build command runs first (unless a full
selection already ran it), then CMD runs from the root and prints one `NAME=VALUE` line per
variable (blank lines are skipped; any other line, or a non-zero exit, is the result with no
suite run: the exit code, or 2 for a bad line), and MEMBER runs through the suite runner on its
own with those variables added to the environment. The other selected members run first, as
without the flag, and the result is the first non-zero exit of the runs. When
`SUITE_RUNNER_REPORT` is set and the selection runs in more than one process, each process
writes its timing report to a temporary file and the runs' reports are merged into one report
at the `SUITE_RUNNER_REPORT` path (resolved against the root) covering the whole selection;
a run that wrote no report adds no rows. `--env-from` without
`--build-command` is a usage error (exit 2), as is a value with no `=` or an empty side, or
the same MEMBER twice.

Results file (issue 2140): `--results PATH` writes the common results form, `{"tests": [{"name", "passed",
"seconds"}]}`, of the whole selection at PATH (resolved against the root). Each suite-runner process of the
selection writes its own `--results` form to a temporary file and the runs' tests are merged, in run order, into
one form, as the `SUITE_RUNNER_REPORT` merge does; a run that wrote none adds no rows. A selection that runs
no suite member writes `{"tests": []}`. The form also carries `left_out: [{"name", "seconds", "reason"}]` beside
`tests`: the online-only members the budget leaves out (reason `runs online only`), also when nothing runs, rewritten
whole by each run; they never change the exit status. A results file that cannot be written is named on stderr and never changes
the exit status of the selection.

Variable after the build: `--env-after-build NAME=CMD` gives every run NAME, set to what CMD prints
(trimmed). CMD runs from the root once the build step is over, so it reads what that build made,
just before the first run; a non-zero exit is the result with no suite run, and nothing printed sets no
variable. A NAME already in the environment is kept and its CMD does not run. The same NAME twice is a
usage error (exit 2).

Member variable: `--member-env GLOB=NAME=CMD` (repeatable) gives NAME to the selected members (a pair target
included) that `fnmatch.fnmatch` matches against GLOB, and to no other member. The value splits on its first `=`
into GLOB and the rest, the rest on its first `=` into NAME and CMD; a value with no `=`, an empty GLOB, an empty
CMD or a NAME that is not an identifier is a usage error (exit 2), and so is the same NAME in two values. After the
`--env-from` preparation and before the `--env-after-build` lookups, only when some selected member matches, CMD runs
once from the root; a NAME already in the environment with a non-empty value is kept, its CMD does not run and the
members inherit it (an empty value counts as none). CMD exiting 0 with non-blank stdout gives NAME that output,
trimmed. CMD exiting non-zero, printing blank stdout or failing to start (a missing or non-executable program)
removes every matching member from the run and says on stderr, `<members>` being space-separated in selection order:
`test-touched: skipped <n>: <NAME> is unavailable (<CMD> exited <code>): <members>`, `... (<CMD> printed nothing)...`
or `... (<CMD> could not start: <error>)...`, <CMD> as given on the command line. A skip adds no result code, never hides another run's failure, and the `running <n>` line lists only the
members that run. A member's own variables are the `--env-after-build` ones plus the values of every `--member-env`
entry it matches, then its `--env-from` ones; members of equal variables share one launch, in order of their first
member, and a launch with none has no extra environment. When every selected member is skipped and no .NET target
remains, no run starts, `--results` writes `{"tests": []}`, the `no suite member is touched` line is not printed and
the result is 0.

Selection file: when the environment variable `VERIFIED_TREE_SELECTION` (`SELECTION_ENV`)
names a path, the selection is written there before anything runs, as one line of JSON with
sorted keys: `base`, `changed`, `full`, `full_because`, `rules`, `selected` and `unmatched`, even when nothing
is selected. `unmatched` is the cover table's source and member globs that match no file of the working tree
(tracked or untracked, not ignored), once each in table order, `[]` with no table. A glob a rename left naming nothing selects
nothing and is a finding there and one stderr line, never a failure of the selection or of a test. `rules` is the flags as given: `build_when`, `covers` and `pairs` (each source to its
list), `cover_table` (when given), `dotnet_tests`, `source_roots` and `suite_file`, so a later reading can select again. A file that cannot be written prints `test-touched: cannot write the selection to
<path>: <error>` on stderr and changes no exit code. The build and the suite runner start
without the variable.

Overrides: the environment variable `VERIFIED_TREE_BASE` (`BASE_ENV`), when set and non-empty, replaces
`--base` for the changed paths, the .NET diff, the selection's `base` and the `no suite member is touched`
line, so a run measures what changed since a later commit. `VERIFIED_TREE_MEMBERS` (`MEMBERS_ENV`), when set
and non-empty, is a JSON list of suite members that run in addition to the selection, in suite order; a
name that is neither a member of the suite nor a `--pair` target is skipped, a value that is not a JSON list of strings prints
`test-touched: VERIFIED_TREE_MEMBERS is not a JSON list of strings` on stderr and returns 2, and the
selection file then gains `members`, the list as given. Neither is stored: the build, the `--env-from`
commands and the suite runner start without either variable, as they do without the selection variable.

.NET rule: `--dotnet-tests` also runs the .NET tests a change touches, and without it none of
this happens (no `sources`, no tools, no `dotnet` key). The .NET rule reads the changed paths
with `git diff --no-renames --name-only -z <base>...HEAD`, so a non-ASCII path arrives
unquoted, and each name is decoded with `os.fsdecode`, so it compares with the filesystem's
names byte for byte, while the Python selection keeps git's quoted lines, and adds a suite member
changed under its exact name that those lines do not match. Only a changed `.cs`,
`.csproj` or `SHARED_BUILD_FILES` name under the solution root (`SOLUTION_ROOT`) counts, and with
none the projects are never listed. Otherwise they are every `.csproj` that
`agent_tools.delivery.dotnet_format_lint.sources` lists there (an `OSError` prints
`test-touched: cannot list the .NET projects: <error>` and returns 2 before anything runs).
A changed file named in `SHARED_BUILD_FILES` selects the whole set. A changed `.cs` or
`.csproj` belongs to the `.csproj` in its nearest ancestor directory holding one (a `.csproj`
counts its own directory); a project whose stem ends `.Tests` is its own target, any other
project's target is the one project whose stem is `<stem>.Tests`. A path with no project, or
with no or several test projects, selects the whole set. With no `.csproj` under the solution
root, no .NET target is selected. A `--dotnet-input SOURCE_GLOB=TEST_PROJECT` value names a file
outside the solution root that a test project reads (a fixture): a changed path matching the glob
(`fnmatch`, so `*` also matches `/`) counts as touching the .NET rule, and selects the named project when
the listed projects include it (a project path relative to the root), else the whole set. A value with no
`=` or an empty side is a usage error (exit 2). Any other path selects nothing. The
whole set is the one solution file (a `Refusal` from `solution` prints `test-touched:
<reason>` and returns 1 before anything runs) when it lists every test project, and the sorted
test projects when it omits one (`listed_projects`); otherwise the targets are the sorted test
projects. The selection file gains `dotnet`, the targets, only when there are some. The
Python selection runs first; then, when targets exist, `dotnet test <target>` runs per target
in order through the tools directory, with exactly `child_env(tools)` and none of the caller's environment (a `Refusal` from the tools
prints `test-touched: .NET tools unavailable (<reason>)` and counts as exit 2), and the result
is the first non-zero of all runs. Nothing is "touched" only when no suite member and no
target is selected.

Comparison: `compare(root, base, rules)` selects `base...HEAD` (the branch) and `HEAD...base`
(what `base` moved) with the same recorded `rules`. The suite file, the members and every text read
are those of the tree `git merge-tree --write-tree HEAD <base>` writes, so a test `base` added or
rewrote is selected as it would run after the merge, and each side also selects on the suite members and
member texts of its own tip (HEAD, or `base`), so a rewrite that drops an import, or a test that is deleted
and unregistered, does not drop a test. Each side's
`dependents` are the members importing, however indirectly, a module the side changed, deleted or
moved: a source root's module by its name there, any other `.py` by its path from the root; a relative
import is resolved against the importing module's package. With `dotnet_tests`, a .NET target also covers the
projects its `.csproj` files reference through `ProjectReference`, however indirectly.
It returns `branch`, `moved`, `overlap` and `full`. `overlap` lists the paths both sides changed, the
members and .NET projects both select (a solution stands for the projects it lists and keeps its own path, so a solution
and one of its test projects overlap, as do a solution and an edit to it), the paths one side changed that the other selects, the source
paths one side changed that a module the other changed reaches through imports, and the paths that made
either side full; either side being full is an overlap, and an empty `overlap` means the two sides
share nothing the rules see.

Output: when nothing is selected, on stdout `test-touched: no suite member is touched by
<base>...HEAD`, and the result is 0 (or the build's 0). Otherwise, on stderr, when the budget leaves online-only
members out, one `test-touched: left out <n> online-only over the 600 s budget:` line lists each as
`<path> (<seconds> s, runs online only)`, then
`test-touched: running <n>: <paths>`, and the result is the exit code of
`agent_tools.delivery.suite_runner` run on the selection from the root, `<base>` being the override when set. A failing
`git diff`, such as an unknown base, prints git's stderr and returns 2.
"""

import argparse
import ast
import fnmatch
import json
import os
import posixpath
import re
import shlex
import subprocess
import sys
import tempfile
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from pathlib import Path
from typing import NamedTuple

from agent_tools.delivery.dotnet_format_lint import (
    Refusal, child_env, listed_projects, solution, sources, tools_directory)
from agent_tools.delivery.dotnet_solution import SOLUTION_ROOT
from agent_tools.delivery.local_suite import load_online_only
from agent_tools.delivery.new_test_judges import added_files, judges, nightly_files
from agent_tools.delivery.new_test_judges import parse as parse_judges
from agent_tools.delivery.suite_runner import (
    REPORT_ENV, REPORT_VERSION, SUITE_RECIPE, TIMINGS_FILE, load_timings, suite_members, write_report)
from agent_tools.delivery.suite_patterns import expand, path_listing
from agent_tools.hosts import build_slot


PROJECT_REFERENCE = re.compile(r'<ProjectReference\b[^>]*?\bInclude\s*=\s*"([^"]+)"', re.IGNORECASE)
SELECTION_ENV = "VERIFIED_TREE_SELECTION"
BASE_ENV = "VERIFIED_TREE_BASE"
MEMBERS_ENV = "VERIFIED_TREE_MEMBERS"
OVERRIDE_ENVS = (SELECTION_ENV, BASE_ENV, MEMBERS_ENV)
ONLINE_ONLY_BUDGET_SECONDS = 600
SHARED_BUILD_FILES = ("Directory.Build.props", "Directory.Packages.props",
                      "packages.lock.json", "deps.json", "BannedSymbols.txt",
                      ".editorconfig")


class DotnetSelection(NamedTuple):
    whole_because: tuple[str, ...]
    test_projects: tuple[str, ...]


def _project_stem(path: str) -> str:
    return posixpath.basename(path)[:-len(".csproj")]


def _owning_project(path: str, projects: Sequence[str]) -> str | None:
    """The one `.csproj` in the path's nearest ancestor directory holding one, if exactly one."""
    by_directory: dict[str, list[str]] = {}
    for project in projects:
        by_directory.setdefault(posixpath.dirname(project), []).append(project)
    directory = posixpath.dirname(path)
    while directory == SOLUTION_ROOT or directory.startswith(f"{SOLUTION_ROOT}/"):
        if directory in by_directory:
            found = by_directory[directory]
            return found[0] if len(found) == 1 else None
        directory = posixpath.dirname(directory)
    return None


def _input_targets(path: str, inputs: Mapping[str, Sequence[str]]) -> list[str]:
    """The test projects of every `--dotnet-input` glob that `path` matches."""
    return [project for glob, projects in inputs.items() if fnmatch.fnmatchcase(path, glob)
            for project in projects]


def dotnet_relevant(path: str, inputs: Mapping[str, Sequence[str]] | None = None) -> bool:
    """Whether the .NET rule reads `path`: a `.cs`, `.csproj` or shared build file there, or a test project's input."""
    if _input_targets(path, inputs or {}):
        return True
    return path.startswith(f"{SOLUTION_ROOT}/") and (
        posixpath.basename(path) in SHARED_BUILD_FILES or path.endswith((".cs", ".csproj")))


def dotnet_selection(changed: Sequence[str], projects: Sequence[str],
                     inputs: Mapping[str, Sequence[str]] | None = None) -> DotnetSelection:
    whole: list[str] = []
    tests: set[str] = set()
    for path in changed:
        named = _input_targets(path, inputs or {})
        if named:
            for project in named:
                if project in projects:
                    tests.add(project)
                else:
                    whole.append(path)
            continue
        if not path.startswith(f"{SOLUTION_ROOT}/"):
            continue
        if posixpath.basename(path) in SHARED_BUILD_FILES:
            whole.append(path)
        elif path.endswith((".cs", ".csproj")):
            project = _owning_project(path, projects)
            stem = _project_stem(project) if project else ""
            if project and stem.endswith(".Tests"):
                tests.add(project)
                continue
            matches = [p for p in projects if _project_stem(p) == f"{stem}.Tests"] if project else []
            if len(matches) == 1:
                tests.add(matches[0])
            else:
                whole.append(path)
    if whole:
        return DotnetSelection(tuple(whole), ())
    return DotnetSelection((), tuple(sorted(tests)))


class GitError(RuntimeError):
    pass


def _range(base: str, moved: bool) -> str:
    return f"HEAD...{base}" if moved else f"{base}...HEAD"


def changed_paths(root: Path, base: str, *, moved: bool = False) -> list[str]:
    result = subprocess.run(
        ["git", "-C", str(root), "diff", "--no-renames", "--name-only", _range(base, moved)],
        capture_output=True, text=True)
    if result.returncode != 0:
        raise GitError(result.stderr.rstrip("\n"))
    return result.stdout.splitlines()


def exact_changed_paths(root: Path, base: str, *, moved: bool = False) -> list[str]:
    """The changed paths, NUL-delimited, so a non-ASCII name arrives unquoted."""
    result = subprocess.run(
        ["git", "-C", str(root), "diff", "--no-renames", "--name-only", "-z", _range(base, moved)],
        capture_output=True)
    if result.returncode != 0:
        raise GitError(result.stderr.decode("utf-8", errors="replace").rstrip("\n"))
    return [os.fsdecode(name) for name in result.stdout.split(b"\0") if name]


def committed(root: Path, ref: str, path: str) -> str | None:
    """`path` as committed at `ref`; None when it is absent there."""
    shown = subprocess.run(["git", "-C", str(root), "show", f"{ref}:{path}"],
                           capture_output=True, text=True)
    return shown.stdout if shown.returncode == 0 else None


def merge_base(root: Path, base: str) -> str:
    """The commit `base...HEAD` diffs from, or `base` itself when git names none."""
    found = subprocess.run(["git", "-C", str(root), "merge-base", base, "HEAD"],
                           capture_output=True, text=True)
    return found.stdout.strip() if found.returncode == 0 and found.stdout.strip() else base


def build_trigger(changed: Sequence[str], globs: Sequence[str]) -> str | None:
    for path in changed:
        if any(fnmatch.fnmatchcase(path, glob) for glob in globs):
            return path
    return None


def module_name(path: str, source_roots: Sequence[str]) -> str | None:
    for root in source_roots:
        prefix = root.rstrip("/") + "/"
        if not path.startswith(prefix) or not path.endswith(".py"):
            continue
        parts = path[len(prefix):-len(".py")].split("/")
        if parts[-1] == "__init__":
            parts = parts[:-1]
        if parts:
            return ".".join(parts)
    return None


def module_names(path: str, source_roots: Sequence[str]) -> list[str]:
    """The module a `.py` path is imported as: through its source root, else from the repository root."""
    named = module_name(path, source_roots)
    if named:
        return [named]
    if not path.endswith(".py"):
        return []
    parts = path[:-len(".py")].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return [".".join(parts)] if parts else []


def imports_module(text: str, module: str) -> bool:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(alias.name == module for alias in node.names):
                return True
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module == module:
                return True
            if any(f"{node.module}.{alias.name}" == module for alias in node.names):
                return True
    return False


def _table_globs(changed: Sequence[str], table: Mapping | None) -> list[str]:
    """The member globs a cover table gives the changed paths, each path resolved on its own."""
    if not table:
        return []
    globs: list[str] = []
    for path in changed:
        matched = [group["members"] for group in table["steps"].values()
                   if any(fnmatch.fnmatchcase(path, source) for source in group["sources"])]
        if not matched and any(fnmatch.fnmatchcase(path, source)
                               for source in table["catch_all"]["sources"]):
            matched = [table["catch_all"]["members"]]
        globs.extend(g for members in matched for g in members)
    return globs


def unmatched_globs(table: Mapping | None, files: Iterable[str]) -> list[str]:
    """The cover table's source and member globs that match no file of `files`, once each, in table order.

    A glob a rename left naming nothing selects nothing; it is a finding to report, never a failure."""
    if not table:
        return []
    names = list(files)
    groups = [*table["steps"].values(), table["catch_all"]]
    globs = dict.fromkeys(g for group in groups for kind in ("sources", "members") for g in group[kind])
    return [g for g in globs if not any(fnmatch.fnmatchcase(name, g) for name in names)]


def tree_files(root: Path) -> list[str]:
    """The files of the working tree at `root` as git lists them, tracked or not and not ignored."""
    result = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--cached", "--others",
                             "--exclude-standard"], capture_output=True)
    if result.returncode != 0:
        raise GitError(result.stderr.decode("utf-8", errors="replace").rstrip("\n"))
    return [name.decode("utf-8", errors="replace") for name in result.stdout.split(b"\0")
            if name and (root / name.decode("utf-8", errors="replace")).is_file()]


class TableChange(NamedTuple):
    """What a diff did to a table file: the recipes or rows it changed, and why it needs the whole tier."""
    path: str
    names: tuple[str, ...] = ()
    structural: bool = False
    whole: tuple[str, ...] = ()
    added_members: tuple[str, ...] = ()
    callers: tuple[tuple[str, str], ...] = ()

    @property
    def narrow(self) -> bool:
        return not self.whole and bool(self.names or self.added_members)

    @property
    def matches(self) -> list[str]:
        found = [f"{self.path}: {name}" for name in self.names]
        found += [f"{self.path}: {caller} (calls {changed})" for caller, changed in self.callers]
        if self.added_members:
            found.append(f"{self.path}: {SUITE_NAME} (adds {', '.join(self.added_members)})")
        return found


SUITE_NAME = SUITE_RECIPE.split()[0]
SHARED_JUST = "a shared part changed (a variable, an import or a setting)"
_JUST_ASSIGNMENT = re.compile(r"^(?:export\s+)?[\w-]+\s*:?=")
_JUST_HEADER = re.compile(r"^@?([A-Za-z_][\w-]*)(?:\s[^:]*?)?\s*:(?!=)")
_JUST_KEYWORDS = ("set", "import", "mod", "alias", "export")
_JUST_VARIABLE = re.compile(r"^(?:export\s+)?([\w-]+)\s*:?=\s*(.*)")
_JUST_ALIAS = re.compile(r"^alias\s+([\w-]+)\s*:?=\s*([\w-]+)")
_RUNS_JUST = re.compile(r"(?<![\w-])just(?![\w-])|just_executable\s*\(\s*\)")
_JUST_STRING = re.compile(r"""'[^']*'|"(?:[^"\\]|\\.)*"|`[^`]*`""")
_JUST_KNOWN_CALLS = frozenset({"just_executable", "quote", "justfile", "justfile_directory"})
_NIX_COMMANDS = re.compile(r"^\s*commands\s*=\s*\{\s*$")
_NIX_END = re.compile(r"^\s*\};\s*$")
_NIX_ROW = re.compile(r'\s*"([^"]+)"\s*=\s*"([^"]+)";\s*')


def parse_recipes(text: str) -> tuple[dict[str, tuple[tuple[str, ...], ...]], list[str]]:
    """The justfile's recipes (name to its definitions, doc comment and attributes first) and its shared lines."""
    recipes: dict[str, list[list[str]]] = {}
    shared: list[str] = []
    pending: list[str] = []
    current: list[str] | None = None
    blanks: list[str] = []
    for line in text.splitlines():
        if line[:1] in (" ", "\t"):
            if current is not None:
                current.extend(blanks)  # just reads a blank line before an indented one as body
                current.append(line)
            elif line.strip():
                shared.append(line.strip())
            blanks = []
            continue
        if not line.strip():
            if current is not None:
                blanks.append("")
            pending.clear()
            continue
        blanks = []
        current = None
        header = _JUST_HEADER.match(line)
        if line.startswith("#") or line.startswith("["):
            pending.append(line)
        elif (header and line.split()[0] not in _JUST_KEYWORDS
              and not _JUST_ASSIGNMENT.match(line)):
            current = [*pending, line]
            recipes.setdefault(header.group(1), []).append(current)
            pending = []
        else:
            pending.clear()
            shared.append(line.strip())
    done = {name: tuple(tuple("\n".join(definition).rstrip().split("\n"))
                        for definition in definitions)
            for name, definitions in recipes.items()}
    return done, shared


def _mentions(name: str, text: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text) is not None


def _holds_unresolved(value: str, runners: Collection[str]) -> bool:
    """Whether a variable's value holds a name that is neither a runner variable nor a known function."""
    return any(word not in runners and word not in _JUST_KNOWN_CALLS
               for word in re.findall(r"[A-Za-z_][\w-]*", _JUST_STRING.sub(" ", value)))


def _variable_calls(shared: Sequence[str], recipes: Sequence[str]
                    ) -> tuple[dict[str, set[str]], set[str], set[str]]:
    """Each variable's recipes it calls (it runs just and names the recipe, directly or through the variables it names), the variables that run just, and those among them that run just only by naming a runner variable and name no recipe.

    The last may call any recipe: it names no recipe and its value holds something this scan cannot resolve
    (a variable that is not a runner variable, a function call beyond `just_executable()`, `quote()`,
    `justfile()` and `justfile_directory()`); a bare runner variable, or one with flags added, is not among them.
    """
    values: dict[str, str] = {}
    last: str | None = None
    for line in shared:
        assignment = _JUST_VARIABLE.match(line)
        if assignment:
            last = assignment.group(1)
            values[last] = assignment.group(2)
        elif line.split()[0] in _JUST_KEYWORDS:
            last = None
        elif last is not None:
            values[last] += " " + line  # an indented continuation of the value
    calls = {name: {r for r in recipes if _mentions(r, value)} if _RUNS_JUST.search(value) else set()
             for name, value in values.items()}
    runners = {name for name, value in values.items() if _RUNS_JUST.search(value)}
    grown = True
    while grown:
        grown = False
        for name, value in values.items():
            for other in values:
                if other != name and _mentions(other, value):
                    if not calls[other] <= calls[name]:
                        calls[name] |= calls[other]
                        grown = True
                    if other in runners:
                        named = {r for r in recipes if _mentions(r, value)}
                        if not named <= calls[name]:
                            calls[name] |= named  # a runner variable's own recipe names are called too
                            grown = True
                        if name not in runners:
                            runners.add(name)
                            grown = True
    return calls, runners, {name for name in runners if not calls[name]
                            and _holds_unresolved(values[name], runners)}


_COMMAND_BREAK = re.compile(r"&&|\|\||[;|]")


def _runs_just_without_recipe(line: str, recipes: Sequence[str]) -> bool:
    """Whether some `just` on the line has no recipe name after it before the next command."""
    for command in _COMMAND_BREAK.split(line):
        found = list(_RUNS_JUST.finditer(command))
        for here, following in zip(found, [*found[1:], None]):
            after = command[here.end():following.start() if following else len(command)]
            if not any(_mentions(r, after) for r in recipes):
                return True
    return False


class _Unfollowed(NamedTuple):
    """A recipe that runs just in a way the call scan cannot read: the recipes it may call, and the reason."""
    caller: str
    candidates: frozenset[str]
    reason: str


def _recipe_calls(name: str, definitions: Sequence[Sequence[str]], recipes: Sequence[str],
                  variables: Mapping[str, set[str]], runners: Collection[str],
                  unresolved: Collection[str]) -> tuple[set[str], list[_Unfollowed]]:
    """The recipes one recipe calls: by a dependency, by a body line that runs just, or by a variable that does.

    A recipe that runs just in a way this scan cannot follow, through a variable that only runs just, on a
    command that names no recipe after it (the recipe may be on another line) or through a variable a parameter
    default names, is also returned with the recipes it may call (every recipe, for a variable in `unresolved`).
    """
    calls: set[str] = set()
    unfollowed: list[_Unfollowed] = []
    for lines in definitions:
        start = next(i for i, line in enumerate(lines) if not line.startswith(("#", "[")))
        header = _JUST_HEADER.match(lines[start])
        dependencies = lines[start][header.end():] if header else ""
        parameters = lines[start][header.end(1):header.end()] if header else ""
        logical: list[str] = []
        joined = ""
        for line in lines[start + 1:]:
            piece = line.strip()
            if piece.endswith("\\"):
                joined += piece[:-1] + " "
                continue
            logical.append(joined + piece)
            joined = ""
        logical = [line for line in [*logical, joined] if line and not line.startswith("#")]
        calls.update(r for r in recipes if _mentions(r, dependencies))
        for line in logical:
            if _RUNS_JUST.search(line):
                calls.update(r for r in recipes if _mentions(r, line))
        text = "\n".join([dependencies, *logical])
        for variable, reached in variables.items():
            if _mentions(variable, text):
                calls |= reached
        named = frozenset(r for r in recipes if r != name and _mentions(r, f"{parameters}\n{text}"))
        for variable in runners:
            anything = frozenset(r for r in recipes if r != name) if variable in unresolved else frozenset()
            if variable in unresolved and _mentions(variable, text):
                unfollowed.append(_Unfollowed(
                    name, named | anything,
                    f"{name} calls through {variable}, a variable that runs just whose recipe name cannot be resolved"))
            elif not variables[variable] and _mentions(variable, text):
                unfollowed.append(_Unfollowed(
                    name, named, f"{name} calls through {variable}, a variable whose value only runs just"))
            if _mentions(variable, parameters):
                unfollowed.append(_Unfollowed(
                    name, named | anything | frozenset(variables[variable]),
                    f"{name} has a parameter default that names {variable}, a variable that runs just"))
        if any(_runs_just_without_recipe(line, recipes) for line in logical):
            unfollowed.append(_Unfollowed(
                name, named, f"{name} runs just where no recipe name follows it, and a recipe on another line is not followed"))
    return calls, unfollowed


def _callers(revisions: Sequence[tuple[Mapping[str, Sequence[Sequence[str]]], Sequence[str]]],
             names: Sequence[str], known: Sequence[str]
             ) -> tuple[tuple[tuple[str, str], ...], tuple[str, ...]]:
    """The unchanged recipes that reach a changed one through calls, each with the changed recipe it reaches first.

    The graph is the union of every revision's, with an edge to any name in `known`, so a recipe
    renamed or removed still reaches the callers that name it. The second value is the reasons the
    whole tier is needed: a recipe reached by a changed one has an alias, or an unchanged recipe
    runs just in a way the scan cannot follow and may call a recipe reached.
    """
    graph: dict[str, set[str]] = {}
    unfollowed: list[_Unfollowed] = []
    aliases: dict[str, str] = {}
    for recipes, shared in revisions:
        variables, runners, unresolved = _variable_calls(shared, known)
        for line in shared:
            alias = _JUST_ALIAS.match(line)
            if alias:
                aliases[alias.group(1)] = alias.group(2)
        for name, definitions in recipes.items():
            calls, found = _recipe_calls(name, definitions, known, variables, runners, unresolved)
            graph.setdefault(name, set()).update(calls)
            unfollowed.extend(found)
    origin = {name: name for name in names}
    queue = list(names)
    while queue:
        target = queue.pop(0)
        for caller, called in graph.items():
            if target in called and caller not in origin:
                origin[caller] = origin[target]
                queue.append(caller)
    reasons: list[str] = []
    for alias, target in aliases.items():
        if target in origin:
            reasons.append(f"alias {alias} names {target}, which a change reaches, and a call through an alias is not followed")
    for caller, candidates, reason in unfollowed:
        reached = sorted(candidates & set(origin))
        if caller in origin or not reached:
            continue
        said = f"{reason}, and {reached[0]} changed or is reached by a change"
        if said not in reasons:
            reasons.append(said)
    callers = tuple((caller, changed) for caller, changed in origin.items() if caller != changed
                    and caller not in names)
    return callers, tuple(reasons)


def _suite_parts(definitions: Sequence[Sequence[str]]) -> tuple[str, str, list[str]] | None:
    if len(definitions) != 1:
        return None
    lines = list(definitions[0])
    start = next(i for i, line in enumerate(lines) if not line.startswith(("#", "[")))
    body = [line.strip().removesuffix(" \\") for line in lines[start + 1:] if line.strip()]
    return (lines[start], body[0], body[1:]) if body else None


def _is_subsequence(part: Sequence[str], whole: Sequence[str]) -> bool:
    rest = iter(whole)
    return all(item in rest for item in part)


def _member_set(entries: Sequence[str], listing: Sequence[str]) -> set[str] | None:
    try:
        return set(expand(entries, path_listing(listing)))
    except ValueError:
        return None


def recipe_change(path: str, base: str | None, head: str | None,
                  listing: Sequence[str] = ()) -> TableChange:
    """The recipes the justfile text change touches; a shared line or the suite's runner line asks for the whole tier.

    The suite's member list is compared as the members its entries name in `listing` (the tree's
    paths): the entries added must leave every old member in, else the whole tier is selected.
    """
    if base is None or head is None:
        return TableChange(path, whole=(f"{path}: the file was added or deleted",))
    before, before_shared = parse_recipes(base)
    after, after_shared = parse_recipes(head)
    whole: list[str] = []
    plain = [[line for line in shared if not _JUST_ALIAS.match(line)]
             for shared in (before_shared, after_shared)]
    if plain[0] != plain[1]:
        whole.append(f"{path}: {SHARED_JUST}")
    if [line for line in before_shared if _JUST_ALIAS.match(line)] != [
            line for line in after_shared if _JUST_ALIAS.match(line)]:
        whole.append(f"{path}: a recipe alias changed")
    names: list[str] = []
    added: tuple[str, ...] = ()
    for name in [*after, *(n for n in before if n not in after)]:
        if before.get(name) == after.get(name):
            continue
        if name != SUITE_NAME:
            names.append(name)
            continue
        old = _suite_parts(before.get(name, ())) if name in before else None
        new = _suite_parts(after.get(name, ())) if name in after else None
        if old is None or new is None or old[:2] != new[:2]:
            whole.append(f"{path}: the suite recipe {name} changed beyond its member list")
        elif old[2] == new[2]:
            continue
        elif not (_is_subsequence(old[2], new[2]) and len(set(new[2])) == len(new[2])):
            whole.append(f"{path}: the suite member list lost or reordered a member")
        else:
            was, now = _member_set(old[2], listing), _member_set(new[2], listing)
            if was is None or now is None or not was <= now:
                whole.append(f"{path}: the suite member list lost or reordered a member")
            else:
                added = tuple(m for m in expand(new[2], path_listing(listing)) if m not in was)
    callers, unfollowable = _callers([(after, after_shared), (before, before_shared)], names,
                                     [*after, *(n for n in before if n not in after)])
    whole.extend(f"{path}: {reason}" for reason in unfollowable)
    return TableChange(path, tuple(names), set(before) != set(after), tuple(whole), added, callers)


def parse_rows(text: str) -> tuple[dict[str, str], list[str]] | None:
    """The `commands` table's rows and the file's other code lines (comments and blanks left out); None when unreadable."""
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if _NIX_COMMANDS.match(line)), None)
    if start is None:
        return None
    end = next((i for i in range(start + 1, len(lines)) if _NIX_END.match(lines[i])), None)
    if end is None:
        return None
    rows: dict[str, str] = {}
    for line in lines[start + 1:end]:
        row = _NIX_ROW.fullmatch(line)
        if row:
            rows[row.group(1)] = row.group(2)
        elif line.strip() and not line.strip().startswith("#"):
            return None
    outside = [line.strip() for line in [*lines[:start + 1], *lines[end:]]
               if line.strip() and not line.strip().startswith("#")]
    return rows, outside


def row_change(path: str, base: str | None, head: str | None) -> TableChange:
    """The command rows the Nix text change touches; any other code line changing asks for the whole tier."""
    if base is None or head is None:
        return TableChange(path, whole=(f"{path}: the file was added or deleted",))
    before, after = parse_rows(base), parse_rows(head)
    if before is None or after is None:
        return TableChange(path, whole=(f"{path}: no commands table to compare",))
    if before[1] != after[1]:
        return TableChange(path, whole=(f"{path}: a part outside the commands table changed",))
    names = [n for n in [*after[0], *(n for n in before[0] if n not in after[0])]
             if before[0].get(n) != after[0].get(n)]
    return TableChange(path, tuple(names), bool(names))


def _names(name: str, text: str, member: str) -> bool:
    stem = "test_" + name.replace("-", "_")
    base = Path(member).name
    return base == f"{stem}.py" or base.startswith(f"{stem}_") or _mentions(name, text)


def table_members(change: TableChange, members: Sequence[str],
                  read: Callable[[str], str]) -> set[str]:
    """The members using a changed recipe or row, the table's readers when a recipe was added or removed or a row changed, and the added suite members."""
    picked: set[str] = set()
    for member in members:
        text = read(member)
        if (member in change.added_members
                or (change.structural and change.path in text)
                or any(_names(name, text, member)
                       for name in (*change.names, *(caller for caller, _ in change.callers)))):
            picked.add(member)
    return picked


def select(changed: Sequence[str], members: Sequence[str], read: Callable[[str], str], *,
           source_roots: Sequence[str] = (),
           pairs: Mapping[str, Sequence[str]] = {},
           covers: Mapping[str, Sequence[str]] = {},
           cover_table: Mapping | None = None,
           exact: Sequence[str] = (),
           judges: Sequence[str] = ()) -> list[str]:
    modules = [m for m in (module_name(p, source_roots) for p in changed) if m]
    stems = [Path(p).stem for p in changed
             if p.endswith(".py") and not Path(p).name.startswith("test_")]
    table_globs = _table_globs(exact or changed, cover_table)  # git quotes a non-ASCII name in `changed`
    selected: list[str] = []
    for member in members:
        name = Path(member).name
        text = read(member)
        if (member in changed
                or any(name == f"test_{s}.py" or name.startswith(f"test_{s}_") for s in stems)
                or any(imports_module(text, m) for m in modules)
                or any(fnmatch.fnmatchcase(member, g)
                       for source, globs in covers.items()
                       if any(fnmatch.fnmatchcase(p, source) for p in changed)
                       for g in globs)
                or any(fnmatch.fnmatchcase(member, g) for g in table_globs)
                or member in judges
                or any(p in text or (Path(p).parent == Path(member).parent
                                     and Path(p).name in text) for p in changed)):
            selected.append(member)
    for source, tests in pairs.items():
        if source in changed:
            selected.extend(t for t in tests if t not in selected)
    return selected


def selection(changed: Sequence[str], members: Sequence[str], read: Callable[[str], str], *,
              source_roots: Sequence[str] = (),
              pairs: Mapping[str, Sequence[str]] = {},
              covers: Mapping[str, Sequence[str]] = {},
              cover_table: Mapping | None = None,
              exact: Sequence[str] = (),
              build_globs: Sequence[str] = (),
              judges: Sequence[str] = (),
              tables: Sequence[TableChange] = ()) -> dict:
    scoped = [t for t in tables if t.narrow]
    scoped_paths = {t.path for t in scoped}
    rest = [p for p in changed if p not in scoped_paths]
    full_because = [p for p in rest if any(fnmatch.fnmatchcase(p, g) for g in build_globs)]
    whole_because = [reason for t in tables for reason in t.whole]
    if full_because or whole_because:
        selected = list(members)
        for source, tests in pairs.items():
            if source in changed:
                selected.extend(t for t in tests if t not in selected)
    else:
        found = select(rest, members, read, source_roots=source_roots,
                       pairs=pairs, covers=covers, cover_table=cover_table,
                       exact=[p for p in exact if p not in scoped_paths], judges=judges)
        extra = set().union(*(table_members(t, members, read) for t in scoped))
        selected = [m for m in members if m in extra or m in found]
        selected += [m for m in found if m not in members]
    result = {"changed": list(changed), "full": bool(full_because or whole_because),
              "full_because": full_because, "selected": selected}
    matched = [m for t in scoped for m in t.matches] if not whole_because else []
    if matched:
        result["matched"] = matched
    if whole_because:
        result["whole_because"] = whole_because
    return result


def online_only_budget(selected: Sequence[str], members: Sequence[str], online_only: Sequence[str],
                       edited: Collection[str], timings: Mapping[str, float],
                       budget: float = ONLINE_ONLY_BUDGET_SECONDS) -> tuple[list[str], list[tuple[str, float]]]:
    """Split `selected` into the members that run, in selection order, and the left-out online-only members.

    A path outside the suite `members` (a `--pair` target) and a member no `online_only` glob (`fnmatch`) names always
    run. A selected online-only member in `edited` runs too, and its seconds count first against `budget`; the other
    selected online-only members are taken fastest first (ties by path) while the total stays within `budget`.
    The rest are left out, each as `(path, seconds)`, in selection order. A member with no row in `timings` counts
    0 s, as `local_suite.recorded_total` does.
    """
    suite = set(members)
    online = [m for m in dict.fromkeys(selected)
              if m in suite and any(fnmatch.fnmatchcase(m, g) for g in online_only)]
    edited_set = set(edited)
    total = sum(timings.get(m, 0.0) for m in online if m in edited_set)
    kept = {m for m in online if m in edited_set}
    for m in sorted((m for m in online if m not in edited_set), key=lambda m: (timings.get(m, 0.0), m)):
        if total + timings.get(m, 0.0) > budget:
            break
        total += timings.get(m, 0.0)
        kept.add(m)
    online_set = set(online)
    run = [m for m in selected if m not in online_set or m in kept]
    left_out = [(m, timings.get(m, 0.0)) for m in online if m not in kept]
    return run, left_out


def budgeted_split(chosen: Mapping[str, object], members: Sequence[str], online_only: Sequence[str],
                   edited: Collection[str], timings: Mapping[str, float]) -> tuple[list[str], list[tuple[str, float]]]:
    """The members of the `selection` result `chosen` that run and the online-only ones the budget leaves out.

    `online_only_budget` over its `selected`. A full selection keeps leaving every online-only member out but the
    `edited` ones, which the budget alone decides; the ones it drops that way are not named as left out.
    """
    selected = list(chosen["selected"])  # type: ignore[arg-type]
    if chosen["full"]:
        suite, edited_set = set(members), set(edited)
        selected = [m for m in selected if m in edited_set or m not in suite
                    or not any(fnmatch.fnmatchcase(m, g) for g in online_only)]
    return online_only_budget(selected, members, online_only, edited, timings)


def budgeted_selection(chosen: Mapping[str, object], members: Sequence[str], online_only: Sequence[str],
                       edited: Collection[str], timings: Mapping[str, float]) -> list[str]:
    """The members of `chosen` that run: the first of `budgeted_split`."""
    return budgeted_split(chosen, members, online_only, edited, timings)[0]


def dotnet_target_list(root: Path, exact: Sequence[str],
                       inputs: Mapping[str, Sequence[str]] | None = None) -> list[str]:
    """The .NET test targets the exact changed paths select; `OSError` or `Refusal` when they cannot be read."""
    if not any(dotnet_relevant(p, inputs) for p in exact):
        return []
    projects = [p.relative_to(root).as_posix() for p in sources(root)
                if p.name.endswith(".csproj")]
    picked = dotnet_selection(exact, projects, inputs)
    if picked.whole_because and projects:
        whole = solution(root)
        tests = sorted(p for p in projects if _project_stem(p).endswith(".Tests"))
        listed = listed_projects(whole)
        if all(Path(os.path.normpath(root / p)) in listed for p in tests):
            return [whole.relative_to(root).as_posix()]
        return tests
    return list(picked.test_projects) if projects else []


def merged_tree(root: Path, base: str) -> str:
    """The tree `git merge-tree` writes for merging `base` into HEAD, the tree a landing would produce."""
    result = subprocess.run(
        ["git", "-C", str(root), "merge-tree", "--write-tree", "--no-messages", "HEAD", base],
        capture_output=True, text=True)
    lines = result.stdout.splitlines()
    if result.returncode not in (0, 1) or not lines:
        raise GitError((result.stderr or result.stdout).rstrip("\n"))
    return lines[0]


def tree_paths(root: Path, tree: str) -> list[str]:
    result = subprocess.run(["git", "-C", str(root), "ls-tree", "-r", "--name-only", "-z", tree],
                            capture_output=True)
    if result.returncode != 0:
        raise GitError(result.stderr.decode("utf-8", errors="replace").rstrip("\n"))
    return [name.decode("utf-8", errors="replace") for name in result.stdout.split(b"\0") if name]


def tree_texts(root: Path, tree: str, paths: Sequence[str]) -> dict[str, str]:
    """The text of each path in `tree`; a missing, non-text or undecodable one reads as an empty string."""
    wanted = [p for p in dict.fromkeys(paths) if "\n" not in p]
    result = subprocess.run(["git", "-C", str(root), "cat-file", "--batch"],
                            input="".join(f"{tree}:{p}\n" for p in wanted).encode(),
                            capture_output=True)
    if result.returncode != 0:
        raise GitError(result.stderr.decode("utf-8", errors="replace").rstrip("\n"))
    out, at, texts = result.stdout, 0, {}
    for path in wanted:
        end = out.index(b"\n", at)
        header = out[at:end].split()
        at = end + 1
        if header[-1] == b"missing":
            texts[path] = ""
            continue
        size = int(header[-1])
        body = out[at:at + size]
        at += size + 1
        try:
            texts[path] = body.decode("utf-8") if header[1] == b"blob" else ""
        except UnicodeDecodeError:
            texts[path] = ""
    return texts


def package_of(path: str, source_roots: Sequence[str]) -> str:
    """The package a `.py` path's relative imports start from (its own module for an `__init__.py`)."""
    names = module_names(path, source_roots)
    if not names:
        return ""
    return names[0] if posixpath.basename(path) == "__init__.py" else names[0].rpartition(".")[0]


def import_base(node: ast.ImportFrom, package: str) -> str | None:
    """The module a `from` statement names, a relative one resolved against `package`.

    None when it climbs to or past the top of the package: Python raises ImportError there."""
    if node.level == 0:
        return node.module
    parts = package.split(".") if package else []
    if node.level - 1 >= len(parts):
        return None
    parts = parts[:len(parts) - (node.level - 1)] + (node.module.split(".") if node.module else [])
    return ".".join(parts)


def _imported(text: str, package: str = "") -> set[str]:
    """The absolute module names a source imports, with `P.name` for each `from P import name`.

    A relative import is resolved against `package`, the importing module's package."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return set()
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = import_base(node, package)
            if base is None:
                continue
            if base:
                names.add(base)
            names.update(f"{base}.{alias.name}" if base else alias.name for alias in node.names)
    return names


def reaching(changed: Sequence[str], source_texts: Mapping[str, str],
             source_roots: Sequence[str], packages: Mapping[str, str] = {}) -> set[str]:
    """The modules that are changed (even deleted ones), or import, however indirectly, a changed one."""
    affected = {m for p in changed for m in module_names(p, source_roots)}
    graph = {module: _imported(text, packages.get(module, "")) for module, text in source_texts.items()}
    growing = True
    while growing:
        growing = False
        for module, imports in graph.items():
            if module not in affected and imports & affected:
                affected.add(module)
                growing = True
    return affected


def project_references(path: str, text: str) -> set[str]:
    """The `.csproj` paths, relative to the repository root, that the project at `path` references."""
    return {posixpath.normpath(posixpath.join(posixpath.dirname(path), reference.replace("\\", "/")))
            for reference in PROJECT_REFERENCE.findall(text)}


def covered_projects(root: Path, targets: Sequence[str],
                     references: Mapping[str, set[str]] = {}) -> list[str]:
    """The `.csproj` paths, relative to `root`, that the .NET targets build, with the projects they reference.

    A solution stands for its projects; `references` maps a project to the ones it references."""
    found: list[str] = []
    for target in targets:
        if target.endswith(".csproj"):
            found.append(target)
            continue
        for project in sorted(listed_projects(root / target)):
            try:
                found.append(project.relative_to(root).as_posix())
            except ValueError:
                continue
    for project in found:
        found.extend(r for r in sorted(references.get(project, ())) if r not in found)
    return list(dict.fromkeys(found))


def compare(root: Path, base: str, rules: Mapping) -> dict:
    """What the branch changed against what `base` moved, both selected with the same `rules`.

    Each side is selected on the merged tree and on its own tip; `overlap` lists what both sides touch.
    Raises `GitError`, `OSError` or `Refusal` when a side cannot be read."""
    tree = merged_tree(root, base)
    texts = tree_texts(root, tree, [rules["suite_file"]])
    tree_files = tree_paths(root, tree)
    members = suite_members(texts[rules["suite_file"]], tree_files)
    nightly = nightly_files(texts[rules["suite_file"]])
    roots = rules["source_roots"]
    module_paths = {p: names[0] for p in tree_files if (names := module_names(p, roots))}
    texts.update(tree_texts(root, tree, [*members, *module_paths]))
    tips = {}
    for name, ref in (("branch", "HEAD"), ("moved", base)):
        try:
            own_members = suite_members(tree_texts(root, ref, [rules["suite_file"]])[rules["suite_file"]],
                                        tree_paths(root, ref))
        except ValueError:  # a tip that has no suite registers no member
            own_members = []
        tips[name] =(own_members, tree_texts(root, ref, own_members))
    references: dict[str, set[str]] = {}
    if rules["dotnet_tests"]:
        projects = [p for p in tree_files if p.endswith(".csproj")]
        for ref in (tree, "HEAD", base):
            for path, text in tree_texts(root, ref, projects).items():
                references.setdefault(path, set()).update(project_references(path, text))

    def merged(path: str) -> str:
        return texts.get(path, "")

    modules_text = {module: merged(path) for path, module in module_paths.items()}
    packages = {module: package_of(path, roots) for path, module in module_paths.items()}
    path_of = {module: path for path, module in module_paths.items()}
    sides = {}
    reach: dict[str, list[str]] = {}
    for name, moved in (("branch", False), ("moved", True)):
        changed = exact_changed_paths(root, base, moved=moved)
        own_members, own = tips[name]
        listed, new_files = rules.get("new_test_judges") or [], added_files(root, base, moved=moved)
        chosen = selection(changed, members, merged, source_roots=roots,
                           pairs=rules["pairs"], covers=rules["covers"],
                           cover_table=rules.get("cover_table"), build_globs=rules["build_when"],
                           judges=judges(new_files, members, listed, nightly))
        tip_chosen = selection(changed, own_members, lambda path: own.get(path, ""),
                               source_roots=roots, pairs=rules["pairs"],
                               covers=rules["covers"], cover_table=rules.get("cover_table"),
                               build_globs=rules["build_when"],
                               judges=judges(new_files, own_members, listed, nightly))
        chosen = {**chosen, "selected": [*chosen["selected"],
                                         *(m for m in tip_chosen["selected"] if m not in chosen["selected"])]}
        reached = reaching(changed, modules_text, roots, packages)
        reach[name] = [path_of[module] for module in reached if module in path_of]
        through = [m for m in dict.fromkeys([*members, *own_members]) if m not in chosen["selected"]
                   and (_imported(merged(m), package_of(m, roots))
                        | _imported(own.get(m, ""), package_of(m, roots))) & reached]
        chosen = {**chosen, "dependents": through}
        if rules["dotnet_tests"]:
            targets = dotnet_target_list(root, exact_changed_paths(root, base, moved=moved),
                                         rules.get("dotnet_inputs") or {})
            if targets:
                chosen = {**chosen, "dotnet": targets}
        sides[name] = chosen
    branch, moved = sides["branch"], sides["moved"]
    picked = {side: [*s["selected"], *s["dependents"], *s.get("dotnet", []),
                     *covered_projects(root, s.get("dotnet", []), references)]
              for side, s in sides.items()}
    overlap: list[str] = []
    for path in (*(p for p in branch["changed"] if p in moved["changed"]),
                 *(m for m in picked["branch"] if m in picked["moved"]),
                 *(p for p in branch["changed"] if p in picked["moved"]),
                 *(p for p in moved["changed"] if p in picked["branch"]),
                 *(p for p in branch["changed"] if p in reach["moved"]),
                 *(p for p in moved["changed"] if p in reach["branch"]),
                 *branch["full_because"], *moved["full_because"]):
        if path not in overlap:
            overlap.append(path)
    return {"branch": branch, "moved": moved, "overlap": overlap,
            "full": bool(branch["full"] or moved["full"])}


def _parse_mapping(parser: argparse.ArgumentParser, flag: str, shape: str,
                   values: Sequence[str]) -> dict[str, list[str]]:
    mapping: dict[str, list[str]] = {}
    for value in values:
        source, separator, target = value.partition("=")
        if not separator or not source or not target:
            parser.error(f"{flag} {value!r}: expected {shape}")
        mapping.setdefault(source, []).append(target)
    return mapping


def parse_pairs(parser: argparse.ArgumentParser, values: Sequence[str]) -> dict[str, list[str]]:
    return _parse_mapping(parser, "--pair", "SOURCE=TEST", values)


def parse_covers(parser: argparse.ArgumentParser, values: Sequence[str]) -> dict[str, list[str]]:
    return _parse_mapping(parser, "--cover", "SOURCE_GLOB=MEMBER_GLOB", values)


def _glob_list(group: object, key: str) -> list[str]:
    values = group.get(key) if isinstance(group, dict) else None
    if (not isinstance(values, list) or not values
            or not all(isinstance(v, str) and v for v in values)):
        raise ValueError(f"{key!r} must be a non-empty list of globs")
    return list(values)


def _table_group(group: object) -> dict[str, list[str]]:
    if not isinstance(group, dict) or set(group) != {"sources", "members"}:
        raise ValueError("a group is an object of exactly 'sources' and 'members'")
    return {"sources": _glob_list(group, "sources"), "members": _glob_list(group, "members")}


def parse_cover_table(parser: argparse.ArgumentParser, path: str) -> dict:
    """The table a `--cover-table` file holds; a usage error when it cannot be read or has another shape."""
    try:
        table = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        parser.error(f"--cover-table {path!r}: {error}")
    try:
        if not isinstance(table, dict) or set(table) != {"steps", "catch_all"}:
            raise ValueError("the table is an object of exactly 'steps' and 'catch_all'")
        if not isinstance(table["steps"], dict):
            raise ValueError("'steps' is an object of named groups")
        return {"steps": {str(name): _table_group(group) for name, group in table["steps"].items()},
                "catch_all": _table_group(table["catch_all"])}
    except ValueError as error:
        parser.error(f"--cover-table {path!r}: {error}")


class ExactEnv(dict):
    """An environment a launch gets whole, in place of the caller's plus an overlay."""


def default_execute(argv: list[str], cwd: Path, extra: Mapping[str, str] | None = None) -> int:
    if isinstance(extra, ExactEnv):
        return subprocess.run(argv, cwd=cwd, env=build_slot.dotnet_off(extra), pass_fds=build_slot.fds()).returncode
    env = {k: v for k, v in os.environ.items() if k not in OVERRIDE_ENVS}
    env.update(extra or {})
    return subprocess.run(argv, cwd=cwd, env=build_slot.dotnet_off(env), pass_fds=build_slot.fds()).returncode


def default_capture(argv: list[str], cwd: Path) -> tuple[int, str]:
    env = {k: v for k, v in os.environ.items() if k not in OVERRIDE_ENVS}
    result = subprocess.run(argv, cwd=cwd, env=env, stdout=subprocess.PIPE, text=True, pass_fds=build_slot.fds())
    return result.returncode, result.stdout


def parse_assignments(output: str) -> dict[str, str]:
    assignments: dict[str, str] = {}
    for line in output.splitlines():
        if not line.strip():
            continue
        name, separator, value = line.partition("=")
        if not separator or not name.isidentifier():
            raise ValueError(f"not a NAME=VALUE line: {line!r}")
        assignments[name] = value
    return assignments


def merge_reports(reports: Sequence[Mapping]) -> dict:
    """One timing report over the runs' reports: counts and times summed, rows slowest first."""
    rows = sorted((row for report in reports for row in report["timings"]),
                  key=lambda row: -row["seconds"])
    return {
        "version": REPORT_VERSION,
        "members": sum(report["members"] for report in reports),
        "passed": sum(report["passed"] for report in reports),
        "failed": sum(report["failed"] for report in reports),
        "jobs": max(report["jobs"] for report in reports),
        "wall_seconds": round(sum(report["wall_seconds"] for report in reports), 1),
        "member_seconds": sum(report["member_seconds"] for report in reports),
        "cpu_seconds": round(sum(report["cpu_seconds"] for report in reports), 1),
        "timings": rows,
    }


def report_scope(chosen: Mapping) -> list[str]:
    """The stderr lines naming the recipes or rows a selection matched and why it ran the whole tier."""
    lines: list[str] = []
    if chosen.get("matched"):
        by_path: dict[str, list[str]] = {}
        for match in chosen["matched"]:
            path, _, name = match.partition(": ")
            by_path.setdefault(path, []).append(name)
        lines.append("test-touched: matched " + "; ".join(
            f"{path}: {', '.join(names)}" for path, names in by_path.items()))
    if chosen.get("whole_because"):
        lines.append("test-touched: running the whole tier: " + "; ".join(chosen["whole_because"]))
    return lines


def _say(stream, line: str) -> None:
    print(line, file=stream, flush=True)


def _write_results(path: Path, parts: Sequence[Path], left_out: Sequence[tuple[str, float]] = ()) -> None:
    """Write the common results form of the runs' `parts` at `path`, with the `left_out` online-only members as
    `left_out: [{name, seconds, reason}]` beside `tests`; the file is written whole each run. A failure is said on stderr and never changes the
    checks' exit status, the missing timings being the only loss."""
    try:
        tests = [row for part in parts if part.is_file()
                 for row in json.loads(part.read_text(encoding="utf-8"))["tests"]]
        write_report(path, {"tests": tests, "left_out": [
            {"name": name, "seconds": seconds, "reason": "runs online only"} for name, seconds in left_out]})
    except (OSError, ValueError, KeyError, TypeError) as error:
        _say(sys.stderr, f"test-touched: cannot write the results {path}: {error}")


def main(argv: Sequence[str] | None = None, *,
         execute: Callable[..., int] | None = None,
         capture: Callable[[list[str], Path], tuple[int, str]] | None = None,
         dotnet_tools: Callable[[Path], str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="touched-tests")
    parser.add_argument("--base", required=True)
    parser.add_argument("--root", default=None)
    parser.add_argument("--source-root", action="append", default=[])
    parser.add_argument("--pair", action="append", default=[])
    parser.add_argument("--cover", action="append", default=[])
    parser.add_argument("--cover-table", default=None)
    parser.add_argument("--new-test-judges", default=None)
    parser.add_argument("--suite-file", default="justfile")
    parser.add_argument("--recipes", action="append", default=[])
    parser.add_argument("--rows", action="append", default=[])
    parser.add_argument("--build-when", action="append", default=[])
    parser.add_argument("--online-only", action="append", default=[])
    parser.add_argument("--online-only-file", action="append", default=[])
    parser.add_argument("--timings", default=None)
    parser.add_argument("--build-command", default=None)
    parser.add_argument("--env-from", action="append", default=[])
    parser.add_argument("--env-after-build", action="append", default=[])
    parser.add_argument("--member-env", action="append", default=[])
    parser.add_argument("--results", default=None)
    parser.add_argument("--dotnet-tests", action="store_true")
    parser.add_argument("--dotnet-input", action="append", default=[])
    args = parser.parse_args(argv)
    dotnet_inputs = _parse_mapping(parser, "--dotnet-input", "SOURCE_GLOB=TEST_PROJECT", args.dotnet_input)
    pairs = parse_pairs(parser, args.pair)
    covers = parse_covers(parser, args.cover)
    cover_table = parse_cover_table(parser, args.cover_table) if args.cover_table else None
    listed_judges = parse_judges(parser, args.new_test_judges) if args.new_test_judges else None
    if args.build_when and not args.build_command:
        parser.error("--build-when needs --build-command")
    env_commands = _parse_mapping(parser, "--env-from", "MEMBER=CMD", args.env_from)
    if env_commands and not args.build_command:
        parser.error("--env-from needs --build-command")
    for member, commands in env_commands.items():
        if len(commands) > 1:
            parser.error(f"--env-from names {member!r} twice")
    after_build = _parse_mapping(parser, "--env-after-build", "NAME=CMD", args.env_after_build)
    for name, commands in after_build.items():
        if len(commands) > 1:
            parser.error(f"--env-after-build names {name!r} twice")
    member_envs: list[tuple[str, str, str]] = []
    for value in args.member_env:
        glob, _, rest = value.partition("=")
        name, separator, command = rest.partition("=")
        if not glob or not separator or not command or not name.isidentifier():
            parser.error(f"--member-env {value!r}: expected GLOB=NAME=CMD")
        if any(name == earlier for _, earlier, _ in member_envs):
            parser.error(f"--member-env names {name!r} twice")
        member_envs.append((glob, name, command))
    run = execute or default_execute
    capture_output = capture or default_capture
    root = Path(args.root) if args.root else Path.cwd()
    online_only = list(args.online_only)
    for file in args.online_only_file:
        try:
            online_only += load_online_only(root / file)
        except (OSError, UnicodeDecodeError, ValueError) as error:
            parser.error(f"--online-only-file {file!r}: {error}")
    timings_path = root / (args.timings or TIMINGS_FILE)
    try:
        if not isinstance(json.loads(timings_path.read_text(encoding="utf-8")), dict):
            raise ValueError("not a JSON object")
    except (OSError, UnicodeDecodeError, ValueError) as error:
        parser.error(f"--timings {str(timings_path)!r}: {error}")
    timings = load_timings(timings_path)
    base = os.environ.get(BASE_ENV) or args.base
    added: list[str] | None = None
    if os.environ.get(MEMBERS_ENV):
        try:
            added = json.loads(os.environ[MEMBERS_ENV])
        except ValueError:
            added = None
        if not isinstance(added, list) or not all(isinstance(m, str) for m in added):
            _say(sys.stderr, f"test-touched: {MEMBERS_ENV} is not a JSON list of strings")
            return 2
    try:
        changed = changed_paths(root, base)
        exact = exact_changed_paths(root, base)
        new_files = added_files(root, args.base) if listed_judges else []  # the integration base, never the retry's
    except (GitError, OSError) as error:
        _say(sys.stderr, str(error))
        return 2

    def read(path: str) -> str:
        try:
            return (root / path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return ""

    members = suite_members(read(args.suite_file), root)
    fork = merge_base(root, base)
    tree = tree_files(root)
    tables = [recipe_change(path, committed(root, fork, path), committed(root, "HEAD", path), tree)
              for path in args.recipes if path in changed]
    tables += [row_change(path, committed(root, fork, path), committed(root, "HEAD", path))
               for path in args.rows if path in changed]
    chosen = selection(changed, members, read, source_roots=args.source_root, pairs=pairs,
                       covers=covers, cover_table=cover_table, exact=exact, build_globs=args.build_when,
                       tables=tables,
                       judges=judges(new_files, members, listed_judges or [], nightly_files(read(args.suite_file))))
    exact_members = (set(exact) & set(members)) - set(chosen["selected"])
    if exact_members:  # git quotes a non-ASCII name in the lines above; a member compares by its exact name
        chosen["selected"] = [m for m in members if m in exact_members or m in chosen["selected"]] + [
            t for t in chosen["selected"] if t not in members]
    chosen["unmatched"] = unmatched_globs(cover_table, tree) if cover_table else []
    if chosen["unmatched"]:
        _say(sys.stderr, "test-touched: no file matches the cover-table glob(s): "
                         + " ".join(chosen["unmatched"]))
    if added is not None:
        targets = {t for tests in pairs.values() for t in tests}  # a pair's target may lie outside the suite
        wanted = {m for m in added if m in members or m in targets} | set(chosen["selected"])
        chosen["selected"] = [m for m in members if m in wanted] + [
            t for t in dict.fromkeys([*chosen["selected"], *added]) if t not in members and t in wanted]
    edited = (set(exact) & set(members)) | set(added or [])  # a retry's carried members are its failures
    chosen["selected"], left_out = budgeted_split(chosen, members, online_only, edited, timings)  # once, after every merge
    dotnet_targets: list[str] = []
    if args.dotnet_tests:
        try:
            dotnet_targets = dotnet_target_list(root, exact, dotnet_inputs)
        except OSError as error:
            _say(sys.stderr, f"test-touched: cannot list the .NET projects: {error}")
            return 2
        except Refusal as refusal:
            _say(sys.stderr, f"test-touched: {refusal.reason}")
            return 1
        if dotnet_targets:
            chosen = {**chosen, "dotnet": dotnet_targets}
    target = os.environ.get(SELECTION_ENV)
    if target:
        rules = {"build_when": args.build_when, "covers": covers,
                 "dotnet_inputs": dotnet_inputs,
                 "dotnet_tests": args.dotnet_tests, "pairs": pairs,
                 "source_roots": args.source_root, "suite_file": args.suite_file}
        if cover_table is not None:
            rules["cover_table"] = cover_table
        if listed_judges is not None:
            rules["new_test_judges"] = listed_judges
        held = {} if added is None else {"members": added}
        document = json.dumps({"base": base, **chosen, **held, "rules": rules}, sort_keys=True,
                              separators=(",", ":")) + "\n"
        try:
            Path(target).write_text(document, encoding="utf-8")
        except OSError as error:
            _say(sys.stderr, f"test-touched: cannot write the selection to {target}: {error}")

    for line in report_scope(chosen):
        _say(sys.stderr, line)
    if left_out:
        _say(sys.stderr, f"test-touched: left out {len(left_out)} online-only over the {ONLINE_ONLY_BUDGET_SECONDS} s "
                         "budget: " + ", ".join(f"{name} ({seconds:g} s, runs online only)" for name, seconds in left_out))
    built = bool(chosen["full_because"])
    if built:
        _say(sys.stderr, f"test-touched: building with {args.build_command}: "
                         f"{chosen['full_because'][0]} changed")
        code = run(shlex.split(args.build_command), root)
        if code != 0:
            return code
    selected = chosen["selected"]
    if not selected and not dotnet_targets:
        if args.results:
            _write_results(root / args.results, [], left_out)
        _say(sys.stdout, f"test-touched: no suite member is touched by {base}...HEAD")
        return 0
    prepared: dict[str, dict[str, str]] = {}
    for member in selected:
        if member not in env_commands:
            continue
        if not built:
            _say(sys.stderr, f"test-touched: building with {args.build_command}: "
                             f"{member} needs its build environment")
            code = run(shlex.split(args.build_command), root)
            if code != 0:
                return code
            built = True
        code, output = capture_output(shlex.split(env_commands[member][0]), root)
        if code != 0:
            return code
        try:
            prepared[member] = parse_assignments(output)
        except ValueError as error:
            _say(sys.stderr, f"test-touched: {env_commands[member][0]}: {error}")
            return 2
    member_values: dict[int, str] = {}
    skipped: set[str] = set()
    for index, (glob, name, command) in enumerate(member_envs):
        matching = [m for m in selected if m not in skipped and fnmatch.fnmatch(m, glob)]
        if not matching or os.environ.get(name):  # an empty value is no value: the dispatcher rejects it
            continue
        try:
            code, output = capture_output(shlex.split(command), root)
        except OSError as error:  # a missing or non-executable program: skip, never abort the other members
            code, output, launch_error = 1, "", f"could not start: {error}"
        else:
            launch_error = ""
        if code == 0 and output.strip():
            member_values[index] = output.strip()
            continue
        reason = launch_error or (f"exited {code}" if code else "printed nothing")
        _say(sys.stderr, f"test-touched: skipped {len(matching)}: {name} is unavailable "
                         f"({command} {reason}): {' '.join(matching)}")
        skipped.update(matching)
    selected = [m for m in selected if m not in skipped]  # all skipped: no run starts and the results stay empty

    def member_variables(member: str) -> dict[str, str]:
        return {member_envs[index][1]: value for index, value in member_values.items()
                if fnmatch.fnmatch(member, member_envs[index][0])}

    shared: dict[str, str] = {}
    if selected:
        # After the build, which can create or replace what these commands read; a variable already set is kept.
        for name, commands in after_build.items():
            if name in os.environ:
                continue
            code, output = capture_output(shlex.split(commands[0]), root)
            if code != 0:
                return code
            if output.strip():
                shared[name] = output.strip()
        _say(sys.stderr, f"test-touched: running {len(selected)}: {' '.join(selected)}")
    runner = [sys.executable, "-m", "agent_tools.delivery.suite_runner"]
    groups: dict[tuple[tuple[str, str], ...], list[str]] = {}
    for member in selected:
        if member not in prepared:
            groups.setdefault(tuple(sorted({**shared, **member_variables(member)}.items())), []).append(member)
    launches: list[tuple[list[str], dict[str, str] | None]] = [
        (members_run, dict(extra) or None) for extra, members_run in groups.items()]
    launches.extend(([member], {**shared, **member_variables(member), **prepared[member]})
                    for member in selected if member in prepared)
    report_value = os.environ.get(REPORT_ENV, "")
    merging = bool(report_value) and len(launches) > 1
    results: list[int] = []
    with tempfile.TemporaryDirectory(prefix="touched-tests-report-") as scratch:
        parts: list[Path] = []
        result_parts: list[Path] = []
        for index, (members_run, extra) in enumerate(launches):
            argv_run = [*runner, *members_run]
            if args.results:
                result_parts.append(Path(scratch) / f"{index}-results.json")
                argv_run = [*runner, "--results", str(result_parts[-1]), *members_run]
            if merging:
                parts.append(Path(scratch) / f"{index}.json")
                extra = {**(extra or {}), REPORT_ENV: str(parts[-1])}
            results.append(run(argv_run, root) if extra is None
                           else run(argv_run, root, extra))
        written = [json.loads(part.read_text(encoding="utf-8"))
                   for part in parts if part.is_file()]
        if written:
            write_report(root / report_value, merge_reports(written))
        if args.results:
            _write_results(root / args.results, result_parts, left_out)
    if dotnet_targets:
        try:
            tools = (dotnet_tools or tools_directory)(root)
        except Refusal as refusal:
            _say(sys.stderr, f"test-touched: .NET tools unavailable ({refusal.reason})")
            results.append(2)
        else:
            for dotnet_target in dotnet_targets:
                _say(sys.stderr, f"test-touched: dotnet test {dotnet_target}")
                results.append(run([f"{tools}/dotnet", "test", dotnet_target], root,
                                   ExactEnv(child_env(tools))))
    return next((code for code in results if code != 0), 0)

if __name__ == "__main__":
    sys.exit(main())
