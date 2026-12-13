"""look-shoot (issue 2169): shoot a look's before and after pictures with the project's screenshot command.

A project that declares `bindings.workflow.screenshot` (`{command, output}`) names a command of
`bindings.commands` that writes PNG files into the repository-relative folder `output`. Every call
prints one JSON object on one stdout line with a `verdict`. Exit 0 for `shot`, `failed` and `none`,
1 for `error`, 2 for usage.

    look-shoot shoot --repo-root <path> --integration-branch <name> --head <sha> --run-dir <path> --states <a,b>
    look-shoot ready --repo-root <path> --states <a,b>

`ready` (issue 2707) prints `{"verdict": "ready"}` when `shoot` has something to shoot, else `{"verdict": "none"}`: it holds
no build slot, so the procedure asks it before the heavy `shoot` step and a look with nothing to shoot never waits for a slot.

1. With no screenshot binding, or an empty or absent `--states`, `shoot` prints `{"verdict": "none"}` before any
   checkout. `--states` (issue 2707) names the look's page states, issue order, comma-joined: one or two names
   of the form `[a-z0-9][a-z0-9-]*`; a name that breaks the pattern, a repeated name or more than two names is a usage error
   (exit 2). Both runs get `LOOK_STATES=<a,b>` in their environment, whether or not the entry's `env` declares
   it. The recipe's side: it writes one `<state>-<width>.png` per state and width into `output`, exits 0, and
   writes no picture for a state it does not know.
2. Otherwise it runs the command twice, for `before` (the integration branch tip: `origin/<name>`
   when the remote-tracking ref exists, else the local branch) and then `after` (`--head`). Each run
   is in its own throwaway checkout, `<run-dir>/look/checkout-<sha>`, made with
   `git worktree add --detach --force`, so the project's own worktree is never touched. A checkout a
   killed run left there is removed first, and the checkout is always removed on exit
   (`worktree remove --force`); no other worktree registration is pruned.
3. In a checkout `output` is refused when the commit tracks files under it or when it, or a
   folder above it inside the checkout, is a symbolic link (before it is removed and after the
   command ran); it is removed and created again, so only files this run writes are read. A
   command that removed `output` fails the shoot. The command runs with its argv, its `cwd` moved
   from the project root onto the checkout, stdin closed, only the environment variable names its
   entry declares (and `PATH`, `HOME`, `LANG`, `TMPDIR`) passed through, and `RUN_SECONDS` as its
   bound.
   A before run that wrote no `.png` while the after run wrote some is no failure (issue 2707): the look is
   after-only, `before/` is an empty folder, and there is no `before` item. Runs that both wrote pictures, no
   file name in both, fail the shoot naming the files: no card can carry them, and none has its before.
4. A run's pictures are the regular `*.png` files the run left in `output`, sorted by name. The
   pair is the first file name both runs wrote (a `<state>-<width>.png`, so one state at one width):
   it is kind `before` in the before run and kind `after` in the after run, and every
   other file kind `picture` (the before run's, then the after run's). With no name in common (issue 2707) there is no `before` item:
   the after run's first file is kind `after` and every other file kind `picture`; the look is after-only, a state new at the head, and
   `shoot` gives it only when the before run wrote none (else it fails). They are copied, before the
   checkout is removed, into `<run-dir>/look/<head>/{before,after}/`, which replaces any earlier
   `<run-dir>/look/<head>/` whole and never merges with it.
5. It prints `{"verdict": "shot", "look": {"head", "pictures": [{"kind", "path", "id"}]}}`, each path
   absolute and each `id` (issue 2707) the sha256 of that picture's bytes, the id the console gives the file once uploaded, which
   the console reads a look card's pictures against (`shot_pictures`(run_dir, head)` lists a folder `shoot` left the same way, for `look-approval rematch`, with the ids `shoot` recorded in the folder's `ids.json`, never a hash of the files again: a file replaced since, or a folder with no record, is refused as `Replaced`). A run that cannot give a picture prints `{"verdict": "failed", "look": {"head",
   "reason"}}` and no `pictures`, and leaves `look/<head>/` as it was. A run fails when the
   command exits non-zero or times out, the after run wrote no `.png` (or neither run did: "the before run wrote no PNG"), wrote a `.png` the console would refuse
   (`console.pictures.checked_png`) or over `MAX_BYTES`, left no readable `output`, or the runs wrote more than `MAX_PICTURES` pictures in all, or `output` holds
   tracked files at the commit. Every check runs before any copy, and no picture is dropped. A refusal of the contract or a git failure is
   `{"verdict": "error"}`.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from agent_tools.console import pictures
from agent_tools.delivery import never_rise
from agent_tools.delivery.look_marker import STATE_NAME, STATES_LIMIT  # the grammar `look-lint` checks: one owner
from agent_tools.hosts import build_slot
from agent_tools.project_contract import resolve_project

RUN_SECONDS = 900
# What one look card holds: pinned equal to `console.sprints.MAX_PICTURES` and
# `console.pictures.MAX_BYTES` by tests/test_look_shoot.py.
MAX_PICTURES = 8
MAX_BYTES = 2 * 1024 * 1024
GIT_SECONDS = 120
KEPT_ENV = ("PATH", "HOME", "LANG", "TMPDIR")
HEAD = re.compile(r"[0-9a-f]{40}")
STATES_ENV = "LOOK_STATES"
IDS_FILE = "ids.json"  # the shoot's own record, beside `before/` and `after/`: run -> name -> id of the bytes it copied


class ShootFailed(Exception):
    """A run that gave no picture; its message is the reason a look card shows."""


class Replaced(Exception):
    """A picture of a shoot's folder no longer has the id the shoot recorded for it (issue 2707)."""


class ShootError(Exception):
    """A git step that could not run."""


def git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    env = {key: value for key, value in os.environ.items()
           if key not in never_rise.SELECTION_VARIABLES}
    try:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                              timeout=GIT_SECONDS, env=env, check=False)
    except (OSError, subprocess.SubprocessError) as error:
        raise ShootError(f"git {args[0]}: {error}") from None
    if check and done.returncode != 0:
        raise ShootError(f"git {args[0]}: {done.stderr.strip() or done.returncode}")
    return done


def tip_of(root: Path, branch: str) -> str:
    for ref in (f"refs/remotes/origin/{branch}", f"refs/heads/{branch}"):
        done = git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False)
        if done.returncode == 0 and HEAD.fullmatch(done.stdout.strip()):
            return done.stdout.strip()
    raise ShootError(f"the integration branch {branch!r} names no commit")


def remove_checkout(root: Path, checkout: Path) -> None:
    git(root, "worktree", "remove", "--force", str(checkout), check=False)
    shutil.rmtree(checkout, ignore_errors=True)


def command_env(entry: dict, states: str = "") -> dict[str, str]:
    names = (*KEPT_ENV, build_slot.ENV, build_slot.DIR_ENV, *entry.get("env", ()))
    kept = {name: os.environ[name] for name in names if name in os.environ}
    return {**kept, STATES_ENV: states} if states else kept


def pictures_of(output: Path) -> list[Path]:
    return sorted((path for path in output.iterdir()
                   if path.name.endswith(".png") and path.is_file() and not path.is_symlink()),
                  key=lambda path: path.name)


def too_many(count: int) -> ShootFailed:
    return ShootFailed(f"wrote {count} pictures, a look card holds at most {MAX_PICTURES}")


def read_pictures(run: str, found: list[Path]) -> list[tuple[str, bytes]]:
    """The checked (name, bytes) of a run's pictures, sorted by name; nothing is dropped or copied.

    A run with no picture reads as an empty list: `shoot` decides whether that fails.
    """
    if len(found) > MAX_PICTURES:
        raise too_many(len(found))
    read = []
    for path in found:
        if path.stat().st_size > MAX_BYTES:
            raise ShootFailed(f"the {run} run's {path.name} is over {MAX_BYTES // 1024 // 1024} MiB")
        data = path.read_bytes()
        try:
            pictures.checked_png(data)
        except pictures.NotPng as error:
            raise ShootFailed(f"the {run} run's {path.name} is not a picture the console takes: {error}") from None
        read.append((path.name, data))
    return read


def confined(checkout: Path, output: str, run: str) -> Path:
    """`checkout/output`, refused when it or a folder between it and the checkout is a symbolic link."""
    here = checkout
    for part in Path(output).parts:
        here = here / part
        if here.is_symlink():
            raise ShootFailed(f"the {run} run's output {output} goes through a symbolic link")
    return here


def run_in_checkout(root: Path, checkout: Path, sha: str, entry: dict, output: str,
                    run: str, states: str = "") -> list[tuple[str, bytes]]:
    """Shoot `sha` in `checkout`; the run's pictures as (name, bytes), sorted by name, all checked; empty when it wrote none."""
    remove_checkout(root, checkout)
    git(root, "worktree", "add", "--detach", "--force", str(checkout), sha)
    try:
        tracked = git(checkout, "--literal-pathspecs", "ls-files", "-z", "--", output)
        if tracked.stdout.strip("\0"):
            raise ShootFailed(f"the {run} run's output {output} holds tracked files at {sha}")
        target = confined(checkout, output, run)
        shutil.rmtree(target, ignore_errors=True)
        target.mkdir(parents=True)
        cwd = checkout / Path(entry["cwd"]).relative_to(root)
        try:
            done = subprocess.run(entry["argv"], cwd=cwd, env=command_env(entry, states),
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.PIPE, timeout=RUN_SECONDS, check=False,
                                  pass_fds=build_slot.fds())
        except subprocess.TimeoutExpired:
            raise ShootFailed(f"the {run} run timed out after {RUN_SECONDS} s") from None
        except OSError as error:
            raise ShootFailed(f"the {run} run could not start: {error}") from None
        if done.returncode != 0:
            lines = done.stderr.decode("utf-8", errors="replace").strip().splitlines()
            raise ShootFailed(f"the {run} run exited {done.returncode}"
                              + (f": {lines[-1].strip()}" if lines else ""))
        target = confined(checkout, output, run)
        try:
            return read_pictures(run, pictures_of(target))
        except OSError as error:
            raise ShootFailed(f"the {run} run's output {output} could not be read: "
                              f"{error.strerror or type(error).__name__}") from None
    finally:
        remove_checkout(root, checkout)


def binding(repo_root: str, states: str) -> tuple[dict, dict] | None:
    """The project's resolved snapshot and its screenshot binding, or None when there is nothing to shoot: no state, or no binding."""
    if not states:
        return None
    snapshot = resolve_project.resolve(repo_root)
    screenshot = snapshot["bindings"]["workflow"].get("screenshot")
    return None if screenshot is None else (snapshot, screenshot)


def ready(repo_root: str, states: str = "") -> dict:
    return {"verdict": "none" if binding(repo_root, states) is None else "ready"}


def shoot(repo_root: str, integration_branch: str, head: str, run_dir: str, states: str = "") -> dict:
    found = binding(repo_root, states)
    if found is None:
        return {"verdict": "none"}
    snapshot, screenshot = found
    root = Path(snapshot["project"]["root"])
    entry = snapshot["bindings"]["commands"][screenshot["command"]]
    look = Path(os.path.abspath(run_dir)) / "look"
    final, staging = look / head, look / f"staging-{head}"
    shutil.rmtree(staging, ignore_errors=True)
    runs = (("before", tip_of(root, integration_branch)), ("after", head))
    read = {run: run_in_checkout(root, look / f"checkout-{sha}", sha, entry,
                                 screenshot["output"], run, states)
            for run, sha in runs}
    if not read["after"]:
        raise ShootFailed(f"the {'after' if read['before'] else 'before'} run wrote no PNG")
    names = {run: [name for name, _data in found] for run, found in read.items()}
    if names["before"] and not set(names["before"]) & set(names["after"]):
        raise ShootFailed(f"the before run wrote {', '.join(names['before'])} and the after run {', '.join(names['after'])}: "
                          "no picture name is in both runs, so no picture has its before "
                          "(a recipe names a picture <state>-<width>.png and writes only the states in LOOK_STATES)")
    total = sum(len(found) for found in read.values())
    if total > MAX_PICTURES:
        raise too_many(total)
    ids = {run: {name: hashlib.sha256(data).hexdigest() for name, data in found} for run, found in read.items()}
    try:
        for run, found in read.items():
            (staging / run).mkdir(parents=True)
            for name, data in found:
                (staging / run / name).write_bytes(data)
        (staging / IDS_FILE).write_text(json.dumps(ids), encoding="utf-8")
        shutil.rmtree(final, ignore_errors=True)
        staging.rename(final)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    items = listed(final, names, ids)
    return {"verdict": "shot", "look": {"head": head, "pictures": items}}


def listed(final: Path, names: dict[str, list[str]], ids: dict[str, dict[str, str]]) -> list[dict]:
    """The look's pictures by kind: the pair, then every other picture as kind `picture`.

    `names` maps a run to its picture file names, sorted. The pair is the first name both runs wrote (a
    recipe names a picture `<state>-<width>.png`, so it is one state at one width): that name in `before` is kind
    `before`, in `after` kind `after`. The others are the before run's, then the after run's, each in name order.
    With no name in common (issue 2707) there is no `before` item: the first `after` picture is kind `after` and every
    before picture is a `picture`. The look is after-only, a state new at the head, only when the before run wrote none.
    Each item carries `id` (issue 2707), the sha256 of that picture's bytes, which `ids` maps by run and name.
    """
    shared = sorted(set(names["before"]) & set(names["after"]))
    paired = {"before": shared[:1], "after": shared[:1]} if shared else {"before": [], "after": names["after"][:1]}
    items = [{"kind": run, "path": str(final / run / name), "id": ids[run][name]}
             for run in ("before", "after") for name in paired[run]]
    items += [{"kind": "picture", "path": str(final / run / name), "id": ids[run][name]}
              for run in ("before", "after") for name in names[run] if name not in paired[run]]
    return items


def shot_pictures(run_dir: str, head: str) -> list[dict]:
    """The pictures `shoot` left in `<run-dir>/look/<head>/`, listed as `shoot` prints them; none when it left no folder.

    A run's pictures are its regular `*.png` files sorted by name. A folder that lacks `after` pictures, or
    a `before` folder, names none; an empty `before` folder is an after-only look. Each `id` is the one `shoot` recorded in
    `ids.json` when it copied the bytes (issue 2707), never a hash of the file as it is now: a file that no longer hashes to
    its recorded id (or a name the record lacks) raises `Replaced`, and so does a folder with pictures and no record (one an older
    `shoot` left, or one whose record was deleted): the files are never hashed to stand for the shoot's ids.
    """
    final = Path(os.path.abspath(run_dir)) / "look" / head
    names: dict[str, list[str]] = {}
    ids: dict[str, dict[str, str]] = {}
    for run in ("before", "after"):
        try:
            found = pictures_of(final / run)
            ids[run] = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in found}
        except OSError:
            return []
        names[run] = [path.name for path in found]
    if not names["after"]:
        return []
    recorded = _recorded_ids(final)
    for run in ids:
        if ids[run] != recorded.get(run):
            raise Replaced(f"a picture of {final} is not the one the shoot copied")
        ids[run] = recorded[run]
    return listed(final, names, ids)


def _recorded_ids(final: Path) -> dict:
    """The `ids.json` `shoot` wrote into `final`; `Replaced` when there is none or it cannot be read."""
    try:
        recorded = json.loads((final / IDS_FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise Replaced(f"{final} has no {IDS_FILE}, so no shoot is known to have copied its pictures") from None
    except (OSError, ValueError):
        raise Replaced(f"{final / IDS_FILE} cannot be read") from None
    if not (isinstance(recorded, dict) and all(isinstance(recorded.get(run), dict) for run in ("before", "after"))):
        raise Replaced(f"{final / IDS_FILE} is not the shoot's record")
    return recorded


def before_ran(items: list[dict]) -> dict:
    """`{"before_ran": [state, ...]}` when an after picture's state has no before picture, else `{}` (issue 2707).

    A file named `<state>-<width>.png` is a picture of `<state>` (`desk-rows-390.png` is `desk-rows`); any other name is of no
    state, and so is one whose prefix is no `STATE_NAME` (`Settings Page-390.png`). A before run that took a picture of a
    state ran it, so the list names the states the stop can say the before run ran; the shoot cannot tell whether it ran a state it took no picture of (an empty list: none of them).
    """
    seen: dict[str, set[str]] = {"before": set(), "after": set()}
    for item in items:
        if (named := re.fullmatch(r"(.+)-[^-]+", Path(item["path"]).stem)) and STATE_NAME.fullmatch(named[1]):
            seen.setdefault(Path(item["path"]).parent.name, set()).add(named[1])
    return {"before_ran": sorted(seen["before"])} if seen["after"] - seen["before"] else {}


def states_of(text: str, parser: argparse.ArgumentParser) -> str:
    """`text` as given when it is empty or one or two different comma-separated state names; a usage error otherwise."""
    names = text.split(",") if text else []
    if len(names) > STATES_LIMIT or len(set(names)) != len(names) or not all(STATE_NAME.fullmatch(name) for name in names):
        parser.error(f"--states must be at most {STATES_LIMIT} different comma-separated names of the form {STATE_NAME.pattern}")
    return text


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="look-shoot", description="Shoot a look's pictures with the project's screenshot command.")
    commands = parser.add_subparsers(dest="command", required=True)
    sub = commands.add_parser("shoot", help="shoot the before and after pictures of a head")
    sub.add_argument("--repo-root", required=True)
    sub.add_argument("--integration-branch", required=True)
    sub.add_argument("--head", required=True, type=lambda text: text if HEAD.fullmatch(text)
                     else parser.error("--head must be 40 lowercase hex"))
    sub.add_argument("--states", default="", type=lambda text: states_of(text, parser))
    sub.add_argument("--run-dir", "--root-dir", dest="run_dir", required=True)  # `--root-dir`: the engine's `run.root_dir` input
    ready_sub = commands.add_parser("ready", help="say whether a look with these states has anything to shoot")
    ready_sub.add_argument("--repo-root", required=True)
    ready_sub.add_argument("--states", default="", type=lambda text: states_of(text, parser))
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = (ready(args.repo_root, args.states) if args.command == "ready"
                  else shoot(args.repo_root, args.integration_branch, args.head, args.run_dir, args.states))
    except resolve_project.ContractError as error:
        resolve_project.emit_json({"verdict": "error", "error": {
            "code": error.code, "repair_id": error.repair_id, "violations": error.violations}})
        return 1
    except ShootFailed as failure:
        result = {"verdict": "failed", "look": {"head": args.head, "reason": str(failure)}}
    except ShootError as error:
        resolve_project.emit_json({"verdict": "error", "error": str(error)})
        return 1
    resolve_project.emit_json(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
