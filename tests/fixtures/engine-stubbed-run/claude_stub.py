"""A stand-in for the account launcher in the engine's stubbed runs.

Run as `python claude_stub.py <scenario.json> <log> <launcher args...>`. It reads stdin (the
prompt) and takes the value after `--json-schema`. The scenario file is one JSON object of
entries keyed by step id. The stub reads the step and the visit from the file name after
`--append-system-prompt-file` (`<step>.<visit>.system.md`) and takes the entry `<step>.<visit>`
when the scenario holds it, else the entry `<step>`. An entry is the structured reply itself, or
`{"reply": {...}, "commit": {"worktree": <abs path>, "path": <relative>, "text": <file text>}}`:
then the stub records `start = git -C <worktree> rev-parse HEAD`, writes the file, adds and
commits it as `stub change`, and answers the reply with `start_head` = start and `commit` = the
new HEAD (a `commit` with `"silent": true` commits and leaves the reply's own members, for a reply that has no `start_head`
or `commit` of its own). A `commit` whose `worktree` is `"cwd"` commits in the stub's own working directory, the worktree of the
session it answers; a reply whose `holds` is `"@commit"` answers the commit the entry made as its `holds`. An entry's
`"commits": [{"worktree", "path", "text"}, ...]` makes each of those commits in order (after `commit` and `commit_again`), and
any string of the reply that is exactly `"@start:<k>"` or `"@commit:<k>"` is answered as the head before or after the
k-th of them (counting from 1), so a reply of several parts can name a distinct commit for each. An entry may
carry more effects beside `commit`, each answered with the entry's `reply`:
`"commit_again": {"worktree", "path", "text"}` makes a second commit after the first and answers `commit` as
the new HEAD (`start_head` stays the first commit's start);
`"upstream": {"bare", "path", "text"}` commits that file to the `main` of the bare repository
(as `stub upstream`: author and committer are both named in the effect's own environment, so an inherited
git identity does not apply to it) after any `commit`; `"merge": {"worktree", "resolve": {path: text}}` fetches
origin and merges `origin/main` (or the effect's `ref`) into the worktree (a conflict is resolved with the given files and
committed, or aborted when `resolve` is absent); `"blocker": {"repo", "branch", "path", "text"}` commits that file onto
the local branch `branch` of the repository `repo` without checking it out (a blocker's later commit, made while the step runs); `"same_head": {"worktree"}` answers
`start_head` and `commit` both as the worktree's HEAD and commits nothing;
`"leave": {"worktree", "path", "text"}` writes that file in the worktree after every other effect
and neither adds nor commits it (one untracked file, no head moved);
`"loose": {"files": {<relative path>: <text>}, "config": {<key>: <value>}}` sets each git config key in the stub's working directory,
then writes each file there and neither adds nor commits any (loose edits of a session that ends before it commits);
`"install": {"path", "text"}` writes that file, `path` relative to `$HOME`, after every other effect (an installed file an update replaced);
`"switch": {"worktree", "branch"}` checks out a new branch of that name in the worktree after the
others, and `"miss": true` gives no structured answer after every effect. An entry of the `{"reply": ...}` form
may carry `"sleep": <seconds>`: the first launch of that entry that is not a `--resume` waits that long before any
effect, so a test can kill the engine while the session is open; no later launch waits. It appends `{"argv", "cwd", "key", "prompt", "status", "head"}` (`cwd` being its working directory, `status` and `head` the output of `git status --porcelain` and `git rev-parse HEAD` there before any effect, `null` outside a repository) as one JSON line to `<log>`, `key` being the
step id (never the visit), writes `{"account": "stub"}` to the file named by
`CLAUDE_ACCOUNT_ANSWER` when that is set, and prints
`tests/fixtures/engine-session/result-normal.json` with `structured_output` replaced by the
answer and `session_id` by the argv word after `--session-id` (or `--resume`), then exits 0. A
step with no entry prints a result with no `structured_output`. A launch with a session id
records its answer in `<log>.sessions/<session>.json` before printing; a `--resume` whose record
exists replays that answer and runs no effect again. The entry `<step>#<k>` is taken before `<step>.<visit>`
and `<step>` by the launch whose session id is the k-th distinct one launched with that step in `<log>` (a
`--resume` takes the k of the session it resumes), and that name keys the sleep marker. An entry of the
`{"reply": ...}` form may carry `"reads": [<path>, ...]`, which writes `$HOME/.claude/projects/stub/<session>.jsonl`
with one assistant `Read` tool_use line per path, and `"result": "<name>"`, which after every other effect prints
`tests/fixtures/engine-session/result-<name>.json` with its `session_id` replaced, in place of a normal result.
"""

import json
import os
import re
from collections.abc import Mapping
import shutil
import subprocess
import tempfile
import sys
import time
from pathlib import Path

HOLDS_COMMIT = "@commit"
NORMAL = Path(__file__).resolve().parents[1] / "engine-session" / "result-normal.json"


def word_after(argv: list[str], *flags: str) -> str | None:
    for flag in flags:
        if flag in argv:
            return argv[argv.index(flag) + 1]
    return None


def step_and_visit(words: list[str]) -> tuple[str | None, str | None]:
    path = word_after(words, "--append-system-prompt-file")
    if path is None:
        return None, None
    stem = Path(path).name.removesuffix(".system.md")
    step, _, visit = stem.rpartition(".")
    return step, visit


def commit_effect(effect: dict) -> tuple[str, str]:
    """Make the stub's commit in the effect's worktree; returns the HEAD before and after it."""
    tree = os.getcwd() if effect["worktree"] == "cwd" else effect["worktree"]

    def git(*args: str) -> str:
        done = subprocess.run(["git", "-C", tree, *args], capture_output=True, text=True, check=True)
        return done.stdout.strip()

    start = git("rev-parse", "HEAD")
    target = Path(tree) / effect["path"]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(effect["text"], encoding="utf-8")
    git("add", effect["path"])
    git("-c", "user.name=stub", "-c", "user.email=stub@example.invalid", "-c", "commit.gpgsign=false",
        "commit", "-q", "-m", "stub change")
    return start, git("rev-parse", "HEAD")


def named_heads(value, made: list[tuple[str, str]]):
    """`value` with each string `@start:<k>` or `@commit:<k>` inside it replaced by the head before or after commit k of `made`."""
    if isinstance(value, str):
        found = re.fullmatch(r"@(start|commit):(\d+)", value)
        if found is None:
            return value
        number = int(found.group(2))
        if not 1 <= number <= len(made):
            raise ValueError(f"{value} names no commit: the entry made {len(made)}, numbered from 1")
        return made[number - 1][0 if found.group(1) == "start" else 1]
    if isinstance(value, list):
        return [named_heads(item, made) for item in value]
    if isinstance(value, dict):
        return {key: named_heads(item, made) for key, item in value.items()}
    return value


IDENTITY = ("-c", "user.name=stub", "-c", "user.email=stub@example.invalid", "-c", "commit.gpgsign=false")


UPSTREAM_IDENTITY = {
    "GIT_AUTHOR_NAME": "stub upstream",
    "GIT_AUTHOR_EMAIL": "stub@example.invalid",
    "GIT_COMMITTER_NAME": "stub upstream",
    "GIT_COMMITTER_EMAIL": "stub@example.invalid",
}


def git_in(tree: str, *args: str, check: bool = True,
           env: Mapping[str, str] | None = None) -> subprocess.CompletedProcess:
    """Run git in `tree`; `env` overlays the inherited environment, `None` inherits it unchanged."""
    return subprocess.run(["git", "-C", tree, *IDENTITY, *args], capture_output=True, text=True, check=check,
                          **({} if env is None else {"env": {**os.environ, **env}}))


def upstream_effect(effect: dict) -> None:
    """Commit the effect's file to the `main` of the effect's bare repository, as `stub upstream`."""
    clone = tempfile.mkdtemp(prefix="stub-upstream-")
    try:
        subprocess.run(["git", "clone", "-q", "--branch", "main", effect["bare"], clone],
                       capture_output=True, text=True, check=True)
        target = Path(clone) / effect["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(effect["text"], encoding="utf-8")
        git_in(clone, "add", effect["path"])
        git_in(clone, "commit", "-q", "-m", "stub upstream", env=UPSTREAM_IDENTITY)
        git_in(clone, "push", "-q", effect["bare"], "HEAD:refs/heads/main")
    finally:
        shutil.rmtree(clone, ignore_errors=True)


def blocker_effect(effect: dict) -> None:
    """Commit the effect's file onto the tip of the effect's local branch, by plumbing: no worktree and no checkout."""
    scratch = tempfile.mkdtemp(prefix="stub-blocker-")
    env = {**os.environ, **UPSTREAM_IDENTITY, "GIT_INDEX_FILE": str(Path(scratch) / "index")}

    def git(*args: str, text: str | None = None) -> str:
        done = subprocess.run(["git", "-C", effect["repo"], *args], capture_output=True, text=True, check=True, env=env,
                              input=text)
        return done.stdout.strip()

    try:
        tip = git("rev-parse", f"refs/heads/{effect['branch']}")
        git("read-tree", tip)
        blob = git("hash-object", "-w", "--stdin", text=effect["text"])
        git("update-index", "--add", "--cacheinfo", f"100644,{blob},{effect['path']}")
        commit = git("commit-tree", git("write-tree"), "-p", tip, "-m", "stub blocker")
        git("update-ref", f"refs/heads/{effect['branch']}", commit, tip)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def merge_effect(effect: dict) -> None:
    """Merge `origin/main` (or the effect's `ref`) into the worktree; resolve a conflict with the given files, else abort it."""
    tree = effect["worktree"]
    git_in(tree, "fetch", "-q", "origin")
    merged = git_in(tree, "merge", "--no-edit", effect.get("ref", "origin/main"), check=False)
    if merged.returncode == 0:
        return
    conflicted = git_in(tree, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode == 0
    if not conflicted:
        raise subprocess.CalledProcessError(merged.returncode, "git merge", merged.stdout, merged.stderr)
    if not effect.get("resolve"):
        git_in(tree, "merge", "--abort")
        return
    for path, text in effect["resolve"].items():
        (Path(tree) / path).write_text(text, encoding="utf-8")
        git_in(tree, "add", path)
    git_in(tree, "commit", "--no-edit")


def same_head_effect(effect: dict) -> str:
    return git_in(effect["worktree"], "rev-parse", "HEAD").stdout.strip()


def leave_effect(effect: dict) -> None:
    """Write the effect's file in the worktree and leave it untracked."""
    target = Path(effect["worktree"]) / effect["path"]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(effect["text"], encoding="utf-8")


def loose_effect(effect: dict) -> None:
    """Set the effect's git config and write its files in the working directory, committing none."""
    for key, value in effect.get("config", {}).items():
        git_in(os.getcwd(), "config", key, value)
    for path, text in effect["files"].items():
        target = Path(os.getcwd()) / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


def git_reading(*args: str) -> str | None:
    """The output of `git <args>` in the working directory, None outside a repository."""
    done = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    return done.stdout.strip() if done.returncode == 0 else None


def switch_effect(effect: dict) -> None:
    """Create and check out the effect's branch in the worktree, as a session that moved its branch."""
    git_in(effect["worktree"], "checkout", "-q", "-b", effect["branch"])


def install_effect(effect: dict) -> None:
    """Write the effect's file under `$HOME`, as an update that replaced an installed file."""
    target = Path(os.environ["HOME"]) / effect["path"]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(effect["text"], encoding="utf-8")


def session_number(log: str, key: str | None, session: str | None) -> int | None:
    """The k of `session` among the distinct session ids launched with `key` in `log`, counting from 1."""
    if session is None:
        return None
    seen: list[str] = []
    for line in Path(log).read_text(encoding="utf-8").splitlines():
        launch = json.loads(line)
        other = word_after(launch["argv"], "--session-id", "--resume")
        if launch["key"] == key and other is not None and other not in seen:
            seen.append(other)
    return seen.index(session) + 1 if session in seen else None


def reads_effect(paths: list[str], session: str | None) -> None:
    """Write `$HOME/.claude/projects/stub/<session>.jsonl`, one assistant `Read` tool_use line per path."""
    if session is None:
        return
    target = Path(os.environ["HOME"]) / ".claude/projects/stub" / f"{session}.jsonl"
    target.parent.mkdir(parents=True, exist_ok=True)
    lines = [{"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": f"toolu_{i}", "name": "Read", "input": {"file_path": path}}]}}
        for i, path in enumerate(paths)]
    target.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")


def run_entry(result: dict, scenario: dict, name: str | None, session: str | None = None) -> None:
    """Run the scenario entry's effects and set the result's answer."""
    if name is None:
        result.pop("structured_output", None)
    else:
        entry = scenario[name]
        if "reply" in entry:
            reply = dict(entry["reply"])
            if "commit" in entry:
                start, head = commit_effect(entry["commit"])
                if not entry["commit"].get("silent"):
                    reply["start_head"], reply["commit"] = start, head
            if "commit_again" in entry:
                _, reply["commit"] = commit_effect(entry["commit_again"])
            if "commits" in entry:
                reply = named_heads(reply, [commit_effect(effect) for effect in entry["commits"]])
            if reply.get("holds") == HOLDS_COMMIT:
                reply["holds"] = reply["commit"]
            if "upstream" in entry:
                upstream_effect(entry["upstream"])
            if "blocker" in entry:
                blocker_effect(entry["blocker"])
            if "merge" in entry:
                merge_effect(entry["merge"])
            if "same_head" in entry:
                reply["start_head"] = reply["commit"] = same_head_effect(entry["same_head"])
            if "leave" in entry:
                leave_effect(entry["leave"])
            if "loose" in entry:
                loose_effect(entry["loose"])
            if "switch" in entry:
                switch_effect(entry["switch"])
            if "install" in entry:
                install_effect(entry["install"])
            if "reads" in entry:
                reads_effect(entry["reads"], session)
            if "result" in entry:  # the bound result replaces the normal one, after every other effect
                bound = json.loads((NORMAL.parent / f"result-{entry['result']}.json").read_text(encoding="utf-8"))
                result.clear()
                result.update(bound, **({"session_id": session} if session is not None else {}))
                return
            if entry.get("miss") is True:  # every effect ran, and the session gave no structured answer
                result.pop("structured_output", None)
                return
            entry = reply
        # these schemas also require `obsolete_facts`
        if re.match(r"(implement\b|outline\b|plan(-revise)?(?![\w-]))", name) and isinstance(entry, dict):
            entry = {"obsolete_facts": "", **entry}
        result["structured_output"] = entry


def main(argv: list[str]) -> int:
    scenario = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    log, words = argv[1], argv[2:]
    prompt = sys.stdin.read()
    step, visit = step_and_visit(words)
    session = word_after(words, "--session-id", "--resume")
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"argv": words, "cwd": os.getcwd(), "key": step, "prompt": prompt,
                                 "status": git_reading("status", "--porcelain"),
                                 "head": git_reading("rev-parse", "HEAD")}, sort_keys=True) + "\n")
    number = session_number(log, step, session)
    name = next((n for n in (f"{step}#{number}", f"{step}.{visit}", step) if n in scenario), None)
    answer = os.environ.get("CLAUDE_ACCOUNT_ANSWER")
    if answer:
        Path(answer).write_text(json.dumps({"account": "stub"}), encoding="utf-8")
    result = json.loads(NORMAL.read_text(encoding="utf-8"))
    record = Path(log + ".sessions") / f"{session}.json" if session is not None else None
    if session is not None:
        result["session_id"] = session
    if "--resume" in words and record is not None and record.exists():
        result["structured_output"] = json.loads(record.read_text(encoding="utf-8"))["structured_output"]
    else:
        if record is not None:
            record.unlink(missing_ok=True)
        slept = Path(log + ".slept") / str(name)
        if "--resume" not in words and name is not None and not slept.exists():
            slept.parent.mkdir(parents=True, exist_ok=True)
            slept.touch()
            time.sleep(scenario[name].get("sleep", 0))
        run_entry(result, scenario, name, session)
        if record is not None and "structured_output" in result:
            record.parent.mkdir(parents=True, exist_ok=True)
            scratch = record.with_suffix(".json.tmp")
            scratch.write_text(json.dumps({"structured_output": result["structured_output"]}), encoding="utf-8")
            os.replace(scratch, record)
    try:
        sys.stdout.write(json.dumps(result))
        sys.stdout.flush()
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
