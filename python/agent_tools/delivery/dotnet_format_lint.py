"""The `dotnet-format` lint member: the .NET sources are formatted (ADR-delivery-012).

Usage: `python -m agent_tools.delivery.dotnet_format_lint --root <absolute directory> [--prepare]`

`just lint` runs this module as its last member (`agent_tools.delivery.verification_command`).
It reads the .NET sources under `<root>/dotnet` (`agent_tools.delivery.dotnet_solution`)
and runs `dotnet format <solution> --verify-no-changes` over the one solution there.

Discovery. A source is a regular file whose name ends `.cs`, `.csproj`, `.slnx` or
`.sln`, found without following a symlink and outside any directory named `bin` or
`obj`. When `<root>/dotnet` is itself linked, nothing under it is read. A linked
directory is not entered, and a linked file or a name that is not a regular file is not
a source. With no source the command prints `dotnet-format-lint: no .NET sources under
dotnet/` on stdout, exits 0 and starts no child. With sources, the solution is the one
direct child of `<root>/dotnet` with a `.slnx` or `.sln` suffix that is a regular file
and not a link: none prints `dotnet-format-lint: no_solution` and several print
`dotnet-format-lint: several_solutions`, each on stderr with exit 1, before any child
starts.

Completeness. `dotnet format <solution>` reads only the projects the solution lists, so a
discovered source it would never read must fail the check: a `.csproj` the solution does not
list, or a `.cs` with no listed project in its directory or above it (a solution that cannot be
parsed lists none). That prints `dotnet-format-lint: projects_outside_solution (<paths>)`,
the paths relative to the root and comma separated, on stderr, exits 1 and starts no child.
A directory or file under `<root>/dotnet` that cannot be read prints `dotnet-format-lint:
discovery_failed (<reason>)` on stderr and exits 2; it is never read as empty.

Tools. The SDK is the `<root>#agent-platform.dotnet-tools` build, a passthru of the
platform package in no launcher's closure, so it is built only when a lint judges .NET
sources and the `agent-platform` package stays free of it. It is cached under
`<HOME>/.cache/agent-platform/dotnet-tools/<key>`. The key is a SHA-256 over the attribute
and the bytes of `flake.nix`, `flake.lock` and `lib/agent-tools.nix`, the files the
attribute's evaluation reads. A link there that leads to an executable `bin/dotnet` (the
literal path, never searched as a `PATH`) is used and no `nix` runs. Otherwise the lint
takes an exclusive lock on `.lock` in that directory, looks again, and runs `nix build
--out-link <that path> --print-out-paths <root>#agent-platform.dotnet-tools` from the root
with stdin closed; the out-link is a garbage-collector root, so after a build every other
key-named link in that directory is removed and a superseded SDK is no longer one, the
lock keeping two runs from removing each other's link. Pruning keeps the key of every live worktree
(issue 2642): the lint runs `git worktree list --porcelain` from the root with stdin closed and a timeout,
computes `cache_key` for each listed path whose key inputs can be read, and removes only key-named links outside
that set and the built key; a root outside git, or a git that fails, keeps only the built key. A link of another
name is kept, a link already gone is skipped, and a link that cannot be removed is `tools_unavailable`
and takes the new link away again, so the next run builds and prunes again. The build must
print exactly one absolute path whose `bin` holds an executable `dotnet`. When `VERIFY_SLOT_DOING`
names a doing log (`agent_tools.delivery.bound_doing`, issue 2642), the lint notes the cache lock
(`waiting` before it takes it, `taken` once held, `released` after) and the build (`running` before
nix starts, `ended` after), so a bounded `verify-slot` run that ends at its bound says what the lint
waited on or built; nothing is noted when it is unset.

Modes (issue 2642). A bounded command's tools are built before its bound starts, so the lint has three
modes. An unbounded run (`VERIFY_SLOT_BOUND_SECONDS` unset or empty) is the build above, unchanged.
`--prepare` runs discovery as before and then gets the tools without running the formatter. It only
prepares: a refusal of discovery or of the tools (every `Refusal` and `discovery_failed`) is printed as in
any run but exits 0, so the finding stays with the bounded member (which reaches the same refusal, or
`tools_unprepared`) and the other members of the verification command still run; only the no-slot exit 75
below stops a prepare. A link hit,
read without the lock, exits 0 at once and starts no `nix`; a miss first takes one of the host's build
slots (`build_slot.hold`, waiting at most `BUILD_SLOT_WAIT_SECONDS`; when none comes free it prints
`build_slot.NO_SLOT_LINE` and exits 75, `build_slot.NO_SLOT_EXIT`) and then takes the cache lock,
looks again, builds and prunes, so the SDK link is published by the prepare (a host with no declared
`build_slots`, or an unusable declaration, takes no slot). A bounded run, one run by `verify-slot` under a
bound (`verify_slot.BOUND_ENV` set), only reads the link: a hit is used, and a miss prints
`dotnet-format-lint: tools_unprepared` on stderr and exits 2 without opening the lock or starting `nix`,
so it never waits on the SDK lock and never builds. `--prepare` wins over the bound variable.

A `HOME` that is not absolute, an unreadable key input,
a cache directory that cannot be created, or any other build outcome prints
`dotnet-format-lint: tools_unavailable` on stderr and exits 2. An input the attribute
gains outside those three files must join the key.

The run. `dotnet format <solution> --verify-no-changes` runs the tools directory's `dotnet`
by its absolute path, under the command name `dotnet`, from `<root>/dotnet` with stdin closed and output inherited, on a `PATH` that is the
tools directory alone and an environment of only that `PATH`, the caller's `HOME` and
`TMPDIR` (so MSBuild's and NuGet's temporary files stay in the caller's temporary
directory), `LANG` `C` and settings that switch off telemetry, first-run work and every
build node that would outlive the run. Exit 0 prints `dotnet-format-lint: passed` and
exits 0. Exit 2, the formatter's verdict, prints `dotnet-format-lint: dotnet format
would change files` on stderr and exits 1. Any other exit N, a process that cannot
start or one that runs past 900 seconds prints `dotnet-format-lint: dotnet_failed
(exit N)` (`(cannot start)`, `(timeout)`) and exits 2.

A `--root` that is relative or not a directory prints `dotnet-format-lint: --root must
be an absolute directory: <value>` and exits 2.
"""

import argparse
import contextlib
import fcntl
import hashlib
import os
import re
import stat
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from xml.etree import ElementTree

from agent_tools.delivery import bound_doing, host_admission
from agent_tools.delivery.dotnet_solution import SOLUTION_ROOT
from agent_tools.delivery.promotion_schema import symlinked_component
from agent_tools.delivery.verify_slot import BOUND_ENV
from agent_tools.hosts import build_slot

COMMAND = "dotnet-format-lint"
TOOLS_ATTRIBUTE = "agent-platform.dotnet-tools"
KEY_INPUTS = ("flake.nix", "flake.lock", "lib/agent-tools.nix")
CACHE_PARTS = (".cache", "agent-platform", "dotnet-tools")
KEY_NAME = re.compile("[0-9a-f]{64}")
LOCK_NAME = ".lock"
SOURCE_SUFFIXES = (".cs", ".csproj", ".slnx", ".sln")
SOLUTION_SUFFIXES = (".slnx", ".sln")
IGNORED_DIRECTORIES = frozenset({"bin", "obj"})
SLN_PROJECT = re.compile(r'^Project\("[^"]*"\)\s*=\s*"[^"]*"\s*,\s*"([^"]+)"', re.MULTILINE)
TIMEOUT_SECONDS = 900
GIT_TIMEOUT_SECONDS = 30
BUILD_SLOT_WAIT_SECONDS = 600
CHECK_FAILED_EXIT = 2
FIXED_ENV = {
    "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
    "DOTNET_NOLOGO": "1",
    "DOTNET_SKIP_FIRST_TIME_EXPERIENCE": "1",
    "MSBUILDDISABLENODEREUSE": "1",
    "DOTNET_CLI_USE_MSBUILD_SERVER": "0",
    "LANG": "C",
}


class Refusal(Exception):
    def __init__(self, reason: str, detail: str = ""):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


def _is_regular(path: Path) -> bool:
    return stat.S_ISREG(os.lstat(path).st_mode)


def _raise(error: OSError) -> None:
    raise error


def sources(root: Path) -> list[Path]:
    """The .NET source files under `<root>/dotnet`, never through a link.

    A directory or file that cannot be read raises its `OSError`: it is never read as empty.
    """
    base = root / SOLUTION_ROOT
    if symlinked_component(root, SOLUTION_ROOT) is not None or not base.is_dir():
        return []
    found: list[Path] = []
    for directory, names, files in os.walk(base, followlinks=False, onerror=_raise):
        names[:] = sorted(n for n in names if n not in IGNORED_DIRECTORIES)
        found.extend(
            path for path in (Path(directory) / f for f in sorted(files))
            if path.name.endswith(SOURCE_SUFFIXES) and _is_regular(path))
    return found


def solution(root: Path) -> Path:
    """The one solution file directly in `<root>/dotnet`."""
    base = root / SOLUTION_ROOT
    found = sorted(
        path for path in base.iterdir()
        if path.name.endswith(SOLUTION_SUFFIXES) and not path.is_symlink() and path.is_file())
    if not found:
        raise Refusal("no_solution")
    if len(found) > 1:
        raise Refusal("several_solutions")
    return found[0]


def listed_projects(chosen: Path) -> set[Path]:
    """The `.csproj` files the solution `chosen` lists, as normalised absolute paths.

    A `.slnx` lists `Project` `Path` attributes, a `.sln` the second field of `Project(...)` lines;
    a `.sln` solution folder or an unreadable solution lists none.
    """
    try:
        text = chosen.read_text("utf-8")
        if chosen.suffix == ".slnx":
            names = [e.get("Path", "") for e in ElementTree.fromstring(text).iter("Project")]
        else:
            names = SLN_PROJECT.findall(text)
    except (OSError, UnicodeDecodeError, ElementTree.ParseError):
        return set()
    return {Path(os.path.normpath(chosen.parent / name.replace("\\", "/")))
            for name in names if name.endswith(".csproj")}


def outside_solution(root: Path, chosen: Path, found: Sequence[Path]) -> list[Path]:
    """The sources `dotnet format <solution>` never reads: it reads only the listed projects.

    A `.csproj` the solution does not list is outside, and so is a `.cs` with no listed
    project in its own directory or above it.
    """
    projects = listed_projects(chosen)
    directories = {project.parent for project in projects}
    base = root / SOLUTION_ROOT

    def covered(path: Path) -> bool:
        if path.name.endswith(".csproj"):
            return path in projects
        if not path.name.endswith(".cs"):
            return True
        return any(parent in directories for parent in (path.parent, *path.parent.parents)
                   if parent == base or base in parent.parents)

    return [path for path in found if not covered(path)]


def cache_key(root: Path) -> str:
    """The SHA-256 hex digest over the attribute and the bytes of every `KEY_INPUTS` file.

    Raises `OSError` when a key input cannot be read.
    """
    digest = hashlib.sha256(TOOLS_ATTRIBUTE.encode())
    for name in KEY_INPUTS:
        data = (root / name).read_bytes()
        digest.update(name.encode() + b"\0" + str(len(data)).encode() + b"\0" + data)
    return digest.hexdigest()


def _has_dotnet(tools: str) -> bool:
    """Whether the literal path `<tools>/dotnet` is an executable file.

    The path is never searched as a `PATH`, so a `:` in `tools` is part of a name.
    """
    executable = f"{tools}/dotnet"
    return os.path.isfile(executable) and os.access(executable, os.X_OK)


def cached_tools(link: Path) -> str | None:
    """`<target>/bin` when `link` is a symlink to an absolute target holding `dotnet`."""
    try:
        target = os.readlink(link) if os.path.islink(link) else ""
    except OSError:
        return None
    if not os.path.isabs(target) or not _has_dotnet(f"{target}/bin"):
        return None
    return f"{target}/bin"


@contextlib.contextmanager
def _locked(cache: Path):
    """Hold an exclusive lock on the cache directory, so publishing and pruning never interleave."""
    path = str(cache / LOCK_NAME)
    try:
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        raise Refusal("tools_unavailable") from None
    bound_doing.note(bound_doing.LOCK, path, bound_doing.WAITING)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
        except OSError:
            raise Refusal("tools_unavailable") from None
        bound_doing.note(bound_doing.LOCK, path, bound_doing.TAKEN)
        yield
    finally:
        os.close(descriptor)
        bound_doing.note(bound_doing.LOCK, path, bound_doing.RELEASED)


def live_keys(root: Path) -> frozenset[str]:
    """The cache key of every worktree `git worktree list --porcelain` lists from `root`.

    The command runs from `root` with stdin closed and at most `GIT_TIMEOUT_SECONDS`. A listed path whose key
    inputs cannot be read is skipped; a `root` outside git, or a git that fails, lists none."""
    try:
        done = subprocess.run(
            ["git", "worktree", "list", "--porcelain"], cwd=root, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=GIT_TIMEOUT_SECONDS)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return frozenset()
    if done.returncode != 0:
        return frozenset()
    keys = set()
    for line in done.stdout.splitlines():
        if line.startswith("worktree "):
            with contextlib.suppress(OSError):
                keys.add(cache_key(Path(line.removeprefix("worktree "))))
    return frozenset(keys)


def prune(cache: Path, keep: frozenset[str]) -> None:
    """Remove every key-named symlink in `cache` that is not in `keep`, each one a garbage-collector root.

    A link of another name is kept and one already gone is skipped. Any other
    `OSError` is `tools_unavailable`.
    """
    try:
        with os.scandir(cache) as entries:
            stale = [entry.name for entry in entries
                     if entry.is_symlink() and KEY_NAME.fullmatch(entry.name)
                     and entry.name not in keep]
        for name in stale:
            try:
                os.unlink(cache / name)
            except FileNotFoundError:
                continue
    except OSError:
        raise Refusal("tools_unavailable") from None


def _build_slot():
    """Hold one of the host's build slots for the block, waiting at most `BUILD_SLOT_WAIT_SECONDS`.

    A host with no declared `build_slots`, or an unusable declaration, has no bound and takes none;
    `build_slot.NoBuildSlot` is raised when none comes free."""
    try:
        count = build_slot.declared()
    except host_admission.DeclarationError:
        count = None
    return build_slot.hold(
        count, on_wait=lambda: print(build_slot.WAITING_LINE.format(count=count), file=sys.stderr, flush=True),
        on_waited=lambda: None, wait_limit=BUILD_SLOT_WAIT_SECONDS, exit_on_sigterm=True)


def tools_directory(root: Path, prepare: bool = False) -> str:
    """The `bin` directory of the .NET tools, cached by key, when it holds an executable `dotnet`.

    A link hit is used without the lock. A miss is built under the cache lock, in a build slot when
    `prepare`; a bounded run (`BOUND_ENV` set) that is not `prepare` refuses with `tools_unprepared`
    instead, without opening the lock."""
    home = os.environ.get("HOME")
    if not home or not os.path.isabs(home):
        raise Refusal("tools_unavailable")
    try:
        key = cache_key(root)
    except OSError:
        raise Refusal("tools_unavailable") from None
    cache = Path(home).joinpath(*CACHE_PARTS)
    link = cache / key
    cached = cached_tools(link)
    if cached is not None:
        return cached
    if prepare:
        with _build_slot():
            return _publish(root, cache, link, key)
    if os.environ.get(BOUND_ENV):
        raise Refusal("tools_unprepared")
    return _publish(root, cache, link, key)


def _publish(root: Path, cache: Path, link: Path, key: str) -> str:
    """Build the tools under the cache lock, looking at the link again once it is held."""
    try:
        cache.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise Refusal("tools_unavailable") from None
    with _locked(cache):
        cached = cached_tools(link)
        if cached is not None:
            return cached
        target = f"{root}#{TOOLS_ATTRIBUTE}"
        bound_doing.note(bound_doing.BUILD, target, bound_doing.RUNNING)
        try:
            return _build(root, cache, link, key)
        finally:
            bound_doing.note(bound_doing.BUILD, target, bound_doing.ENDED)


def _build(root: Path, cache: Path, link: Path, key: str) -> str:
    """Build into `link` and prune the other keys, the cache lock held.

    A failed prune takes the new link away again, so the next run builds and prunes again
    instead of counting the new key a hit with the superseded root still in place.
    """
    argv = ["nix", "--extra-experimental-features", "nix-command flakes", "build",
            "--out-link", str(link), "--print-out-paths", f"{root}#{TOOLS_ATTRIBUTE}"]
    try:
        done = subprocess.run(
            argv, cwd=root, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=TIMEOUT_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        raise Refusal("tools_unavailable") from None
    lines = done.stdout.splitlines()
    if done.returncode != 0 or len(lines) != 1 or not os.path.isabs(lines[0]):
        raise Refusal("tools_unavailable")
    tools = f"{lines[0]}/bin"
    if not _has_dotnet(tools):
        raise Refusal("tools_unavailable")
    try:
        prune(cache, live_keys(root) | {key})
    except Refusal:
        with contextlib.suppress(OSError):
            os.unlink(link)
        raise
    return tools


def format_argv(solution: Path) -> list[str]:
    return ["dotnet", "format", str(solution), "--verify-no-changes"]


def child_env(tools: str) -> dict[str, str]:
    env = {"PATH": tools, "HOME": os.environ.get("HOME", "")}
    if "TMPDIR" in os.environ:
        env["TMPDIR"] = os.environ["TMPDIR"]
    return {**env, **FIXED_ENV}


def _say(stream, line: str) -> None:
    print(f"{COMMAND}: {line}", file=stream, flush=True)


def _say_raw(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


def run(root: Path, prepare: bool = False) -> int:
    try:
        found = sources(root)
        if not found:
            _say(sys.stdout, f"no .NET sources under {SOLUTION_ROOT}/")
            return 0
        chosen = solution(root)
        stray = outside_solution(root, chosen, found)
        if stray:
            raise Refusal("projects_outside_solution", ", ".join(
                path.relative_to(root).as_posix() for path in stray))
        tools = tools_directory(root, prepare)
        if prepare:
            return 0
    except build_slot.NoBuildSlot:
        _say_raw(build_slot.NO_SLOT_LINE.format(limit=BUILD_SLOT_WAIT_SECONDS))
        return build_slot.NO_SLOT_EXIT
    except Refusal as refusal:
        _say(sys.stderr, f"{refusal.reason} ({refusal.detail})" if refusal.detail
             else refusal.reason)
        if prepare:
            return 0
        return 1 if refusal.reason in (
            "no_solution", "several_solutions", "projects_outside_solution") else 2
    except OSError as error:
        _say(sys.stderr, f"discovery_failed ({error.strerror or type(error).__name__})")
        return 0 if prepare else 2
    try:
        code = subprocess.run(
            format_argv(chosen), executable=f"{tools}/dotnet", cwd=root / SOLUTION_ROOT,
            env=child_env(tools),
            stdin=subprocess.DEVNULL, timeout=TIMEOUT_SECONDS).returncode
    except OSError:
        _say(sys.stderr, "dotnet_failed (cannot start)")
        return 2
    except subprocess.TimeoutExpired:
        _say(sys.stderr, "dotnet_failed (timeout)")
        return 2
    if code == 0:
        _say(sys.stdout, "passed")
        return 0
    if code == CHECK_FAILED_EXIT:
        _say(sys.stderr, "dotnet format would change files")
        return 1
    _say(sys.stderr, f"dotnet_failed (exit {code})")
    return 2


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=COMMAND)
    parser.add_argument("--root", required=True)
    parser.add_argument("--prepare", action="store_true")
    args = parser.parse_args(argv)
    root = Path(args.root)
    if not root.is_absolute() or not root.is_dir():
        _say(sys.stderr, f"--root must be an absolute directory: {args.root}")
        return 2
    return run(root, args.prepare)


if __name__ == "__main__":
    sys.exit(main())
