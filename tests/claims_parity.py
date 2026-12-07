"""The claims commands' recorded parity corpus: record it from the Python, replay it against any implementation.

`python3 tests/claims_parity.py` replays every case of `tests/fixtures/claims-parity/*.json` against
the implementation named on its command line and prints `<case>: same` or `<case>: differs (<what>)`
per case, with `<what>` the comma-joined parts that differ (`exit`, `stdout`, `gh calls`, `cache`), then
`parity: <n> cases, <d> differ`. It exits 0 only when `d` is 0 and `n` is above 0.
`--only` takes one or several comma-separated prefixes (`--only acquire,usage`): a case is replayed
when its name starts with any of them.

`--forge-claim "<argv prefix>"` (required: the Python forge-claim is deleted, so no default names one),
`--owner-actions "<argv prefix>"`, `--previous-forge-claim "<argv prefix>"` and `--previous-owner-actions "<argv prefix>"`
name the implementations of `forge-claim` and `owner-actions`, and the previous generation of each that a
case's `then` step runs. None has a default: no Python entry runs either command. A selection
holding an `owner-actions` case with no `--owner-actions`, or a case with a `then` step and no
`--previous-forge-claim` (a `forge-claim` case) or `--previous-owner-actions` (an `owner-actions` case), exits 2
naming the option, and is never skipped. The case's argv is appended
to the prefix. `--record` runs each case of `CASES` against that implementation twice, refuses a case whose
two runs differ, and writes the corpus (it needs the same options): it is the one way the corpus changes, and the
implementation changing on purpose is its one reason. The module imports nothing of `agent_tools.claims`.

Each case runs in a fresh temporary sandbox, removed after the case: the stateful fake `gh` of
`forge_world.py` serves one issue's comments (an unregistered call exits 64, a visible token exits
65), `HOME` is empty inside it, and the child's environment is fixed: `PATH` is the fake `bin`
alone, `COLUMNS=80`, `LC_ALL=C.UTF-8`, `TZ=UTC`, a harness `GITHUB_TOKEN` that must never reach `gh`,
and `CLAUDE_CODE_SESSION_ID` and `CONSOLE_SPRINT_ID` only as the case sets them. The sandbox root
reads `<ROOT>` in every recorded argv, stdout and `gh` call.

The clock: every case's environment carries `CLAIMS_PARITY_CLOCK`, the fake clock's start in seconds
(`CLOCK_START`). It is the contract an implementation honours: it reads its time from a clock that starts
there and that `sleep` advances without waiting. `time` is never patched globally, so a `gh` timeout and
the fake `gh` itself keep real time. A case run (its `then` step included, one allowance for both) that outlasts `REAL_LIMIT` real seconds (far below the land
lock's `POLL`) is killed and printed `<case>: refused (waited on real time)`: replay counts it as
differing and `--record` refuses to record it.

A case's `refs` arrange key serves the repository's git refs (`ForgeWorld.ref_store`): `{"refs": {<ref>:
<sha>}, "changes": [{"ref": <ref>, "after": <n>, "value": <sha or null>}]}`. After the n-th read of a ref
it takes the value, and null deletes it, so a `--wait` sees the lock freed on a chosen poll.

An `owner-actions` case may carry a `then` step, `{"argv": [...], "stdin": <text or null>, "cwd": <path>}` (`cwd` is
optional and defaults to the main step's), run in the same sandbox after the main step by the implementation
`--previous-owner-actions` names: the rollback case runs a `refresh` on `--owner-actions`, then the previous
generation's `statusline` on the cache it wrote. Its exit and stdout are recorded as the result's `then` (with its
`gh` calls when it made any: the statusline makes none), and a difference there prints as its own part
(`then exit`, `then stdout`). A `forge-claim` case's `then` step is run by `--previous-forge-claim`, below.

An `owner-actions` case arranges the state root under `HOME`: a fleet registry naming sandbox
checkouts (`<ROOT>/checkouts/<name>`), each with a `.git/config` carrying its `origin`, and cache
entries whose `oldest` and file mtime are given as seconds before now and resolved against the clock
when the case runs, so no absolute time is stored and a fresh entry never spawns a detached refresh.
A case that sets `record_cache` also records the bytes of every cache entry the run left.
The search query `gh` is asked is the harness's own `QUERY`, shown as `<QUERY>` in the corpus.

A background process an implementation would start (a `hold --detach`'s beater, a kept place's keeper) is not
started under replay: the environment carries `CLAIMS_PARITY_SPAWNED`, a file the implementation appends one JSON
line to for each, its argv from the verb `land` on, and it answers the pid 4242; the harness records the lines as
`spawned` in a result that has any, and a difference there is a difference of the run. `CLAIMS_PARITY_OWNER` (a
case's `env`) is the owner process, `<pid> <start time>`, the implementation names to it; unset, it has none.
`CLAIMS_PARITY_OWNER_ABOVE` is the owner of a keeper started from a step (`--from-step`): the session above it.

`--previous-forge-claim "<argv prefix>"` names the previous generation of `forge-claim` (its program is looked up on the
harness's `PATH`, a file argument made absolute), the one that must read what
the implementation under test wrote. A forge-claim case may carry a `then` step, `{"argv": [...], "stdin": ...}`: it
runs after the case's own argv, in the same sandbox, with the same environment (so the same fake clock start), by the
previous generation, and its `exit`, `stdout` and the `gh` calls it made are the result's `then`; a difference there is
reported `then exit`, `then stdout` or `then gh calls`. `--record` has the one `--forge-claim` implementation run both
steps of a forge-claim case (an owner-actions case's `then` step is `--previous-owner-actions`' there too). A selection holding a `then` case without the option exits 2 naming it: such a case is never skipped.

A transient forge error sleeps for forge-claim's backoff (20 s, then 40 s) on the fake clock, so the corpus holds
non-transient errors and the transient ones whose hidden `--tries` caps the retry at one or two tries.
"""
import argparse
import hashlib
import json
import shlex
import shutil
import os
import re
import signal
import subprocess
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from forge_world import ForgeWorld  # noqa: E402 -- after the path line

CORPUS = HERE / "fixtures" / "claims-parity"
SOURCE_ROOT = HERE.parent / "python"
OPTIONS = {"owner-actions": "--owner-actions", "previous-forge-claim": "--previous-forge-claim",
           "previous-owner-actions": "--previous-owner-actions"}
TOKEN = "harness-token"
REAL_LIMIT = 30  # real seconds a case run may take: far below the land lock's POLL, far above the slowest case
CLOCK_START = "1000"  # CLAIMS_PARITY_CLOCK: the fake clock's start, in seconds
ROOT = "<ROOT>"
QUERY_MARK = "<QUERY>"
SLUG, ISSUE = "octo/widgets", 7
SERVER_DATE = "Fri, 06 Nov 2026 10:00:00 GMT"
CLOCK = "2026-11-06T10:00:00Z"  # the same instant, for a comment the fake forge writes
OLD = "2026-11-01T00:00:00Z"  # five days before the server's now: past the 72 hour abandonment
STALE_ONLY = "2026-11-04T10:00:00Z"  # 48 hours before the server's now: stale, not abandoned
RECENT = "2026-11-06T09:00:00Z"
ME, OTHER, BATCH = "host-a/session-a", "host-b/session-b", "host-a/b-1e2d"
SESSION, SPRINT = "0a1b2c3d-1111-2222-3333-444455556666", "0123456789abcdef"
NOW = ["api", "--include", "rate_limit"]
LIST = ["api", "--paginate", "--slurp", f"repos/{SLUG}/issues/{ISSUE}/comments?per_page=100"]
PUSH = ["api", f"repos/{SLUG}/activity?ref=refs/heads/topic&activity_type=push&per_page=1"]
PRS = ["api", f"repos/{SLUG}/pulls?state=all&head=octo:topic&per_page=100"]
# The search `owner-actions refresh` asks of GitHub, byte for byte: a changed query is a changed call.
QUERY = """query($owner: String!, $name: String!, $search: String!, $after: String) {
  repository(owner: $owner, name: $name) { label(name: "owner-action") { name } }
  search(query: $search, type: ISSUE, first: 100, after: $after) {
    issueCount
    pageInfo { hasNextPage endCursor }
    nodes {
      ... on Issue {
        labels(first: 100) { totalCount nodes { name } }
        timelineItems(itemTypes: [LABELED_EVENT], last: 100) { totalCount nodes { ... on LabeledEvent { createdAt label { name } } } }
      }
      ... on PullRequest {
        labels(first: 100) { totalCount nodes { name } }
        timelineItems(itemTypes: [LABELED_EVENT], last: 100) { totalCount nodes { ... on LabeledEvent { createdAt label { name } } } }
      }
    }
  }
}"""
FORBIDDEN = {"exit": 1, "stderr": "gh: Forbidden (HTTP 403)"}
BAD_GATEWAY = {"exit": 1, "stderr": "gh: Server Error (HTTP 502)"}  # a transport error: forge-claim retries it
LABEL_ROUTES = [
    ["api", "-X", "POST", f"repos/{SLUG}/labels", "-f", "name=in-progress", "-f", "color=FBCA04"],
    ["api", "-X", "POST", f"repos/{SLUG}/issues/{ISSUE}/labels", "-f", "labels[]=in-progress"],
    ["api", "-X", "DELETE", f"repos/{SLUG}/issues/{ISSUE}/labels/in-progress"],
    ["api", "-X", "POST", f"repos/{SLUG}/labels", "-f", "name=owner-action", "-f", "color=D93F0B"],
    ["api", "-X", "POST", f"repos/{SLUG}/issues/{ISSUE}/labels", "-f", "labels[]=owner-action"],
    ["api", "-X", "DELETE", f"repos/{SLUG}/issues/{ISSUE}/labels/owner-action"],
    ["api", "-X", "POST", f"repos/{SLUG}/labels", "-f", "name=owner-answered", "-f", "color=0E8A16"],
    ["api", "-X", "POST", f"repos/{SLUG}/issues/{ISSUE}/labels", "-f", "labels[]=owner-answered"],
    ["api", "-X", "DELETE", f"repos/{SLUG}/issues/{ISSUE}/labels/owner-answered"],
]


class WaitedOnRealTime(Exception):
    """A case run outlasted `REAL_LIMIT`: the implementation waits on real time, not on the fake clock."""


class _Sandbox(unittest.TestCase):
    """The owner of one case's cleanups: `ForgeWorld` hangs its temporary directory on a test case."""

    def runTest(self) -> None:  # unittest requires the method; the case is never run as a test
        raise AssertionError("not a test")


def _replaced(value, old: str, new: str):
    """`value` with `old` replaced by `new` in every string, through lists and dicts."""
    if isinstance(value, str):
        return value.replace(old, new)
    if isinstance(value, list):
        return [_replaced(item, old, new) for item in value]
    if isinstance(value, dict):
        return {key: _replaced(item, old, new) for key, item in value.items()}
    return value


def _normalized(value, root: str):
    """`value` with the sandbox root replaced by `<ROOT>` and the search query by `<QUERY>`."""
    return _replaced(_replaced(value, root, ROOT), QUERY, QUERY_MARK)


def _iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _arrange_owner_actions(arrange: dict, root: Path) -> None:
    """The fleet registry, the checkouts and the cache entries of an `owner-actions` case."""
    state = root / "home" / ".agents" / "state"
    for name, origin in arrange.get("checkouts", {}).items():
        (root / "checkouts" / name / ".git").mkdir(parents=True)
        if origin is not None:
            (root / "checkouts" / name / ".git" / "config").write_text(
                f'[core]\n\trepositoryformatversion = 0\n[remote "origin"]\n\turl = {origin}\n', encoding="utf-8")
    for sub in arrange.get("subdirectories", []):
        (root / "checkouts" / sub).mkdir(parents=True, exist_ok=True)
    registry = state / "fleet" / "registry.json"
    if "registry_text" in arrange:
        registry.parent.mkdir(parents=True)
        registry.write_text(arrange["registry_text"], encoding="utf-8")
    elif "fleet" in arrange:
        registry.parent.mkdir(parents=True)
        projects = [{"project_id": name, "root": str(root / "checkouts" / name)} for name in arrange["fleet"]]
        registry.write_text(json.dumps({"schema_version": 1, "projects": projects}), encoding="utf-8")
    now = time.time()
    for entry in arrange.get("cache", []):
        owner, name = entry["repo"].split("/", 1)
        path = state / "owner-actions" / owner / f"{name}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        oldest = entry["oldest_ago"]
        written = {"schema_version": 2, "repo": entry["repo"], "count": entry["count"],
                   "oldest": None if oldest is None else _iso(datetime.fromtimestamp(now - oldest, timezone.utc)),
                   "answered": entry["answered"]}
        path.write_text(json.dumps(written, sort_keys=True) + "\n", encoding="utf-8")
        os.utime(path, (now - entry["age"], now - entry["age"]))


def _cache_bytes(root: Path) -> dict[str, str]:
    """The text of every cache entry under the sandbox state root, by `owner/name`, line endings as written."""
    base = root / "home" / ".agents" / "state" / "owner-actions"
    return {str(path.relative_to(base))[: -len(".json")]: path.read_bytes().decode("utf-8")
            for path in sorted(base.rglob("*.json"))} if base.is_dir() else {}


def _arrange(world: ForgeWorld, arrange: dict) -> None:
    slug, issue = arrange.get("repo", SLUG), arrange.get("issue", ISSUE)
    if arrange.get("labels", True):
        for argv in LABEL_ROUTES:
            world.respond("gh", argv)
    comments = [{"created_at": c["updated_at"], "author_association": "OWNER", "user": {"login": "octo"}, **c}
                for c in arrange.get("comments", [])]
    if arrange.get("store", True):
        world.comment_store(slug, issue, comments, next_id=arrange.get("next_id", 40),
                            clock=arrange.get("clock", CLOCK), default_association="OWNER")
    if "refs" in arrange:
        world.ref_store(slug, arrange["refs"].get("refs"), changes=arrange["refs"].get("changes", ()))
    for response in arrange.get("gh", []):
        world.respond("gh", _replaced(response["argv"], QUERY_MARK, QUERY), exit=response.get("exit", 0),
                      stdout=response.get("stdout", ""), stderr=response.get("stderr", ""))


def _run(command: list[str], stdin: str, env: dict[str, str], cwd: Path, deadline: float) -> subprocess.CompletedProcess:
    """`command` run to completion, or (past the monotonic `deadline`) killed with its children: `WaitedOnRealTime`."""
    child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, env=env, cwd=cwd, start_new_session=True)
    try:
        stdout, stderr = child.communicate(stdin, timeout=max(0.0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        os.killpg(child.pid, signal.SIGKILL)
        child.communicate()
        raise WaitedOnRealTime from None
    return subprocess.CompletedProcess(command, child.returncode, stdout, stderr)


def run_case(case: dict, prefix: list[str], previous: list[str] | None = None) -> dict:
    """The result of one case against the implementation `prefix`: exit, stdout and the `gh` calls, and, for a
    case with a `then` step, that step's exit, stdout and (when it made any) `gh` calls, run by `previous`;
    `WaitedOnRealTime` when the run outlasts `REAL_LIMIT`."""
    deadline = time.monotonic() + REAL_LIMIT  # one allowance for the case and its `then` step together
    sandbox = _Sandbox()
    try:
        world = ForgeWorld(sandbox)
        root = str(world.state.parent)
        (world.state.parent / "home").mkdir()
        _arrange(world, case["arrange"])
        _arrange_owner_actions(case["arrange"], world.state.parent)
        files = case["arrange"].get("files", {})
        (world.state.parent / "files").mkdir()
        for name, text in files.items():
            (world.state.parent / "files" / name).write_text(text, encoding="utf-8")
        env = {"PATH": str(world.bin), "FORGE_WORLD": str(world.state), "HOME": f"{root}/home",
               "COLUMNS": "80", "LC_ALL": "C.UTF-8", "TZ": "UTC", "GITHUB_TOKEN": TOKEN,
               "PYTHONPATH": str(SOURCE_ROOT), "PYTHONDONTWRITEBYTECODE": "1", "CLAIMS_PARITY_CLOCK": CLOCK_START,
               "CLAIMS_PARITY_SPAWNED": f"{root}/spawned.jsonl",
               **{key: value.replace(ROOT, root) for key, value in case.get("env", {}).items()}}
        argv = [arg.replace(ROOT, root) for arg in case["argv"]]
        done = _run([*prefix, *argv], (case.get("stdin") or "").replace(ROOT, root), env, world.checkout, deadline)
        calls = [{"tool": c["tool"], "argv": c["argv"], "stdin": c["stdin"]} for c in world.calls()]
        result = {"exit": done.returncode, "stdout": done.stdout, "gh": calls}
        then = case.get("then")
        if then:
            if previous is None:
                raise ValueError(f"{case['name']} has a then step and no previous implementation")
            after = _run([*previous, *[arg.replace(ROOT, root) for arg in then["argv"]]],
                         (then.get("stdin") or "").replace(ROOT, root), env,
                         Path(then["cwd"].replace(ROOT, root)) if "cwd" in then else world.checkout, deadline)
            later = [{"tool": c["tool"], "argv": c["argv"], "stdin": c["stdin"]} for c in world.calls()[len(calls):]]
        spawned = world.state.parent / "spawned.jsonl"
        if spawned.exists():
            result["spawned"] = [json.loads(line) for line in spawned.read_text(encoding="utf-8").splitlines()]
        if case["arrange"].get("record_cache"):
            result["cache"] = _cache_bytes(world.state.parent)
        if then:
            result["then"] = {"exit": after.returncode, "stdout": after.stdout, **({"gh": later} if later else {})}
        return _normalized(result, root)
    finally:
        sandbox.doCleanups()


def _argparse_neutral(stdout):
    """`stdout` with the wording argparse changed between Python releases made equal: the quotes round
    the choices of `(choose from 'a', 'b')`, and where help and usage text wraps. A stdout that is not
    argparse's usage or help, or an error line carrying that wording, is returned unchanged."""
    if not isinstance(stdout, str):
        return stdout
    stdout = re.sub(r"\(choose from ([^)]*)\)", lambda m: "(choose from " + m.group(1).replace("'", "") + ")", stdout)
    return " ".join(stdout.split()) if stdout.startswith("usage:") else stdout


def differences(recorded: dict, got: dict) -> list[str]:
    parts = (("exit", "exit"), ("stdout", "stdout"), ("gh calls", "gh"), ("cache", "cache"), ("spawned", "spawned"))
    found = [name for name, key in parts
             if (_argparse_neutral(recorded.get(key)) != _argparse_neutral(got.get(key)) if key == "stdout"
                 else recorded.get(key) != got.get(key))]
    if "then" in recorded or "then" in got:
        found += [f"then {name}" for name in differences(recorded.get("then") or {}, got.get("then") or {})]
    return found


def load_corpus(directory: Path) -> list[tuple[str, dict]]:
    """Every case of every corpus file under `directory`, each with its command's name."""
    cases = []
    for path in sorted(directory.glob("*.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        cases += [(document["command"], case) for case in document["cases"]]
    return cases


def only_prefixes(only: str) -> tuple[str, ...]:
    """The prefixes `--only` names; an omitted option names the empty prefix every case starts with, and an
    empty element of a list (`acquire,`) is refused, since it would select every case."""
    starts = tuple(only.split(","))
    if only and "" in starts:
        raise ValueError(f"--only names an empty prefix: {only!r}")
    return starts


def missing_options(cases: list[tuple[str, dict]], prefixes: dict[str, list[str] | None]) -> list[str]:
    """The options a selection needs and no implementation was named for: `--owner-actions` for an
    `owner-actions` case, and for a case with a `then` step the previous generation of its command
    (`--previous-forge-claim` or `--previous-owner-actions`)."""
    needs = {"owner-actions": any(command == "owner-actions" for command, _ in cases),
             **{f"previous-{name}": any(command == name and "then" in case for command, case in cases)
                for name in ("forge-claim", "owner-actions")}}
    return [OPTIONS[key] for key, needed in needs.items() if needed and prefixes.get(key) is None]


def select_cases(directory: Path, only: str = "") -> list[tuple[str, dict]]:
    """The cases of the corpus under `directory` whose names start with one of the `only` prefixes."""
    starts = only_prefixes(only)
    return [(command, case) for command, case in load_corpus(directory) if case["name"].startswith(starts)]


def replay(cases: list[tuple[str, dict]], prefixes: dict[str, list[str]]) -> int:
    differing = 0
    for command, case in cases:
        try:
            got = run_case(case, prefixes[command], prefixes.get(f"previous-{command}"))
        except WaitedOnRealTime:
            differing += 1
            print(f"{case['name']}: refused (waited on real time)", flush=True)
            continue
        diff = differences(case["result"], got)
        differing += bool(diff)
        print(f"{case['name']}: " + (f"differs ({', '.join(diff)})" if diff else "same"), flush=True)
    print(f"parity: {len(cases)} cases, {differing} differ")
    return 0 if cases and not differing else 1


def form_of(argv: list[str]) -> str:
    """The call form of an argv: its leading words, then its sorted set of flags."""
    words = argv[: next((i for i, a in enumerate(argv) if a.startswith("-")), len(argv))]
    flags = sorted({arg for arg in argv if arg.startswith("-")})
    return " ".join([*words, *flags])


def record(directory: Path, prefixes: dict[str, list[str]]) -> int:
    documents: dict[str, list[dict]] = {}
    for command, case in CASES:
        try:
            previous = prefixes[command] if command == "forge-claim" else prefixes.get(f"previous-{command}")
            first = run_case(case, prefixes[command], previous)
            second = run_case(case, prefixes[command], previous)
        except WaitedOnRealTime:
            print(f"{case['name']}: refused (waited on real time), not recorded")
            return 1
        if first != second:
            print(f"{case['name']}: two runs differ, not recorded")
            return 1
        documents.setdefault(command, []).append({**case, "form": form_of(case["argv"]), "result": first})
        print(f"{case['name']}: recorded", flush=True)
    directory.mkdir(parents=True, exist_ok=True)
    for command, cases in documents.items():
        text = json.dumps({"command": command, "cases": cases}, indent=1, ensure_ascii=False)
        (directory / f"{command}.json").write_text(text + "\n", encoding="utf-8")
    print(f"recorded: {sum(map(len, documents.values()))} cases")
    return 0


def marker(kind: str, fields: dict[str, str], sentence: str, extra: str = "") -> str:
    """A marker comment body, spelled by its grammar: one `agent:` line, a sentence, an optional extra."""
    first = f"<!-- agent:{kind} v1" + "".join(f" {k}={v}" for k, v in fields.items()) + " -->"
    return f"{first}\n{sentence}" + (f"\n{extra}" if extra else "")


def claim(cid: int, holder: str, updated: str = RECENT, **extra: str) -> dict:
    body = marker("claim", {"issue": str(ISSUE), "holder": holder, **extra}, f"Claimed by {holder}.")
    return {"id": cid, "body": body, "updated_at": updated}


def ended(cid: int, of: int, reason: str = "done", updated: str = RECENT) -> dict:
    body = marker("end", {"of": str(of), "reason": reason}, f"Ends marker comment {of} ({reason}).")
    return {"id": cid, "body": body, "updated_at": updated}


def prompt(cid: int, of: int, holder: str, ticked: bool = False, updated: str = RECENT) -> dict:
    fields = {"issue": str(ISSUE), "reason": "stale-claim", "claim": str(of)}
    sentence = f"The claim of {holder} has had no renewal, push or pull request activity for 24 hours."
    body = marker("owner-action", fields, sentence, f"- [{'x' if ticked else ' '}] Release this claim")
    return {"id": cid, "body": body, "updated_at": updated}


def verify_prompt(cid: int) -> dict:
    fields = {"reason": "verify-ask", "block": "10.0123456789abcdef", "check": "0", "host": "host-a"}
    body = marker("owner-action", fields, "AC1: the owner's answer is needed.",
                  "Is the dock icon bright?\n\n- [ ] Accept\n- [ ] Reject")
    return {"id": cid, "body": body, "updated_at": RECENT}


def now_reply() -> dict:
    return {"argv": NOW, "stdout": f"HTTP/2.0 200 OK\nDate: {SERVER_DATE}\n\n{{}}"}


def case(name: str, argv: list[str], comments=(), env=None, gh=(), stdin=None,
         store: bool = True, files=None) -> tuple[str, dict]:
    """One case: the comments the fake forge holds, or (`store` false) only the registered `gh` replies;
    `files` (name to text) are written under `<ROOT>/files` before the run."""
    arrange = {"repo": SLUG, "issue": ISSUE, "store": store, "comments": list(comments), "next_id": 40,
               "clock": CLOCK, "labels": True, "gh": list(gh), **({"files": files} if files else {})}
    return "forge-claim", {"name": name, "argv": argv, "stdin": stdin, "env": env or {}, "arrange": arrange}


def verb(name: str, holder: str = ME, *flags: str) -> list[str]:
    return [name, "--repo", SLUG, "--issue", str(ISSUE), "--holder", holder, *flags]


def forge_cases() -> list[tuple[str, dict]]:
    identity = {"CLAUDE_CODE_SESSION_ID": SESSION, "CONSOLE_SPRINT_ID": SPRINT}
    held = claim(5, ME)
    down = [{"argv": LIST, **FORBIDDEN}]
    clock = [now_reply()]
    cases = [
        case("acquire/free-issue", verb("acquire")),
        case("acquire/free-issue-with-branch", verb("acquire", ME, "--branch", "issue-7-x")),
        case("acquire/batch-holder", verb("acquire", BATCH, "--branch", "issue-7-x")),
        case("acquire/session-and-sprint-recorded", verb("acquire"), env=identity),
        case("acquire/after-a-release", verb("acquire"), [claim(5, OTHER), ended(6, 5)]),
        case("acquire/own-claim-resumes", verb("acquire"), [held]),
        case("acquire/own-claim-resumes-with-branch", verb("acquire", ME, "--branch", "issue-7-x"), [held]),
        case("acquire/held-by-another", verb("acquire"), [claim(5, OTHER)], gh=clock),
        case("acquire/stale-claim-is-not-stolen", verb("acquire", ME, "--branch", "issue-7-x"),
             [claim(5, OTHER, STALE_ONLY)], gh=clock),
        case("acquire/abandoned-claim-is-released", verb("acquire"), [claim(5, OTHER, OLD)], gh=clock),
        case("acquire/forge-error", verb("acquire"), gh=down, store=False),
        case("renew/held", verb("renew"), [held]),
        case("renew/held-with-branch", verb("renew", ME, "--branch", "issue-7-x"), [held]),
        case("renew/second-renewal", verb("renew"), [claim(5, ME, renewed="1")]),
        case("renew/batch-holder", verb("renew", BATCH, "--branch", "issue-7-x"), [claim(5, BATCH)]),
        case("renew/session-and-sprint-recorded", verb("renew"), [held], env=identity),
        case("renew/keeps-a-takeover-for-the-same-session",
             verb("renew"), [claim(5, ME, session=SESSION, sprint=SPRINT, took="9", tookbranch="-")],
             env=identity),
        case("renew/retires-the-stale-prompt", verb("renew"), [held, prompt(6, 5, ME)]),
        case("renew/not-held-by-this-holder", verb("renew"), [claim(5, OTHER)]),
        case("renew/not-held-on-a-free-issue", verb("renew")),
        case("renew/forge-error", verb("renew"), gh=down, store=False),
        case("release/default-reason", verb("release"), [held]),
        case("release/done", verb("release", ME, "--reason", "done"), [held]),
        case("release/skipped", verb("release", ME, "--reason", "skipped"), [held]),
        case("release/closed", verb("release", ME, "--reason", "closed"), [held]),
        case("release/batch-holder", verb("release", BATCH, "--reason", "done"), [claim(5, BATCH)]),
        case("release/retires-the-stale-prompt", verb("release", ME, "--reason", "done"), [held, prompt(6, 5, ME)]),
        case("release/repeat-after-a-release", verb("release"),
             [claim(5, ME, released="done"), ended(6, 5)]),
        case("release/repeat-finishes-an-interrupted-release", verb("release"), [held, ended(6, 5)]),
        case("release/a-repeat-with-another-reason-is-not-held", verb("release", ME, "--reason", "skipped"),
             [claim(5, ME, released="done"), ended(6, 5)]),
        case("release/not-held-on-a-free-issue", verb("release")),
        case("release/not-held-by-this-holder", verb("release", ME, "--reason", "done"), [claim(5, OTHER)]),
        case("release/forge-error", verb("release"), gh=down, store=False),
        case("park/held", verb("park", ME, "--stop", "verify-ask"), [held]),
        case("park/batch-holder", verb("park", BATCH, "--stop", "verify-ask"), [claim(5, BATCH)]),
        case("park/not-held-on-a-free-issue", verb("park", ME, "--stop", "verify-ask")),
        case("park/not-held-by-this-holder", verb("park", ME, "--stop", "verify-ask"), [claim(5, OTHER)]),
        case("park/forge-error", verb("park", ME, "--stop", "verify-ask"), gh=down, store=False),
        case("status/free", verb("status")),
        case("status/free-after-a-release", verb("status"), [claim(5, ME, released="done"), ended(6, 5)]),
        case("status/held-by-another", verb("status"), [claim(5, OTHER)], gh=clock),
        case("status/held-by-this-holder", verb("status"), [held], gh=clock),
        case("status/stale-posts-no-prompt", verb("status"), [claim(5, OTHER, STALE_ONLY)], gh=clock),
        case("status/stale-withdraws-a-posted-prompt", verb("status"),
             [claim(5, OTHER, STALE_ONLY), prompt(6, 5, OTHER)], gh=clock),
        case("status/stale-keeps-a-verify-prompt", verb("status"), [claim(5, OTHER, STALE_ONLY), verify_prompt(31)],
             gh=clock),
        case("status/abandoned-claim-is-released", verb("status"), [claim(5, OTHER, OLD)], gh=clock),
        case("status/a-push-keeps-the-claim-fresh", verb("status"), [claim(5, OTHER, OLD, branch="topic")],
             gh=[now_reply(), {"argv": PUSH, "stdout": json.dumps([{"timestamp": RECENT}])},
                 {"argv": PRS, "stdout": "[]"}]),
        case("status/a-pull-request-keeps-the-claim-fresh", verb("status"), [claim(5, OTHER, OLD, branch="topic")],
             gh=[now_reply(), {"argv": PUSH, "stdout": "[]"},
                 {"argv": PRS, "stdout": json.dumps([{"updated_at": RECENT}])}]),
        case("status/ticked-box-honoured", verb("status"),
             [claim(5, OTHER, OLD), prompt(6, 5, OTHER, ticked=True)], gh=clock),
        case("status/forge-error", verb("status"), gh=down, store=False),
    ]
    flags = ["--repo", SLUG, "--issue", str(ISSUE), "--holder", ME]
    usage = [
        ("no-arguments", []),
        ("unknown-verb", ["steal", *flags]),
        ("missing-repo", ["acquire", "--issue", "7", "--holder", ME]),
        ("missing-issue", ["renew", "--repo", SLUG, "--holder", ME]),
        ("missing-holder", ["status", "--repo", SLUG, "--issue", "7"]),
        ("repo-outside-its-pattern", verb("acquire")[:2] + ["no-slash"] + verb("acquire")[3:]),
        ("issue-zero", ["acquire", "--repo", SLUG, "--issue", "0", "--holder", ME]),
        ("issue-not-a-number", ["acquire", "--repo", SLUG, "--issue", "seven", "--holder", ME]),
        ("holder-without-a-slash", ["acquire", "--repo", SLUG, "--issue", "7", "--holder", "no-slash"]),
        ("branch-outside-its-pattern", verb("acquire", ME, "--branch", "bad branch")),
        ("reason-outside-its-pattern", verb("release", ME, "--reason", "not ok")),
        ("unknown-flag", verb("status", ME, "--bogus")),
        ("release-takes-no-branch", verb("release", ME, "--branch", "topic")),
        ("status-takes-no-reason", verb("status", ME, "--reason", "done")),
        ("renew-takes-no-reason", verb("renew", ME, "--reason", "done")),
        ("park-needs-a-stop", verb("park", ME)),
        ("stop-outside-its-pattern", verb("park", ME, "--stop", "Not Ok")),
        ("status-takes-no-stop", verb("status", ME, "--stop", "verify-ask")),
    ]
    cases += [case(f"usage/{name}", argv) for name, argv in usage]
    helps = [("top-level", ["-h"]), ("top-level-long", ["--help"]), ("acquire", ["acquire", "-h"]),
             ("renew", ["renew", "-h"]), ("release", ["release", "-h"]), ("park", ["park", "-h"]), ("status", ["status", "-h"])]
    return cases + [case(f"help/{name}", argv) for name, argv in helps]


SENTENCES = {
    "decision": "Delivery waits for the owner's choice: tick exactly one box under each question.",
    "conflict": "Landing stopped on a second merge conflict with the integration branch; "
                "resolve it on the branch, then relaunch the batch.",
    "needs-label": "A required check needs a label that only the owner applies.",
}
QUESTIONS = [{"question": "Which host runs the paid smoke test?", "options": ["Run it on host one.", "Run it on host two."]},
             {"question": "May the delivery push the scratch branch?", "options": ["Approve: push the scratch branch."]}]
OTHER_QUESTIONS = [{"question": "Which flag wins?", "options": ["The short one.", "The long one."]}]
UNTRUSTED = "NONE"


def action_marker(cid: int, reason: str, items=("Which flag?",), holder: str = ME, association: str = "OWNER") -> dict:
    body = marker("owner-action", {"issue": str(ISSUE), "reason": reason, "holder": holder}, SENTENCES[reason],
                  "\n".join(f"- {item}" for item in items))
    return {"id": cid, "body": body, "updated_at": RECENT, "author_association": association}


def digest(questions: list[dict]) -> str:
    text = json.dumps([[q["question"], q["options"]] for q in questions], separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def box_prompt(cid: int, questions=QUESTIONS, ticks=(), round_no: int = 1, opts: bool = True,
               clears: str = "", rec: str = "", association: str = "OWNER") -> dict:
    """A decision prompt; `ticks` holds (question index, option index) pairs to tick."""
    fields = {"issue": str(ISSUE), "reason": "decision", "holder": ME, "round": str(round_no),
              **({"opts": digest(questions)} if opts else {}), **({"rec": rec} if rec else {}),
              **({"clears": clears} if clears else {})}
    lines = []
    for qi, q in enumerate(questions):
        lines += ["", f"**Q{qi + 1}.** {q['question']}"]
        lines += [f"- [{'x' if (qi, oi) in ticks else ' '}] {o}" for oi, o in enumerate(q["options"])]
    body = marker("owner-action", fields, SENTENCES["decision"], "\n".join(lines))
    return {"id": cid, "body": body, "updated_at": RECENT, "author_association": association}


def oa(action: str, reason: str, *flags: str, holder: str | None = None) -> list[str]:
    extra = ["--holder", holder] if holder else []
    return ["owner-action", action, "--repo", SLUG, "--issue", str(ISSUE), *extra, "--reason", reason, *flags]


def at(name: str) -> str:
    return f"{ROOT}/files/{name}"


def owner_action_cases() -> list[tuple[str, dict]]:
    items = {"items.json": json.dumps(["Merge conflict in a.txt", "Merge conflict in b.txt"])}
    spaced = {"items.json": json.dumps(["  a   spaced\titem  ", "second"])}
    questions = {"questions.json": json.dumps(QUESTIONS)}
    recommended = [{**QUESTIONS[0], "recommended": "Run it on host two."}, QUESTIONS[1]]
    unmatched = [{**QUESTIONS[0], "recommended": "Run it nowhere."}, QUESTIONS[1]]
    down = [{"argv": LIST, **FORBIDDEN}]
    post = lambda reason, *flags, holder=ME: oa("post", reason, *flags, holder=holder)  # noqa: E731
    conflict = ("--items-file", at("items.json"))
    decide = ("--questions-file", at("questions.json"))
    live = action_marker(5, "conflict")
    cases = [
        case("owner-action/post/conflict-items-file", post("conflict", *conflict), files=items),
        case("owner-action/post/needs-label-items-file", post("needs-label", *conflict), files=items),
        case("owner-action/post/batch-holder", post("conflict", *conflict, holder=BATCH), files=items),
        case("owner-action/post/items-collapse-whitespace", post("conflict", *conflict), files=spaced),
        case("owner-action/post/re-adopts-a-live-marker", post("conflict", *conflict), [live], files=items),
        case("owner-action/post/another-reason-posts-its-own", post("needs-label", *conflict), [live], files=items),
        case("owner-action/post/after-an-ended-marker", post("conflict", *conflict),
             [live, ended(6, 5, "resolved")], files=items),
        case("owner-action/post/decision-questions-file", post("decision", *decide), files=questions),
        case("owner-action/post/decision-with-clears", post("decision", *decide, "--clears", "needs-triage"),
             files=questions),
        case("owner-action/post/decision-with-recommendation", post("decision", *decide),
             files={"questions.json": json.dumps(recommended)}),
        case("owner-action/post/decision-recommendation-matching-no-option", post("decision", *decide),
             files={"questions.json": json.dumps(unmatched)}),
        case("owner-action/post/decision-re-adopts-an-open-prompt", post("decision", *decide),
             [box_prompt(5)], files=questions),
        case("owner-action/post/decision-supersedes-a-prompt-of-other-questions", post("decision", *decide),
             [box_prompt(5, OTHER_QUESTIONS)], files=questions),
        case("owner-action/post/decision-supersedes-a-prompt-without-a-digest", post("decision", *decide),
             [box_prompt(5, opts=False)], files=questions),
        case("owner-action/post/decision-new-round-after-an-answered-prompt", post("decision", *decide),
             [box_prompt(5, ticks=[(0, 1), (1, 0)])], files=questions),
        case("owner-action/post/decision-ignores-an-untrusted-prompt", post("decision", *decide),
             [box_prompt(5, association=UNTRUSTED)], files=questions),
        case("owner-action/post/forge-error", post("conflict", *conflict), gh=down, store=False, files=items),
        case("owner-action/status/conflict-none", oa("status", "conflict")),
        case("owner-action/status/conflict-open", oa("status", "conflict"), [live]),
        case("owner-action/status/needs-label-open", oa("status", "needs-label"),
             [action_marker(5, "needs-label", ("Add label a", "Add label b"))]),
        case("owner-action/status/conflict-ignores-another-reason", oa("status", "conflict"),
             [action_marker(5, "needs-label")]),
        case("owner-action/status/decision-none", oa("status", "decision")),
        case("owner-action/status/decision-open-without-an-answer", oa("status", "decision"), [box_prompt(5)]),
        case("owner-action/status/decision-half-answered-is-open", oa("status", "decision"),
             [box_prompt(5, ticks=[(0, 0)])]),
        case("owner-action/status/decision-answered", oa("status", "decision"),
             [box_prompt(5, ticks=[(0, 1), (1, 0)])]),
        case("owner-action/status/decision-answered-with-a-recommendation", oa("status", "decision"),
             [box_prompt(5, ticks=[(0, 0), (1, 0)], rec="1.1", clears="needs-triage")]),
        case("owner-action/status/decision-without-a-digest-is-open", oa("status", "decision"),
             [box_prompt(5, opts=False, ticks=[(0, 0), (1, 0)])]),
        case("owner-action/status/decision-ignores-an-untrusted-prompt", oa("status", "decision"),
             [box_prompt(5, ticks=[(0, 0), (1, 0)], association=UNTRUSTED)]),
        case("owner-action/status/forge-error", oa("status", "decision"), gh=down, store=False),
        case("owner-action/end/conflict", oa("end", "conflict"), [live]),
        case("owner-action/end/conflict-none", oa("end", "conflict")),
        case("owner-action/end/needs-label", oa("end", "needs-label"), [action_marker(5, "needs-label")]),
        case("owner-action/end/needs-label-none", oa("end", "needs-label")),
        case("owner-action/end/conflict-keeps-the-label-while-another-lives", oa("end", "conflict"),
             [live, action_marker(6, "needs-label")]),
        case("owner-action/end/decision", oa("end", "decision"), [box_prompt(5)]),
        case("owner-action/end/decision-answered", oa("end", "decision"), [box_prompt(5, ticks=[(0, 1), (1, 0)])]),
        case("owner-action/end/decision-none", oa("end", "decision")),
        case("owner-action/end/decision-keeps-the-label-while-another-lives", oa("end", "decision"),
             [box_prompt(5), live]),
        case("owner-action/end/forge-error", oa("end", "conflict"), gh=down, store=False),
    ]
    flags = ["--repo", SLUG, "--issue", str(ISSUE)]
    usage = [
        ("no-action", ["owner-action"], None),
        ("unknown-action", ["owner-action", "steal", *flags, "--reason", "conflict"], None),
        ("post-missing-reason", ["owner-action", "post", *flags, "--holder", ME, *conflict], items),
        ("end-missing-reason", ["owner-action", "end", *flags], None),
        ("status-missing-reason", ["owner-action", "status", *flags], None),
        ("post-missing-holder", ["owner-action", "post", *flags, "--reason", "conflict", *conflict], items),
        ("post-missing-repo", ["owner-action", "post", "--issue", "7", "--holder", ME, "--reason", "conflict"], None),
        ("reason-outside-the-choices", oa("end", "stale-claim"), None),
        ("status-reason-outside-the-choices", oa("status", "bogus"), None),
        ("post-reason-outside-the-choices", post("done", *conflict), items),
        ("end-takes-no-holder", oa("end", "conflict", holder=ME), None),
        ("status-takes-no-items-file", oa("status", "conflict", *conflict), items),
        ("missing-items-file", post("conflict", "--items-file", at("absent.json")), None),
        ("missing-questions-file", post("decision", "--questions-file", at("absent.json")), None),
        ("items-file-is-not-json", post("conflict", *conflict), {"items.json": "{not json"}),
        ("items-file-holds-no-item", post("conflict", *conflict), {"items.json": "[]"}),
        ("items-file-holds-an-empty-item", post("conflict", *conflict), {"items.json": json.dumps(["  "])}),
        ("items-file-holds-too-many-items", post("conflict", *conflict),
         {"items.json": json.dumps([f"item {n}" for n in range(21)])}),
        ("items-file-is-not-an-array-of-strings", post("conflict", *conflict), {"items.json": json.dumps([1, 2])}),
        ("questions-file-needs-a-question-and-options", post("decision", *decide),
         {"questions.json": json.dumps([{"question": "Only a question?"}])}),
        ("questions-file-repeats-an-option", post("decision", *decide),
         {"questions.json": json.dumps([{"question": "Which?", "options": ["Same.", "Same."]}])}),
        ("questions-file-recommends-a-non-string", post("decision", *decide),
         {"questions.json": json.dumps([{"question": "Which?", "options": ["One."], "recommended": 1}])}),
        ("conflict-needs-an-items-file", post("conflict"), None),
        ("conflict-refuses-a-questions-file", post("conflict", *decide), questions),
        ("conflict-refuses-clears", post("conflict", *conflict, "--clears", "needs-triage"), items),
        ("decision-refuses-an-items-file", post("decision", *decide, "--items-file", at("items.json")),
         {**questions, **items}),
        ("decision-needs-a-questions-file", post("decision"), None),
        ("clears-outside-the-label-grammar", post("decision", *decide, "--clears", "has space"), questions),
    ]
    cases += [case(f"owner-action/usage/{name}", argv, files=files) for name, argv, files in usage]
    helps = [("owner-action", ["owner-action", "-h"]), ("post", ["owner-action", "post", "-h"]),
             ("end", ["owner-action", "end", "-h"]), ("status", ["owner-action", "status", "-h"])]
    return cases + [case(f"owner-action/help/{name}", argv) for name, argv in helps]

DAY, HOUR = 86400, 3600
FRESH = 60  # seconds old: inside the 15 minute freshness, so no statusline starts a refresh
CREATE_LABEL = ["api", "-X", "POST", f"repos/{SLUG}/labels", "-f", "name=owner-action", "-f", "color=D93F0B"]


def search_argv(slug: str, after: str | None = None) -> list[str]:
    owner, name = slug.split("/", 1)
    return ["api", "graphql", "-f", f"query={QUERY_MARK}", "-f", f"owner={owner}", "-f", f"name={name}",
            "-f", f"search=repo:{slug} is:open label:owner-action,agent:human-required,owner-answered",
            *(["-f", f"after={after}"] if after else [])]


def node(labels, events=(), label_total=None, event_total=None) -> dict:
    """A search node: its labels and its (label, createdAt) label events."""
    return {"labels": {"totalCount": len(labels) if label_total is None else label_total,
                       "nodes": [{"name": n} for n in labels]},
            "timelineItems": {"totalCount": len(events) if event_total is None else event_total,
                              "nodes": [{"createdAt": at, "label": {"name": n}} for n, at in events]}}


def answer(nodes, label_exists: bool = True, next_cursor: str | None = None, total: int | None = None) -> dict:
    return {"data": {"repository": {"label": {"name": "owner-action"} if label_exists else None},
                     "search": {"issueCount": len(nodes) if total is None else total,
                                "pageInfo": {"hasNextPage": next_cursor is not None, "endCursor": next_cursor},
                                "nodes": nodes}}}


def reply(slug: str, payload: dict, after: str | None = None) -> dict:
    return {"argv": search_argv(slug, after), "stdout": json.dumps(payload)}


def failing(slug: str) -> dict:
    return {"argv": search_argv(slug), **FORBIDDEN}


def oa_case(name: str, argv: list[str], stdin: str | None = None, **arrange) -> tuple[str, dict]:
    """One `owner-actions` case; `arrange` holds `checkouts`, `fleet`, `cache`, `gh` and the like."""
    full = {"store": False, "labels": False, "gh": [], **arrange}
    return "owner-actions", {"name": f"owner-actions/{name}", "argv": argv, "stdin": stdin, "env": {},
                             "arrange": full}


def entry(repo: str, count: int, answered: int, days: int | None, age: int = FRESH) -> dict:
    """A cache entry whose oldest label is `days` whole days (and an hour) old and whose file is `age` old."""
    return {"repo": repo, "count": count, "answered": answered, "age": age,
            "oldest_ago": None if days is None else days * DAY + HOUR}


def owner_actions_cases() -> list[tuple[str, dict]]:
    other = "octo/gadgets"
    t1, t2, t3 = "2026-10-20T00:00:00Z", "2026-11-01T00:00:00Z", "2026-11-03T08:30:00+02:00"
    needs = node(["owner-action"], [("owner-action", t2)])
    older = node(["agent:human-required"], [("agent:human-required", t1)])
    waiting = node(["owner-answered"])
    refresh = lambda *flags: ["refresh", "--repo", SLUG, *flags]  # noqa: E731
    keep = {"record_cache": True}
    cases = [
        oa_case("refresh/needs-you-with-the-oldest-label-time", refresh(), **keep,
                gh=[reply(SLUG, answer([needs, older, waiting, node(["unrelated"])]))]),
        oa_case("refresh/a-label-time-with-an-offset", refresh(), **keep,
                gh=[reply(SLUG, answer([node(["owner-action"], [("owner-action", t3)])]))]),
        oa_case("refresh/the-latest-event-of-each-label-counts", refresh(), **keep,
                gh=[reply(SLUG, answer([node(["owner-action"], [("owner-action", t1), ("owner-action", t2)])]))]),
        oa_case("refresh/answered-alone", refresh(), **keep,
                gh=[reply(SLUG, answer([waiting, node(["owner-answered", "in-progress"])]))]),
        oa_case("refresh/an-item-with-both-labels-needs-you", refresh(), **keep,
                gh=[reply(SLUG, answer([node(["owner-answered", "owner-action"], [("owner-action", t2)])]))]),
        oa_case("refresh/nothing-waits", refresh(), **keep, gh=[reply(SLUG, answer([]))]),
        oa_case("refresh/a-count-with-no-label-time", refresh(), **keep,
                gh=[reply(SLUG, answer([node(["owner-action"])]))]),
        oa_case("refresh/two-pages", refresh(), **keep,
                gh=[reply(SLUG, answer([needs], next_cursor="cursor-1", total=2)),
                    reply(SLUG, answer([older], total=2), after="cursor-1")]),
        oa_case("refresh/creates-the-missing-owner-action-label", refresh(), **keep,
                gh=[reply(SLUG, answer([needs], label_exists=False)), {"argv": CREATE_LABEL}]),
        oa_case("refresh/rewrites-an-existing-entry", refresh(), **keep, cache=[entry(SLUG, 9, 9, None, age=DAY)],
                gh=[reply(SLUG, answer([needs]))]),
        oa_case("refresh/forge-error", refresh(), **keep, gh=[failing(SLUG)]),
        oa_case("refresh/forge-error-leaves-the-old-entry", refresh(), **keep,
                cache=[entry(SLUG, 9, 9, None, age=DAY)], gh=[failing(SLUG)]),
        oa_case("refresh/truncated-labels-write-nothing", refresh(), **keep,
                gh=[reply(SLUG, answer([node(["owner-action"], [("owner-action", t2)], label_total=101)]))]),
        oa_case("refresh/truncated-label-events-write-nothing", refresh(), **keep,
                gh=[reply(SLUG, answer([node(["owner-action"], [], event_total=3)]))]),
        oa_case("refresh/fewer-nodes-than-the-search-count-write-nothing", refresh(), **keep,
                gh=[reply(SLUG, answer([needs], total=5))]),
        oa_case("refresh/an-unexpected-payload-writes-nothing", refresh(), **keep,
                gh=[{"argv": search_argv(SLUG), "stdout": "{}"}]),
        oa_case("refresh/a-malformed-label-time-writes-nothing", refresh(), **keep,
                gh=[reply(SLUG, answer([node(["owner-action"], [("owner-action", "yesterday")])]))]),
    ]
    both = {"checkouts": {"widgets": f"git@github.com:{SLUG}.git", "gadgets": f"https://github.com/{other}"},
            "fleet": ["widgets", "gadgets"]}
    cases += [
        oa_case("fleet-refresh/every-registered-repository", ["refresh"], **keep, **both,
                gh=[reply(SLUG, answer([needs, waiting])), reply(other, answer([older]))]),
        oa_case("fleet-refresh/one-failure-does-not-stop-the-rest", ["refresh"], **keep, **both,
                gh=[reply(SLUG, answer([needs])), failing(other)]),
        oa_case("fleet-refresh/every-repository-fails", ["refresh"], **keep, **both,
                gh=[failing(SLUG), failing(other)]),
        oa_case("fleet-refresh/a-project-without-a-github-origin-is-skipped", ["refresh"], **keep,
                checkouts={"widgets": f"git@github.com:{SLUG}.git", "plain": None,
                           "elsewhere": "https://example.com/octo/other.git"},
                fleet=["widgets", "plain", "elsewhere"], gh=[reply(SLUG, answer([needs]))]),
        oa_case("fleet-refresh/two-projects-one-repository", ["refresh"], **keep,
                checkouts={"a": f"git@github.com:{SLUG}.git", "b": f"https://github.com/{SLUG}"},
                fleet=["a", "b"], gh=[reply(SLUG, answer([needs]))]),
        oa_case("fleet-refresh/an-empty-fleet", ["refresh"], **keep),
        oa_case("fleet-refresh/an-empty-registry", ["refresh"], **keep, fleet=[]),
        oa_case("fleet-refresh/an-unreadable-registry", ["refresh"], **keep, registry_text="{not json"),
        oa_case("fleet-refresh/a-registry-of-the-wrong-shape", ["refresh"], **keep,
                registry_text=json.dumps({"schema_version": 1, "projects": "none"})),
    ]
    at = lambda sub="widgets": f"{ROOT}/checkouts/{sub}"  # noqa: E731
    line = lambda cwd: json.dumps({"cwd": cwd})  # noqa: E731
    mine = {"checkouts": {"widgets": f"git@github.com:{SLUG}.git", "gadgets": f"https://github.com/{other}"},
            "fleet": ["widgets"], "subdirectories": ["widgets/src/deep"]}
    shown = lambda *entries: {**mine, "cache": list(entries)}  # noqa: E731
    cases += [
        oa_case("statusline/count-with-age", ["statusline"], line(at()), **shown(entry(SLUG, 3, 0, 3))),
        oa_case("statusline/count-with-age-under-a-day", ["statusline"], line(at()), **shown(entry(SLUG, 1, 0, 0))),
        oa_case("statusline/count-alone", ["statusline"], line(at()), **shown(entry(SLUG, 3, 0, None))),
        oa_case("statusline/count-age-and-answered", ["statusline"], line(at()), **shown(entry(SLUG, 2, 1, 1))),
        oa_case("statusline/count-and-answered-without-an-age", ["statusline"], line(at()),
                **shown(entry(SLUG, 2, 4, None))),
        oa_case("statusline/answered", ["statusline"], line(at()), **shown(entry(SLUG, 0, 2, None))),
        oa_case("statusline/answered-ignores-the-age", ["statusline"], line(at()), **shown(entry(SLUG, 0, 2, 5))),
        oa_case("statusline/nothing", ["statusline"], line(at()), **shown(entry(SLUG, 0, 0, None))),
        oa_case("statusline/an-age-in-the-future-is-zero-days", ["statusline"], line(at()),
                **shown({**entry(SLUG, 1, 0, 0), "oldest_ago": -3 * HOUR})),
        oa_case("statusline/a-subdirectory-of-the-checkout", ["statusline"], line(at("widgets/src/deep")),
                **shown(entry(SLUG, 3, 0, 3))),
        oa_case("statusline/the-workspace-directory", ["statusline"],
                json.dumps({"workspace": {"current_dir": at()}}), **shown(entry(SLUG, 3, 0, 3))),
        oa_case("statusline/cwd-wins-over-the-workspace-directory", ["statusline"],
                json.dumps({"cwd": at(), "workspace": {"current_dir": at("gadgets")}}),
                **shown(entry(SLUG, 3, 0, 3), entry(other, 8, 0, 8))),
        oa_case("statusline/a-repository-outside-the-fleet", ["statusline"], line(at("gadgets")),
                **shown(entry(SLUG, 3, 0, 3), entry(other, 8, 0, 8))),
        oa_case("statusline/an-empty-fleet", ["statusline"], line(at()),
                checkouts=mine["checkouts"], cache=[entry(SLUG, 3, 0, 3)]),
        oa_case("statusline/a-checkout-without-a-github-origin", ["statusline"], line(at("plain")),
                checkouts={"plain": None}, fleet=["plain"]),
        oa_case("statusline/a-directory-outside-any-checkout", ["statusline"], line(f"{ROOT}/files"), **mine),
        oa_case("statusline/input-that-is-not-json", ["statusline"], "not json", **mine),
        oa_case("statusline/empty-input", ["statusline"], None, **mine),
        oa_case("statusline/input-that-is-not-an-object", ["statusline"], json.dumps([at()]), **mine),
        oa_case("statusline/no-directory", ["statusline"], json.dumps({"model": "x"}), **mine),
        oa_case("statusline/a-directory-that-is-not-a-string", ["statusline"], json.dumps({"cwd": 7}), **mine),
        oa_case("statusline/a-corrupt-registry-prints-nothing-and-fails", ["statusline"], line(at()),
                checkouts=mine["checkouts"], registry_text="{not json"),
    ]
    usage = [("no-command", []), ("unknown-command", ["sync"]), ("refresh-repo-outside-the-slug-grammar",
             ["refresh", "--repo", "no-slash"]), ("refresh-repo-dot-dot", ["refresh", "--repo", "octo/.."]),
             ("refresh-repo-without-a-value", ["refresh", "--repo"]), ("refresh-unknown-flag", ["refresh", "--bogus"]),
             ("statusline-takes-no-flag", ["statusline", "--repo", SLUG])]
    cases += [oa_case(f"usage/{name}", argv) for name, argv in usage]
    helps = [("top-level", ["-h"]), ("top-level-long", ["--help"]), ("refresh", ["refresh", "-h"]),
             ("statusline", ["statusline", "-h"])]
    cases += [oa_case(f"help/{name}", argv) for name, argv in helps]
    # The rollback: the executable under test refreshes, then the previous generation reads what it wrote. The
    # label is dated far ahead so the statusline's age is a stable zero days, whenever the corpus replays.
    later = node(["owner-action"], [("owner-action", "2999-01-01T00:00:00Z")])
    cases.append(oa_case("rollback/net-refresh-then-previous-statusline", refresh(), **keep, **mine,
                         gh=[reply(SLUG, answer([later, node(["owner-action"]), waiting]))]))
    cases[-1][1]["then"] = {"argv": ["statusline"], "stdin": line(at()), "cwd": at()}
    return cases


BRANCH, DEFAULT = "main", "stable"  # the locked integration branch and the repository's default branch
A, B, C = "a" * 40, "b" * 40, "c" * 40
LOCK, LEASES, RETURNS = (f"refs/agent-locks/{kind}/{BRANCH}" for kind in ("land", "land-lease", "land-return"))
FORGE_NOW = int(parsedate_to_datetime(SERVER_DATE).timestamp())  # SERVER_DATE in seconds: the forge's clock, which a lease and a registration are named by
# The closing-issues query forge-claim asks, byte for byte: a changed query is a changed call.
CLOSING = ("query($owner: String!, $name: String!, $number: Int!) { "
           "repository(owner: $owner, name: $name) { pullRequest(number: $number) { "
           "closingIssuesReferences(first: 5) { nodes { number } } } } }")


def pull(number: int, sha: str, state: str = "open", merged: bool = False, release: bool = False) -> dict:
    """A pull request as the forge lists it: a release pull request is headed by the locked branch itself."""
    repo = {"full_name": SLUG}
    return {"number": number, "state": state, "merged_at": RECENT if merged else None,
            "base": {"ref": DEFAULT if release else BRANCH, "repo": repo},
            "head": {"ref": BRANCH if release else f"issue-{number}-x", "sha": sha, "repo": repo}}


def listed(argv: list[str], payload) -> dict:
    return {"argv": argv, "stdout": json.dumps(payload)}


def commit_lookup(sha: str, *pulls: dict) -> dict:
    return listed(["api", f"repos/{SLUG}/commits/{sha}/pulls?per_page=100"], list(pulls))


def listings(open_based=(), closed_based=(), from_branch=()) -> list[dict]:
    """The three listings `forge-claim land` reads behind the commit lookup, each in its own call."""
    base = f"repos/{SLUG}/pulls?state=%s&base={BRANCH}&sort=updated&direction=desc&per_page=100&page=1"
    return [listed(["api", base % "open"], list(open_based)), listed(["api", base % "closed"], list(closed_based)),
            listed(["api", f"repos/{SLUG}/pulls?state=all&head=octo:{BRANCH}&sort=updated&direction=desc&per_page=100"],
                   list(from_branch))]


def closing(number: int, *issues: int) -> dict:
    return listed(["api", "graphql", "-f", f"query={CLOSING}", "-f", "owner=octo", "-f", "name=widgets",
                   "-F", f"number={number}"],
                  {"data": {"repository": {"pullRequest": {"closingIssuesReferences": {
                      "nodes": [{"number": i} for i in issues]}}}}})


def land_case(name: str, argv: list[str], refs=None, gh=(), comments=(), changes=(), env=None) -> tuple[str, dict]:
    """One land case: the forge's git refs, the registered `gh` replies and, for a holder's `by`, the
    comments of the closing issue; `env` is the case's environment (`CLAIMS_PARITY_OWNER`)."""
    arrange = {"repo": SLUG, "issue": ISSUE, "store": bool(comments), "comments": list(comments), "next_id": 40,
               "clock": CLOCK, "labels": False, "gh": list(gh), "refs": {"refs": refs or {}, "changes": list(changes)}}
    return "forge-claim", {"name": f"land/{name}", "argv": ["land", *argv], "stdin": None, "env": env or {},
                           "arrange": arrange}


def no_refs(case: tuple[str, dict]) -> tuple[str, dict]:
    """`case` with no ref store, so the registered replies alone answer its first calls (the node id read)."""
    del case[1]["arrange"]["refs"]
    return case


def land_cases() -> list[tuple[str, dict]]:
    """The one-shot cases of `forge-claim land`: the verbs of the programs, each verdict, usage and help."""
    def at(action: str, sha: str = A, *flags: str) -> list[str]:
        return [action, "--repo", SLUG, "--branch", BRANCH, "--sha", sha, *flags]

    mine, theirs = pull(11, A), pull(9, B)
    ahead = [commit_lookup(A, mine)]
    holding = [commit_lookup(B, theirs), closing(9, ISSUE)]  # B is held by pull request 9, whose issue 7 is claimed
    gone = lambda *closed: [commit_lookup(B), *listings(closed_based=closed), closing(9, ISSUE)]  # noqa: E731
    noted = [claim(5, OTHER)]
    waiting = [commit_lookup(A, mine), commit_lookup(B, theirs), closing(9, ISSUE)]  # B holds, then the lock is freed
    release = pull(21, A, release=True)
    default = {"argv": ["api", f"repos/{SLUG}", "--jq", ".default_branch"], "stdout": f"{DEFAULT}\n"}
    ago = lambda seconds: FORGE_NOW - seconds  # noqa: E731
    owner = {"CLAIMS_PARITY_OWNER": "4321 Mon Nov  2 10:00:00 2026"}  # the process a started beater or keeper follows
    leased = {LOCK: A, f"{LEASES}/{ago(500)}-11-{ago(100)}": A}
    cases = [
        land_case("acquire/free-lock", at("acquire"), gh=ahead),
        land_case("acquire/at-its-own-sha", at("acquire"), {LOCK: A}, ahead),
        land_case("acquire/moved-to-a-later-head", at("acquire"), {LOCK: B},
                  [commit_lookup(A, mine), commit_lookup(B, pull(11, A)), *listings()]),
        land_case("acquire/takes-over-a-merged-holder", at("acquire"), {LOCK: B},
                  [*ahead, *gone(pull(9, B, "closed", merged=True))]),
        land_case("acquire/takes-over-a-closed-holder", at("acquire"), {LOCK: B},
                  [*ahead, *gone(pull(9, B, "closed"))]),
        land_case("acquire/held-by-another", at("acquire"), {LOCK: B}, [*ahead, *holding], noted),
        land_case("acquire/no-open-pull-request", at("acquire"), gh=[commit_lookup(A), *listings()]),
        land_case("acquire/forge-error", at("acquire"), gh=[{"argv": ahead[0]["argv"], **FORBIDDEN}]),
        land_case("acquire/lease-on-a-free-lock", at("acquire", A, "--lease"), gh=[*ahead, now_reply()]),
        land_case("acquire/lease-over-an-existing-lease", at("acquire", A, "--lease"),
                  {LOCK: A, f"{LEASES}/{ago(500)}-11-{ago(100)}": A}, [*ahead, now_reply()]),
        land_case("acquire/release-takes-the-lock", at("acquire", A, "--release"), gh=[commit_lookup(A, release), default]),
        land_case("release/released", at("release"), {LOCK: A}),
        land_case("release/not-held", at("release"), {LOCK: B}, holding, noted),
        land_case("release/keep-place-repeated-over-a-return-registration", at("release", A, "--keep-place", "--since", str(ago(300))),
                  {f"{RETURNS}/{ago(300)}-11-{ago(60)}": A, f"{RETURNS}/freed-11-{ago(200)}": A}, [*ahead, now_reply()]),
        land_case("release/keep-place-starts-a-keeper-owned-by-its-session",
                  at("release", A, "--keep-place", "--since", str(ago(300))), {LOCK: A}, [*ahead, now_reply()], env=owner),
        land_case("release/keep-place-from-a-step-starts-a-keeper-owned-by-its-session",
                  at("release", A, "--keep-place", "--since", str(ago(300)), "--from-step"), {LOCK: A},
                  [*ahead, now_reply()], env={**owner, "CLAIMS_PARITY_OWNER_ABOVE": "4000 Mon Nov  2 09:00:00 2026"}),
        land_case("release/keep-place-starts-a-keeper-without-an-owner",
                  at("release", A, "--keep-place", "--since", str(ago(300))), {LOCK: A}, [*ahead, now_reply()]),
        land_case("forget/drops-only-its-registrations", ["forget", "--repo", SLUG, "--branch", BRANCH, "--pr", "7"],
                  {LOCK: A, f"{LEASES}/{ago(500)}-7-{ago(100)}": A,
                   f"{RETURNS}/{ago(300)}-7-{ago(60)}": A, f"{RETURNS}/freed-7-{ago(200)}": A,
                   f"{RETURNS}/{ago(250)}-8-{ago(50)}": B, f"{RETURNS}/freed-8-{ago(150)}": B}),
        land_case("status/free", at("status")),
        land_case("status/held-by", at("status"), {LOCK: B, f"{LEASES}/{ago(500)}-9-{ago(100)}": B}, holding, noted),
        land_case("status/stale", at("status"), {LOCK: B}, gone(pull(9, B, "closed", merged=True)), noted),
        land_case("refresh/refreshed", at("refresh"), {LOCK: A}),
        land_case("refresh/not-held", at("refresh"), {LOCK: B}, holding, noted),
        land_case("hold/unleased", at("hold"), {LOCK: A}, [now_reply()]),
        land_case("hold/held", at("hold", A, "--seconds", "120"), {LOCK: A, f"{LEASES}/{ago(500)}-11-{ago(100)}": A},
                  [now_reply()]),
        land_case("hold/not-held", at("hold"), {LOCK: B}, holding, noted),
        land_case("hold/detach-starts-a-beater-owned-by-its-session", at("hold", A, "--detach"), leased, [now_reply()],
                  env=owner),
        land_case("hold/detach-for-a-bound-without-an-owner", at("hold", A, "--detach", "--seconds", "120"), leased,
                  [now_reply()]),
        land_case("usage/lease-with-release", at("acquire", A, "--lease", "--release")),
        land_case("usage/follow-head-without-wait", at("acquire", A, "--follow-head")),
        land_case("usage/bound-without-wait", at("acquire", A, "--bound", "5")),
        land_case("usage/tries-with-wait", at("acquire", A, "--wait", "--tries", "1")),
        land_case("usage/bound-above-its-range", at("acquire", A, "--wait", "--bound", "3001")),
        land_case("usage/acquire-tries-below-its-range", at("acquire", A, "--tries", "0")),
        land_case("usage/acquire-tries-above-its-range", at("acquire", A, "--tries", "4")),
        land_case("usage/release-tries-above-its-range", at("release", A, "--tries", "4")),
        # The hidden options: a zero bound contends at once (no sleep), and `--tries` caps the whole-verb retry
        # of a transient forge error (D11); the 20 s first backoff stays, so two tries are two gh calls.
        land_case("acquire-wait/zero-bound-contends-without-sleeping", at("acquire", A, "--wait", "--bound", "0"),
                  {LOCK: B}, waiting, noted),
        land_case("acquire/one-try-of-a-transient-error", at("acquire", A, "--tries", "1"),
                  gh=[{"argv": ahead[0]["argv"], **BAD_GATEWAY}]),
        land_case("acquire/release-two-tries-of-a-transient-error", at("acquire", A, "--release", "--tries", "2"),
                  gh=[{"argv": commit_lookup(A, release)["argv"], **BAD_GATEWAY}]),
        no_refs(land_case("release/one-try-of-a-transient-error", at("release", A, "--tries", "1"),
                          gh=[{"argv": ["api", f"repos/{SLUG}", "--jq", ".node_id"], **BAD_GATEWAY}])),
    ]
    release_moved = pull(21, C, release=True)
    cases += [
        land_case("acquire-wait/freed-on-a-later-poll", at("acquire", A, "--wait"), {LOCK: B}, [*waiting, now_reply()], noted,
                  [{"ref": LOCK, "after": 3, "value": None}]),
        # No clock reply: the queue read fails (the fake exits 64), so the poll goes unordered (D12) and the wait
        # records that fall-back to the bound on purpose; with the queue readable the first in line reads the lock
        # every FAST_POLL, which is 150 reads and over 400 fake `gh` calls for a case that adds no behaviour.
        land_case("acquire-wait/contended-until-the-bound-with-the-queue-unreadable", at("acquire", A, "--wait"),
                  {LOCK: B, f"{LEASES}/{ago(500)}-9-{ago(100)}": B}, waiting, noted),
        land_case("acquire-wait/lease-freed-on-a-later-poll", at("acquire", A, "--lease", "--wait"), {LOCK: B},
                  [*waiting, now_reply()], noted, [{"ref": LOCK, "after": 3, "value": None}]),
        land_case("acquire-wait/release-follows-a-moved-head", at("acquire", A, "--release", "--wait", "--follow-head"),
                  {LOCK: B}, [listed(["api", f"repos/{SLUG}/pulls?state=open&head=octo:{BRANCH}&per_page=100"],
                                     [release_moved]), default, commit_lookup(B, theirs), closing(9, ISSUE), now_reply()],
                  noted,
                  [{"ref": LOCK, "after": 3, "value": None}]),
        land_case("acquire-wait/release-resumes-at-its-head", at("acquire", A, "--release", "--wait"), {LOCK: B},
                  [commit_lookup(A, release), default, commit_lookup(B, theirs), closing(9, ISSUE), now_reply()], noted,
                  [{"ref": LOCK, "after": 3, "value": None}]),
    ]
    helps = [("land", ["-h"]), *((action, [action, "-h"]) for action in ("acquire", "release", "status", "refresh", "hold", "forget"))]
    return cases + [land_case(f"help/{name}", argv) for name, argv in helps]


def rollback_cases() -> list[tuple[str, dict]]:
    """What the next generation writes, the previous one reads: each case runs one write verb, then the previous
    generation's read verb (`then`) on the same sandbox and fake clock."""
    def then(made: tuple[str, dict], argv: list[str]) -> tuple[str, dict]:
        made[1]["then"] = {"argv": argv, "stdin": None}
        return made

    items = {"items.json": json.dumps(["Merge conflict in a.txt", "Merge conflict in b.txt"])}
    land = land_case("acquire/free-lock", ["acquire", "--repo", SLUG, "--branch", BRANCH, "--sha", A],
                     gh=[commit_lookup(A, pull(11, A)), closing(11, ISSUE), now_reply()],
                     comments=[claim(5, ME)])
    land[1]["name"] = "rollback/land-acquire-then-land-status"
    return [
        then(case("rollback/acquire-then-status", verb("acquire"), gh=[now_reply()]), verb("status")),
        then(case("rollback/owner-action-post-then-owner-action-status",
                  oa("post", "conflict", "--items-file", at("items.json"), holder=ME), files=items),
             oa("status", "conflict")),
        then(land, ["land", "status", "--repo", SLUG, "--branch", BRANCH, "--sha", A]),
    ]


CASES = forge_cases() + land_cases() + owner_action_cases() + owner_actions_cases() + rollback_cases()


def resolved(prefix: list[str]) -> list[str]:
    """`prefix` as a case's sandbox can run it: a case runs in its own directory with the fake `bin` as its `PATH`, so
    the program is looked up on the harness's own `PATH` and an argument that names an existing file is made absolute."""
    return [shutil.which(prefix[0]) or prefix[0], *(str(Path(word).resolve()) if Path(word).is_file() else word
                                                    for word in prefix[1:])]


def prefix_of(option: str | None) -> list[str] | None:
    """The argv prefix `option` names, split once (none when the option is omitted: no command has a default);
    `ValueError` for malformed quoting or an empty executable."""
    if option is None:
        return None
    words = shlex.split(option)
    if not words or not words[0]:
        raise ValueError("names no command")
    return words


def main() -> int:
    parser = argparse.ArgumentParser(description="Replay (or --record) the claims commands' parity corpus.")
    parser.add_argument("--record", action="store_true", help="record the corpus from the implementation")
    parser.add_argument("--corpus", type=Path, default=CORPUS, help="the corpus directory")
    parser.add_argument("--only", default="", help="replay only the cases whose name starts with one of these comma-separated prefixes")
    parser.add_argument("--forge-claim", required=True, help="the forge-claim implementation's argv prefix, one string")
    parser.add_argument("--owner-actions", help="the owner-actions implementation's argv prefix, one string")
    parser.add_argument("--previous-forge-claim", help="the previous generation of forge-claim, which runs each "
                        "forge-claim case's `then` step; required when the selection holds such a case")
    parser.add_argument("--previous-owner-actions", help="the argv prefix of the owner-actions that runs an "
                        "owner-actions case's `then` step, one string")
    args = parser.parse_args()
    prefixes = {}
    for key, flag, option in (("forge-claim", "--forge-claim", args.forge_claim),
                              ("owner-actions", "--owner-actions", args.owner_actions),
                              ("previous-forge-claim", "--previous-forge-claim", args.previous_forge_claim),
                              ("previous-owner-actions", "--previous-owner-actions", args.previous_owner_actions)):
        try:
            prefixes[key] = prefix_of(option)
        except ValueError as error:
            parser.error(f"{flag} {error}")
    if prefixes["previous-forge-claim"] is not None:
        prefixes["previous-forge-claim"] = resolved(prefixes["previous-forge-claim"])
    if args.record:
        # A forge-claim case's `then` step is recorded from --forge-claim itself, so its previous generation is not needed.
        absent = [option for option in missing_options(CASES, prefixes) if option != OPTIONS["previous-forge-claim"]]
        if absent:
            parser.error(f"--record needs {' and '.join(absent)}: no Python entry runs those cases")
        return record(args.corpus, prefixes)
    if not any(args.corpus.glob("*.json")):
        print(f"no corpus under {args.corpus}", file=sys.stderr)
        return 2
    try:
        selected = select_cases(args.corpus, args.only)
    except ValueError as error:
        parser.error(str(error))
    absent = missing_options(selected, prefixes)
    if absent:
        parser.error(f"the selected cases need {' and '.join(absent)}: no Python entry runs them")
    return replay(selected, prefixes)


if __name__ == "__main__":
    sys.exit(main())
