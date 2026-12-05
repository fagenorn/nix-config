"""A stubbed `engine batch` run: several issues of the fixture project on the stubbed world.

`StubbedBatch(test_case, issues, slots=2, fixtures=...)` is a `StubbedRun` (tests/engine_stubbed_world.py) of the
first issue that serves every issue of `issues` (each a `BatchIssue`): one fixture checkout and bare origin, one fake
pull-request forge and one land-lock ref store, the real lifecycle guard, and one tracker fake (`ForgeWorld`) for each
issue. The `gh` the engine finds routes each call to the tracker fake of the issue it names (`issues/<n>`,
`--search <n>`, or a comment id, whose range is the issue's: tracker fake k numbers its comments from `1000 * k + 100`);
a call that names none (the refs and pull requests) is the first issue's. A closed issue reads closed, as in a single
run. The launcher stand-in answers each session from the scenario of the issue whose run directory its system prompt
file lives in (`scenario-<n>.json`, logged to `launches-<n>.log`): the default replies, `implement` committing one new
file of its own in the session's worktree. It appends `start <n>` and `end <n>` to `sessions.log`, so `live_peak()`
is the most sessions that were open at once. The host declares `slots` engine slots. Any other `StubbedRun` option is passed on to it and applies to the
one pull-request forge every issue shares. The children share the one fixture checkout, so a stacked child (#2176) finds its
blocker's run (the run store) and branch (`branch_of`, `is_ancestor`) as the real ones: the batch records both in
`stacks/<issue>.json`, and the child's branch is made at the head recorded there.

`run_batch(*argv)` runs `engine batch <argv>` in the fixture checkout with no `engine` on PATH (a stop at
`engine-updated` stands); `line(done)` is its one stdout line; `batch_dirs()` lists the batches' directories and
`batch_events(batch_dir)` their events.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from agent_tools.delivery import issue_branch
from tests.engine_stubbed_world import (
    CLEAN_LITE, DEFAULT_BODY, DEFAULT_REPLIES, IMPLEMENTED, STUB, StubbedRun)
from tests.forge_world import ForgeWorld
from tests.guard_policy_world import REAL_GIT

COMMENT_RANGE = 1000
GH_ROUTER = '''#!{python}
import json, os, re, subprocess, sys
from pathlib import Path

routes = json.loads(Path(sys.argv[0]).with_name("routes.json").read_text("utf-8"))
argv = sys.argv[1:]
text = " ".join(argv)
found = re.search(r"/issues/comments/(\\d+)", text)
named = re.search(r"/issues/(\\d+)(?:[/ ?]|$)", text)
index = 0
if found:
    index = int(found.group(1)) // routes["range"]
elif named and named.group(1) in routes["issues"]:
    index = routes["issues"][named.group(1)]
elif "--search" in argv and argv[argv.index("--search") + 1] in routes["issues"]:
    index = routes["issues"][argv[argv.index("--search") + 1]]
state = routes["states"][index]
env = {{**os.environ, "FORGE_WORLD": state}}
if len(argv) == 2 and argv[0] == "api" and named and named.group(1) in routes["issues"] and "comments" not in text:
    store = json.loads((Path(state) / "store.json").read_text("utf-8"))
    held = store.get("issue_state")
    if held is not None and held["state"] == "closed":
        done = subprocess.run([routes["gh"][index], *argv], env=env, capture_output=True, text=True)
        if done.returncode == 0:
            answer = json.loads(done.stdout)
            answer.update(state="closed", state_reason=held["state_reason"])
            print(json.dumps(answer))
            sys.exit(0)
        sys.stdout.write(done.stdout)
        sys.stderr.write(done.stderr)
        sys.exit(done.returncode)
os.execve(routes["gh"][index], [routes["gh"][index], *argv], env)
'''
LAUNCHER = '''import json, os, re, subprocess, sys
from pathlib import Path

directory, stub = Path(sys.argv[1]), sys.argv[2]
words = sys.argv[3:]
path = words[words.index("--append-system-prompt-file") + 1] if "--append-system-prompt-file" in words else ""
found = re.search(r"/runs/(\\d+)-", path)
issue = found.group(1) if found else str(json.loads((directory / "issues.json").read_text("utf-8"))[0])


def mark(word: str) -> None:
    with open(directory / "sessions.log", "a", encoding="utf-8") as log:
        log.write(word + " " + issue + "\\n")


mark("start")
code = subprocess.run([sys.executable, stub, str(directory / f"scenario-{{issue}}.json"),
                       str(directory / f"launches-{{issue}}.log"), *words]).returncode
mark("end")
sys.exit(code)
'''.replace("{{", "{").replace("}}", "}")


@dataclass(frozen=True)
class BatchIssue:
    """One issue of a batch: its number, title and the `(number, state)` of each issue of the repository that blocks it."""
    number: int
    title: str
    blocked_by: Sequence[tuple[int, str]] = ()


def implemented(worktree: Path, issue: int) -> dict:
    """The `implement` reply of `issue`: it commits one file of its own in `worktree`."""
    return {"reply": IMPLEMENTED["reply"],
            "commit": {"worktree": str(worktree), "path": f"fixture/greeting_{issue}.py",
                       "text": f"GREETING = {issue}\n"}}


class StubbedBatch(StubbedRun):
    def __init__(self, test_case, issues: Sequence[BatchIssue], *, slots: int = 2, fixtures=None,
                 body: str = DEFAULT_BODY, **run) -> None:
        first = issues[0]
        super().__init__(test_case, issue=first.number, title=first.title, body=body, fixtures=fixtures, **run)
        self.issues = list(issues)
        slug = self.fixture.slug
        worlds = [self.forge]
        for index, issue in enumerate(self.issues[1:], start=1):
            world = ForgeWorld(test_case)
            world.comment_store(slug, issue.number, (), labels=[], next_id=COMMENT_RANGE * index + 100)
            self._respond(slug, issue.number, issue.title, "open", [], body, [], [], forge=world)
            worlds.append(world)
        self.worlds = dict(zip((issue.number for issue in self.issues), worlds))
        for issue, world in zip(self.issues, worlds):
            listing = [{"number": number, "state": state,
                        "repository_url": f"https://api.github.com/repos/{slug}"}
                       for number, state in issue.blocked_by]
            world.respond_json("gh", ["api", "--paginate", "--slurp",
                                      f"repos/{slug}/issues/{issue.number}/dependencies/blocked_by?per_page=100"],
                               [listing])
        self._route(worlds)
        self._launch(slots)

    def _route(self, worlds: list[ForgeWorld]) -> None:
        """Make the `gh` behind the pull-request front route each call to the tracker fake of its issue."""
        router = self.tmp / "gh" / "gh"
        (self.tmp / "gh" / "routes.json").write_text(json.dumps({
            "range": COMMENT_RANGE, "issues": {str(i.number): k for k, i in enumerate(self.issues)},
            "states": [str(world.state) for world in worlds], "gh": [str(world.bin / "gh") for world in worlds]}),
            encoding="utf-8")
        router.write_text(GH_ROUTER.format(python=sys.executable), encoding="utf-8")
        router.chmod(0o755)

    def branch_of(self, issue: BatchIssue) -> str:
        """The branch `issue`'s run works on, the one a stacked dependent's recorded head must lie on."""
        return issue_branch.render(self.fixture.branch_pattern, issue.number, issue_branch.title_slug(issue.title))

    def worktree_of(self, issue: BatchIssue) -> Path:
        return self.fixture.worktree_root / (self.fixture.worktree_prefix + self.branch_of(issue))

    def is_ancestor(self, commit: str, of: str) -> bool:
        """Whether `commit` is an ancestor of `of` in the fixture checkout (the repository every child shares)."""
        done = subprocess.run([REAL_GIT, "-C", str(self.fixture.root), "merge-base", "--is-ancestor", commit, of])
        return done.returncode == 0

    def _launch(self, slots: int) -> None:
        """Give each issue its scenario, route the launcher by run directory and declare `slots` engine slots."""
        for issue in self.issues:
            replies = {**DEFAULT_REPLIES, "implement": implemented(self.worktree_of(issue), issue.number),
                       "lite-review": CLEAN_LITE}
            (self.tmp / f"scenario-{issue.number}.json").write_text(json.dumps(replies), encoding="utf-8")
        (self.tmp / "issues.json").write_text(json.dumps([i.number for i in self.issues]), encoding="utf-8")
        launcher = self.tmp / "launcher.py"
        launcher.write_text(LAUNCHER, encoding="utf-8")
        script = self.tmp / "bin" / "claude-account"
        script.write_text(f"#!/bin/sh\nexec {sys.executable} {launcher} {self.tmp} {STUB} \"$@\"\n", encoding="utf-8")
        declaration = self.world.home / ".agents/share/host-declaration.json"
        document = json.loads(declaration.read_text("utf-8"))
        document["routes"]["engine"]["agent_slots"] = slots
        declaration.write_text(json.dumps(document), encoding="utf-8")

    def run_batch(self, *argv: str, timeout: int = 900) -> subprocess.CompletedProcess:
        """`engine batch <argv>` in the fixture checkout."""
        return subprocess.run([sys.executable, "-m", "agent_tools.delivery.engine", "batch", *argv],
                              cwd=self.fixture.root, env=self._engine_env(None), capture_output=True, text=True,
                              timeout=timeout)

    def batch_dirs(self) -> list[Path]:
        root = self.world.home / ".agents/state/engine/batches"
        return sorted(entry for entry in root.iterdir() if entry.is_dir()) if root.is_dir() else []

    @staticmethod
    def batch_events(batch_dir: Path) -> list[dict]:
        return [json.loads(line) for line in (batch_dir / "events.jsonl").read_text("utf-8").splitlines() if line]

    def issue_launches(self, issue: int) -> list[dict]:
        log = self.tmp / f"launches-{issue}.log"
        return [json.loads(line) for line in log.read_text("utf-8").splitlines()] if log.exists() else []

    def live_peak(self) -> int:
        """The most sessions open at once, from the launcher's marks."""
        log = self.tmp / "sessions.log"
        live = peak = 0
        for line in log.read_text("utf-8").splitlines() if log.exists() else []:
            live += 1 if line.startswith("start ") else -1
            peak = max(peak, live)
        return peak

    def session_count(self) -> int:
        log = self.tmp / "sessions.log"
        return len(re.findall(r"^start ", log.read_text("utf-8"), re.MULTILINE)) if log.exists() else 0

    def issue_state(self, issue: int) -> str:
        return self.worlds[issue].issue()["state"]
