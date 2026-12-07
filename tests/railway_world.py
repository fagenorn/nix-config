"""A fake Railway and GitHub world for the railway-deploy watch suites (issue 582 P4).

`RailwayWorld(test_case)` writes two executables, `gh` and `railway`, into one temporary
`bin/` from a single script and patches `os.environ` until the test's cleanup: `PATH` is that
`bin/` alone, `RAILWAY_WORLD` names the state directory and `NO_PROXY` keeps loopback reads off
any proxy. Each executable logs `{program, argv}` to `calls.jsonl` and answers from
`responses.json`, keyed by `json.dumps([program, *argv])`; an unregistered call exits 64.

The argv literals below are written out, not imported from the adapter, so a test that compares
the adapter's own argv builders with what the world was asked is checking two sources.
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Iterable, Mapping
from pathlib import Path
from unittest import mock

from . import git_isolation
from .actions_world import (BASE_TIP, HEAD, HOTFIX, MERGE, OLDER, PR, PR_VIEW, SLUG,
                            commit_argv)

# Resolved once at import, before any world patches `PATH` to its own `bin/`: a world built
# while another's patch is still active would otherwise find no git.
_FOUND_GIT = shutil.which("git")
REAL_GIT: str | None = os.path.realpath(_FOUND_GIT) if _FOUND_GIT else None
ZERO_ID = "0" * 40
IDENTITY = {"GIT_AUTHOR_NAME": "world", "GIT_AUTHOR_EMAIL": "world@example.invalid",
            "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z", "GIT_COMMITTER_NAME": "world",
            "GIT_COMMITTER_EMAIL": "world@example.invalid",
            "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z"}

__all__ = ["BASE_TIP", "CONFIG", "GREEN", "HEAD", "HOTFIX", "MERGE", "OLDER", "PR", "PR_VIEW",
           "RED", "RUNNING", "SLUG", "TIMED_OUT", "UNWATCHED", "RailwayWorld", "commit_argv",
           "deployment", "watched"]

CONFIG = {"project": "nodo-prod", "environment": "production", "services": ["api", "admin"]}
GREEN = ("completed", "success")
RED = ("completed", "failure")
TIMED_OUT = ("completed", "timed_out")
RUNNING = ("in_progress", None)
UNWATCHED = "No changes to watched files"
_UNSET = object()

SCRIPT = """#!{python}
import json, os, sys, time
from pathlib import Path

state = Path(os.environ["RAILWAY_WORLD"])
program = os.path.basename(sys.argv[0])
argv = sys.argv[1:]
with open(state / "calls.jsonl", "a", encoding="utf-8") as log:
    log.write(json.dumps({{"program": program, "argv": argv}}) + "\\n")
response = json.loads((state / "responses.json").read_text("utf-8")).get(json.dumps([program, *argv]))
if response is None:
    sys.stderr.write("fake " + program + ": unregistered call\\n")
    sys.exit(64)
time.sleep(response["sleep"])
sys.stdout.write(response["stdout"])
sys.stderr.write(response["stderr"])
sys.exit(response["exit"])
"""


def deployment(id: str, commit: str | None, status: str = "SUCCESS",
               created: str = "2026-11-08T10:00:00Z", branch: str = "main",
               meta: object = _UNSET) -> dict:
    """One `railway deployment list --json` row; `meta=None` writes `"meta": null`."""
    if meta is _UNSET:
        meta = {"commitHash": commit, "branch": branch}
    return {"id": id, "status": status, "createdAt": created, "meta": meta}


def watched(id: str, commit: str, status: str = "SUCCESS",
            created: str = "2026-11-08T10:00:00Z", *, branch: str = "main",
            root: object = "admin", patterns: object = ("**",),
            skipped: object = _UNSET, config: object = "/admin/railway.toml") -> dict:
    """A row with the watch members Railway writes, as nodo-prod's admin service has them.

    `skipped` defaults to Railway's own reason on a `SKIPPED` row and to no member otherwise;
    `config` is the `configFile` member, written with Railway's leading `/`.
    """
    meta: dict = {"commitHash": commit, "branch": branch, "reason": "deploy",
                  "rootDirectory": root, "configFile": config,
                  "serviceManifest": {"build": {
                      "builder": "DOCKERFILE", "dockerfilePath": "Dockerfile",
                      "watchPatterns": list(patterns) if isinstance(patterns, tuple)
                      else patterns}}}
    if skipped is _UNSET:
        skipped = UNWATCHED if status == "SKIPPED" else _UNSET
    if skipped is not _UNSET:
        meta["skippedReason"] = skipped
    return deployment(id, commit, status, created, branch, meta)


class GitOrigin:
    """A bare repository standing in for the GitHub repository, built commit by commit.

    `commit` builds a whole tree in a fixed number of git children whatever the number of
    paths: one `hash-object`, one `read-tree`, (with a rename) one `ls-tree`, one
    `update-index --index-info`, then `write-tree` and `commit-tree`.
    """

    def __init__(self, path: Path, scratch: Path) -> None:
        self.path = path
        self.scratch = scratch
        self.count = 0

    def run(self, args: list[str], *, data: bytes | None = None,
            index: Path | None = None) -> bytes:
        env = {**git_isolation.git_env(), "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_CONFIG_GLOBAL": os.devnull, **IDENTITY}
        if index is not None:
            env["GIT_INDEX_FILE"] = str(index)
        done = subprocess.run([REAL_GIT, "--git-dir", str(self.path), *args], input=data,
                              capture_output=True, env=env, check=False)
        if done.returncode != 0:
            raise AssertionError(f"git {args} failed: {done.stderr.decode(errors='replace')}")
        return done.stdout

    def commit(self, *parents: str, write: Mapping[str, str] | None = None,
               delete: Iterable[str] = (), rename: Mapping[str, str] | None = None,
               gitlinks: Mapping[str, str] | None = None) -> str:
        """A commit over `parents` whose tree is the first parent's with the edits applied."""
        write, rename, gitlinks = write or {}, rename or {}, gitlinks or {}
        self.count += 1
        index = self.scratch / f"index-{self.count}"
        records: list[tuple[str, str, str]] = []  # (mode, id, path)
        contents = list(write.items())
        if contents:
            listing = self.scratch / f"blobs-{self.count}"
            names = []
            for number, (_, text) in enumerate(contents):
                blob = self.scratch / f"blob-{self.count}-{number}"
                blob.write_bytes(text.encode("utf-8"))
                names.append(str(blob))
            listing.write_text("\n".join(names) + "\n", encoding="utf-8")
            ids = self.run(["hash-object", "-w", "--stdin-paths"],
                           data=listing.read_bytes()).decode().split()
            records += [("100644", blob_id, path)
                        for (path, _), blob_id in zip(contents, ids)]
        records += [("160000", commit_id, path) for path, commit_id in gitlinks.items()]
        if parents:
            self.run(["read-tree", parents[0]], index=index)
        else:
            self.run(["read-tree", "--empty"], index=index)
        if rename:
            listing_out = self.run(["ls-tree", "-r", "-z", parents[0]]).split(b"\0")
            known = {}
            for field in listing_out:
                if field:
                    head, path = field.split(b"\t", 1)
                    mode, _, blob_id = head.decode().split(" ")
                    known[os.fsdecode(path)] = (mode, blob_id)
            for old, new in rename.items():
                mode, blob_id = known[old]
                records += [("0", ZERO_ID, old), (mode, blob_id, new)]
        records += [("0", ZERO_ID, path) for path in delete]
        feed = b"".join(f"{mode} {blob_id} 0\t".encode() + os.fsencode(path) + b"\0"
                        for mode, blob_id, path in records)
        self.run(["update-index", "-z", "--index-info"], data=feed, index=index)
        tree = self.run(["write-tree"], index=index).decode().strip()
        args = ["commit-tree", tree, "-m", f"commit {self.count}"]
        for parent in parents:
            args += ["-p", parent]
        return self.run(args).decode().strip()


class RailwayWorld:
    def __init__(self, test_case: unittest.TestCase) -> None:
        tmp = tempfile.TemporaryDirectory()
        test_case.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.root, self.test_case = root, test_case
        self.state, self.bin = root / "state", root / "bin"
        self.state.mkdir()
        self.bin.mkdir()
        for program in ("gh", "railway"):
            path = self.bin / program
            path.write_text(SCRIPT.format(python=sys.executable), encoding="utf-8")
            path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        (self.state / "responses.json").write_text("{}", encoding="utf-8")
        (self.state / "calls.jsonl").write_text("", encoding="utf-8")
        patch = mock.patch.dict(os.environ, {"PATH": str(self.bin),
                                             "RAILWAY_WORLD": str(self.state),
                                             "NO_PROXY": "*", "no_proxy": "*"})
        patch.start()
        test_case.addCleanup(patch.stop)

    def origin(self) -> GitOrigin:
        """The opt-in git fixture: an isolated HOME and git config, and the origin repository."""
        self.test_case.assertIsNotNone(REAL_GIT, "git is not on PATH")
        home = self.root / "home"
        home.mkdir()
        self.gitconfig = self.root / "gitconfig"
        self.gitconfig.write_text("", encoding="utf-8")
        patch = mock.patch.dict(os.environ, {"HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1",
                                             "GIT_CONFIG_GLOBAL": str(self.gitconfig)})
        patch.start()
        self.test_case.addCleanup(patch.stop)
        path = self.root / "origins" / SLUG.split("/")[0] / f"{SLUG.split('/')[1]}.git"
        path.parent.mkdir(parents=True)
        scratch = self.root / "scratch"
        scratch.mkdir()
        env = {**git_isolation.git_env(), "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_CONFIG_GLOBAL": os.devnull}
        for args in (["init", "--bare", "--quiet", str(path)],
                     ["-C", str(path), "config", "uploadpack.allowFilter", "true"],
                     ["-C", str(path), "config", "uploadpack.allowAnySHA1InWant", "true"]):
            subprocess.run([REAL_GIT, *args], check=True, capture_output=True, env=env)
        return GitOrigin(path, scratch)

    def use_git(self) -> None:
        """Put the real git on `PATH` and redirect GitHub's URL to the origin repository."""
        (self.bin / "git").symlink_to(REAL_GIT)
        patch = mock.patch.dict(os.environ, {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.file://{self.root / 'origins'}/.insteadOf",
            "GIT_CONFIG_VALUE_0": "https://github.com/"})
        patch.start()
        self.test_case.addCleanup(patch.stop)

    def _answer(self, program: str, argv: list[str], stdout: str, exit: int, stderr: str,
                sleep: float) -> None:
        path = self.state / "responses.json"
        responses = json.loads(path.read_text("utf-8"))
        responses[json.dumps([program, *argv])] = {"exit": exit, "stderr": stderr,
                                                   "sleep": sleep, "stdout": stdout}
        path.write_text(json.dumps(responses), encoding="utf-8")

    def respond(self, program: str, argv: list[str], payload: object, *, exit: int = 0,
                stderr: str = "", sleep: float = 0) -> None:
        """Answer `program argv` with `payload` as JSON (or `""` when None)."""
        self._answer(program, argv, "" if payload is None else json.dumps(payload), exit,
                     stderr, sleep)

    def status(self, name: str = "nodo-prod", environments: tuple[str, ...] = ("production",)
               ) -> None:
        self.respond("railway", ["status", "--json"], {
            "name": name,
            "environments": {"edges": [{"node": {"name": env}} for env in environments]}})

    def deployments(self, service: str, *entries: dict, exit: int = 0,
                    stdout: str | None = None, sleep: float = 0) -> None:
        argv = ["deployment", "list", "--service", service, "--environment",
                CONFIG["environment"], "--json"]
        self._answer("railway", argv, json.dumps(list(entries)) if stdout is None else stdout,
                     exit, "", sleep)

    def merged(self, *, state: str = "MERGED", oid: str | None = MERGE,
               parents: tuple[str, ...] = (BASE_TIP, HEAD)) -> None:
        """The release PR as `gh pr view` prints it and, with an `oid`, its merge commit."""
        self.respond("gh", PR_VIEW, {"state": state, "baseRefName": "main",
                                     "mergeCommit": None if oid is None else {"oid": oid}})
        if oid is not None:
            self.respond("gh", commit_argv(oid),
                         {"sha": oid, "parents": [{"sha": p} for p in parents]})

    def check_runs(self, commit: str, *runs: tuple, total: int | None = None,
                   exit: int = 0, stdout: str | None = None) -> None:
        """Every check run of the commit, history included, oldest first.

        A run is `(status, conclusion)`, `(status, conclusion, name)` or `(status, conclusion,
        name, suite)`; its id is its position, so a later run of the same name in the same
        check suite (or with no suite at all) is a re-run that supersedes the earlier one.
        """
        argv = ["api", "-X", "GET", f"repos/{SLUG}/commits/{commit}/check-runs", "-f",
                "per_page=100", "-f", "filter=all"]
        payload = {"total_count": len(runs) if total is None else total,
                   "check_runs": [{"id": index + 1, "name": run[2] if len(run) > 2 else f"job-{index}",
                                   "status": run[0], "conclusion": run[1],
                                   **({"check_suite": {"id": run[3]}} if len(run) > 3 else {})}
                                  for index, run in enumerate(runs)]}
        self._answer("gh", argv, json.dumps(payload) if stdout is None else stdout, exit, "", 0)

    def commit_parents(self, commit: str, *parents: str, exit: int = 0,
                       stdout: str | None = None) -> None:
        argv = ["api", "-X", "GET", f"repos/{SLUG}/git/commits/{commit}"]
        payload = {"sha": commit, "parents": [{"sha": p} for p in parents]}
        self._answer("gh", argv, json.dumps(payload) if stdout is None else stdout, exit, "", 0)

    def compare(self, base: str, head: str, *files: object, status: str = "ahead",
                ahead: int = 1, behind: int = 0, merge_base: str | None = None, exit: int = 0,
                stdout: str | None = None) -> None:
        """GitHub's comparison of two commits; a file is a name or `(name, previous name)`."""
        argv = ["api", "-X", "GET", f"repos/{SLUG}/compare/{base}...{head}"]
        entries = [{"filename": f, "status": "modified"} if isinstance(f, str)
                   else {"filename": f[0], "status": "renamed", "previous_filename": f[1]}
                   for f in files]
        payload = {"status": status, "ahead_by": ahead, "behind_by": behind,
                   "merge_base_commit": {"sha": base if merge_base is None else merge_base},
                   "files": entries}
        self._answer("gh", argv, json.dumps(payload) if stdout is None else stdout, exit, "", 0)

    def calls(self, program: str | None = None) -> list[dict]:
        text = (self.state / "calls.jsonl").read_text("utf-8")
        entries = [json.loads(line) for line in text.splitlines()]
        return [e for e in entries if program is None or e["program"] == program]
