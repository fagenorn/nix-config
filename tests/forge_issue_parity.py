"""Parity of forge-issue's two implementations (Python and .NET) over one stateful fake forge.

A script, not a suite member (it is deleted with the Python module). Run from the repository root:

    PYTHONPATH=python python3 -m tests.forge_issue_parity --dotnet <path to agent-tools>

Each case runs once per implementation, each against a fresh state directory arranged identically and
a fake `gh` (written per run into a temporary `bin/`) that serves `state.json`, logs every call and
exits 65 when a token variable reaches it. A case is `same` when exit, stdout bytes and the gh argv
log all agree; each outcome is also checked against the case's own expected (exit, verdict, error), so
an outcome wrong in both implementations alike still fails.

Stdout: one line per case (`same`, `differs`, `unexpected`), then `parity: <n> cases, <d> differ,
<u> unexpected`. Exit 0 when d and u are 0, 1 otherwise, 2 on a usage error.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = json.loads((ROOT / "tests/fixtures/forge-issue-dependencies.json").read_text("utf-8"))
SLUG = FIXTURE["repo"]
B1, B2, DOWN = (FIXTURE["issues"][n] for n in ("555", "688", "689"))
PR, CHILD, FOREIGN = FIXTURE["pull_request"], FIXTURE["created"], FIXTURE["foreign"]
NEW = CHILD["number"]
TITLE, BODY = "Wire the widget", "## Blocked by\n\n- #555\n- #688\n"
HELP_TEXT = b"usage: forge-issue"
GH_TIMEOUT_SLEEP = 35  # past the 30 s gh timeout of both implementations

FAKE_GH = """#!@PYTHON@ -I
import json, os, re, sys, time
from pathlib import Path

home = Path(os.environ["PARITY_GH_STATE"])
argv = sys.argv[1:]
token = bool(os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN"))
with open(home / "calls.jsonl", "a", encoding="utf-8") as log:
    log.write(json.dumps({"argv": argv, "token_visible": token}) + "\\n")
if token:
    sys.stderr.write("gh: a token variable reached the child\\n")
    sys.exit(65)
state = json.loads((home / "state.json").read_text("utf-8"))
answer = state["answers"].get(json.dumps(argv))
if answer is None and len(argv) == 4 and argv[:3] == ["api", "--paginate", "--slurp"]:
    hit = re.fullmatch(r"repos/[^/]+/[^/]+/issues/([0-9]+)/dependencies/(blocked_by|blocking)[?]per_page=100", argv[3])
    if hit and f"{hit[1]}/{hit[2]}" in state["listings"]:
        answer = {"exit": 0, "stdout": json.dumps([state["listings"][f"{hit[1]}/{hit[2]}"]]), "stderr": "", "sleep": 0}
if answer is None:
    sys.stderr.write("unregistered gh call: " + json.dumps(argv) + "\\n")
    sys.exit(64)
time.sleep(answer["sleep"])
if answer["exit"] == 0 and state["apply_posts"] and len(argv) == 6 and argv[:3] == ["api", "--method", "POST"]:
    hit = re.fullmatch(r"repos/[^/]+/[^/]+/issues/([0-9]+)/dependencies/blocked_by", argv[3])
    blocker = state["records"].get(argv[5].partition("=")[2])
    if hit and argv[4] == "-F" and blocker is not None:
        blocked = state["records"][hit[1]]
        state["listings"].setdefault(f"{hit[1]}/blocked_by", []).append(blocker)
        state["listings"].setdefault(f"{blocker['number']}/blocking", []).append(blocked)
        (home / "state.json").write_text(json.dumps(state), encoding="utf-8")
sys.stdout.write(answer["stdout"])
sys.stderr.write(answer["stderr"])
sys.exit(answer["exit"])
"""


def get(n):
    return ["api", f"repos/{SLUG}/issues/{n}"]


def create_argv(labels=()):
    return ["api", "-X", "POST", f"repos/{SLUG}/issues", "-f", f"title={TITLE}", "-f", f"body={BODY}",
            *(a for name in labels for a in ("-f", f"labels[]={name}"))]


def link_argv(issue, blocker_id):
    return ["api", "--method", "POST", f"repos/{SLUG}/issues/{issue}/dependencies/blocked_by",
            "-F", f"issue_id={blocker_id}"]


def listing_argv(issue, side):
    return ["api", "--paginate", "--slurp", f"repos/{SLUG}/issues/{issue}/dependencies/{side}?per_page=100"]


def ref(record):
    return f"{record['repository_url'].split('/repos/', 1)[1]}#{record['number']}"


def new_state():
    records = {str(r["id"]): r for r in (B1, B2, DOWN, PR, CHILD)}
    records.update({str(r["number"]): r for r in (B1, B2, DOWN, PR, CHILD)})
    state = {"answers": {}, "listings": {}, "records": records, "apply_posts": False}
    for record in (B1, B2, DOWN, PR):
        respond_json(state, get(record["number"]), record)
    return state


def respond(state, argv, *, exit=0, stdout="", stderr="", sleep=0):
    state["answers"][json.dumps(argv)] = {"exit": exit, "stdout": stdout, "stderr": stderr, "sleep": sleep}


def respond_json(state, argv, value, **kwargs):
    respond(state, argv, stdout=json.dumps(value), **kwargs)


def not_found(state, argv):
    respond(state, argv, exit=1, stderr="gh: Not Found (HTTP 404)")


def lists(state, issue, blocked_by, blocking):
    for side, records in (("blocked_by", blocked_by), ("blocking", blocking)):
        state["listings"][f"{issue}/{side}"] = list(records)
        state["answers"].pop(json.dumps(listing_argv(issue, side)), None)


def created_world(state, blocked_by, blocking, labels=()):
    respond_json(state, create_argv(labels), CHILD)
    respond_json(state, get(NEW), CHILD)
    for argv in (link_argv(NEW, B1["id"]), link_argv(NEW, B2["id"]), link_argv(DOWN["number"], CHILD["id"])):
        respond_json(state, argv, CHILD)
    lists(state, NEW, blocked_by, blocking)


def read_world(state, blocked_by=(), blocking=()):
    respond_json(state, get(NEW), CHILD)
    lists(state, NEW, blocked_by, blocking)


@dataclass
class Case:
    name: str
    argv: list
    arrange: Callable = lambda state: None
    expect: tuple = (2, "error", "usage")
    apply_posts: bool = False


@dataclass
class Paths:
    body: str
    missing: str
    directory: str
    invalid: str
    spaced: str


CREATED, LINKED, READ, DIFFER = (0, "created", None), (0, "linked", None), (0, "read", None), (1, "links_differ", None)


def failure(code):
    return (1, "error", code)


def create_cases(p):
    def file(*extra, repo=SLUG):
        return ["create", "--repo", repo, "--title", TITLE, "--body-file", p.body, *extra]

    both = ("--blocked-by", "555", "--blocked-by", "688", "--blocks", "689")

    def with_world(blocked_by, blocking, labels=()):
        return lambda state: created_world(state, blocked_by, blocking, labels)

    def transferred(n):
        return lambda state: respond_json(state, get(n), dict(FOREIGN, number=n))

    def no_url(state):
        respond_json(state, get(555), {k: v for k, v in B1.items() if k != "repository_url"})

    def upper(state):
        created_world(state, [B1], [])
        shout = B1["repository_url"].upper().replace("HTTPS://API.GITHUB.COM/REPOS", "https://api.github.com/repos")
        respond_json(state, get(555), dict(B1, repository_url=shout))

    def failed_filing(state):
        respond(state, create_argv(), exit=1, stderr="gh: Bad Gateway (HTTP 502)")

    def lost_filing(state):
        respond_json(state, create_argv(), CHILD, sleep=GH_TIMEOUT_SLEEP)

    def failed_link(state):
        respond_json(state, create_argv(), CHILD)
        respond(state, link_argv(NEW, B1["id"]), exit=1, stderr="gh: Validation Failed (HTTP 422)")

    label = "-".join(("instruction", "budget", "raise"))
    return [
        Case("create[one link per edge by database id]", file(*both), with_world([B1, B2], [DOWN]), CREATED),
        Case("create[no edges posts no link]", file(), with_world([], []), CREATED),
        Case("create[labels are passed]", file("--label", "agent:ready", "--label", "bug"),
             with_world([], [], ["agent:ready", "bug"]), CREATED),
        Case("create[any label name is passed through]", file("--label", label), with_world([], [], [label]), CREATED),
        Case("create[a missing link on read back]", file(*both), with_world([B1], [DOWN]), DIFFER),
        Case("create[a missing blocks link]", file(*both), with_world([B1, B2], []), DIFFER),
        Case("create[an unexpected link on read back]", file("--blocked-by", "555"), with_world([B1, DOWN], []), DIFFER),
        Case("create[a foreign issue sharing the number]", file("--blocked-by", "555"), with_world([FOREIGN], []), DIFFER),
        Case("create[a listing entry without an id]", file("--blocked-by", "555"),
             with_world([{"number": 555, "repository_url": B1["repository_url"]}], []), failure("payload_invalid")),
        Case("create[a pull request number]", file("--blocked-by", "709"), expect=failure("not_an_issue")),
        Case("create[an unknown number]", file("--blocks", "999"), lambda state: not_found(state, get(999)),
             failure("gh_failed")),
        Case("create[a transferred issue, --blocked-by]", file("--blocked-by", "555"), transferred(555),
             failure("payload_invalid")),
        Case("create[a transferred issue, --blocks]", file("--blocks", "689"), transferred(689),
             failure("payload_invalid")),
        Case("create[a lookup without a repository url]", file("--blocked-by", "555"), no_url, failure("payload_invalid")),
        Case("create[the repository is matched case insensitively]", file("--blocked-by", "555"), upper, CREATED),
        Case("create[a payload answering another number]", file("--blocked-by", "555"),
             lambda state: respond_json(state, get(555), B2), failure("payload_invalid")),
        Case("create[a failed filing call]", file("--blocked-by", "555"), failed_filing, failure("create_unconfirmed")),
        Case("create[a lost filing response]", file("--blocked-by", "555"), lost_filing, failure("create_unconfirmed")),
        Case("create[a failed link names the filed issue]", file("--blocked-by", "555"), failed_link, failure("gh_failed")),
    ]


def link_cases():
    def link(*extra):
        return ["link", "--repo", SLUG, "--issue", str(NEW), *extra]

    def posting_world(blocked_by, blocking, posts):
        def arrange(state):
            read_world(state, blocked_by, blocking)
            for argv in posts:
                respond_json(state, argv, CHILD)
        return arrange

    def transferred(state):
        respond_json(state, get(NEW), dict(CHILD, repository_url=FOREIGN["repository_url"]))
        lists(state, NEW, [B1], [])
        respond_json(state, link_argv(NEW, B2["id"]), CHILD)

    return [
        Case("link[posts only the missing edges then reads back]",
             link("--blocked-by", "555", "--blocked-by", "688", "--blocks", "689"),
             posting_world([B1], [], [link_argv(NEW, B2["id"]), link_argv(DOWN["number"], CHILD["id"])]),
             LINKED, apply_posts=True),
        Case("link[every edge present posts nothing]", link("--blocked-by", "555"),
             posting_world([B1, DOWN], [], []), LINKED),
        Case("link[a foreign issue sharing the number is missing]", link("--blocked-by", "555"),
             posting_world([FOREIGN], [], [link_argv(NEW, B1["id"])]), LINKED, apply_posts=True),
        Case("link[a transferred issue answering from a foreign repository]", link("--blocked-by", "688"),
             transferred, failure("payload_invalid")),
        Case("link[read back holds only the foreign issue]", link("--blocked-by", "555"),
             posting_world([FOREIGN], [], [link_argv(NEW, B1["id"])]), DIFFER),
        Case("link[read back lacks an edge]", link("--blocked-by", "688"),
             posting_world([B1], [], [link_argv(NEW, B2["id"])]), DIFFER),
    ]


def read_cases():
    def read(issue=NEW):
        return ["read", "--repo", SLUG, "--issue", str(issue)]

    def states(state_value):
        def arrange(state):
            entry = dict(B1, state=state_value)
            if state_value is None:
                del entry["state"]
            read_world(state, [B2, entry])
        return arrange

    def blocked_side(state):
        read_world(state)
        respond_json(state, listing_argv(NEW, "blocked_by"), [[B1]])
        respond_json(state, listing_argv(NEW, "blocking"), [{"not": "a page"}])

    def failed_listing(state):
        read_world(state)
        respond_json(state, listing_argv(NEW, "blocked_by"), [{"not": "a page"}])

    stateless_down = {k: v for k, v in DOWN.items() if k != "state"}
    stateless_b1 = {k: v for k, v in B1.items() if k != "state"}
    bad_states = [Case(f"read[a blocker without a readable state: {value!r}]", read(), states(value),
                       failure("payload_invalid")) for value in (None, "", "CLOSED", "merged", True)]
    return [
        Case("read[prints both lists and posts nothing]", read(), lambda state: read_world(state, [B2, B1], [DOWN]), READ),
        Case("read[an issue without edges]", read(), lambda state: read_world(state), READ),
        Case("read[another repository's blocker]", read(), lambda state: read_world(state, [FOREIGN, B1]), READ),
        *bad_states,
        Case("read[only a blocker needs a state: read]", read(), lambda state: read_world(state, [B1], [stateless_down]), READ),
        Case("read[only a blocker needs a state: link]", ["link", "--repo", SLUG, "--issue", str(NEW), "--blocked-by", "555"],
             lambda state: read_world(state, [stateless_b1]), LINKED),
        Case("read[a failed listing]", read(), failed_listing, failure("payload_invalid")),
        Case("read[a failed listing of the blocked side]", read(), blocked_side, failure("payload_invalid")),
        Case("read[a pull request]", read(PR["number"]), expect=failure("not_an_issue")),
    ]


def usage_cases(p):
    base = ["create", "--repo", SLUG, "--title", TITLE, "--body-file", p.body]
    rows = [
        base + ["--blocked-by", "555", "--blocked-by", "555"],
        base + ["--blocked-by", "555", "--blocks", "555"],
        base + ["--blocked-by", "0"],
        base + ["--blocks", "x"],
        ["create", "--repo", SLUG, "--title", TITLE, "--body-file", p.missing],
        ["create", "--repo", "not a slug", "--title", TITLE, "--body-file", p.body],
        ["create", "--repo", SLUG, "--title", "  ", "--body-file", p.body],
        ["create", "--repo", SLUG, "--body-file", p.body],
        ["link", "--repo", SLUG, "--issue", str(NEW)],
        ["link", "--repo", SLUG, "--issue", str(NEW), "--blocked-by", str(NEW)],
        ["read", "--repo", SLUG],
        ["read", "--repo", SLUG, "--issue", str(NEW), "--blocked-by", "555"],
        ["frobnicate"],
        [],
        ["create"],
        ["cre", "--repo", "a/b"],
        ["--repo", "a/b", "read", "--issue", "1"],
        ["read", "--repo", "a/b", "--issue", "-5"],
        ["create", "--repo", "it's", "--title", TITLE, "--body-file", p.body],
        ["create", "--repo", "a/b", "--title", TITLE, "--body-file", p.body, "--label="],
        ["create", "--repo", "a/b", "--title", "-x", "--body-file", p.body],
        ["read", "--repo=a/b", "--iss", "7", "--repo"],
        ["create", "--repo", "a/b", "--b", "5", "--title", TITLE, "--body-file", p.body],
        ["read", "--repo", "a/b", "--issue", "8", "x", "y"],
        ["read", "--repo", "a/b", "--issue", "8", "extra"],
        ["read", "--repo", "a/b", "--issue", "8", "--"],
        ["link", "--repo", "a/b", "--issue", "701", "--blocked-by", "5", "--blocks", "5"],
        ["create", "--repo", "a/b", "--title", TITLE, "--body-file", p.directory],
        ["create", "--repo", "a/b", "--title", TITLE, "--body-file", p.invalid],
        ["create", "--repo", "a/b", "--title", TITLE, "--body-file=/nonexistent/x y"],
        ["create", "--repo", SLUG, "--title", TITLE, "--body-file", p.spaced + ".missing"],
        ["read", "--repo=a b", "--issue", "7"],
        ["read", "--repo", "a/b", "--issue", "7", "-x y"],
        ["read", "--repo", "a/b", "--issue", "-5 x"],
        ["read", "--repo", "a/b", "--issue=-5"],
        ["read", "--repo", "a\x7f​\xa0é\U0001f600b", "--issue", "7"],
    ]
    return [Case(f"usage[{' '.join(row)}]", row) for row in rows]


def accepted_cases(p):
    def file(*tokens):
        return ["create", "--repo", SLUG, *tokens]

    def world(state):
        created_world(state, [], [])

    return [
        Case("grammar[--title=value with a space]", file("--title=" + TITLE, "--body-file", p.body), world, CREATED),
        Case("grammar[a unique prefix of --title with =]", file("--tit=" + TITLE, "--body-file", p.body), world, CREATED),
        Case("grammar[--body-file=path with a space]", file("--title", TITLE, "--body-file=" + p.spaced), world, CREATED),
        Case("grammar[a unique prefix and an equals value]", ["read", "--re=" + SLUG, "--iss", str(NEW)],
             lambda state: read_world(state), READ),
        Case("grammar[a repeated option keeps the last value]", ["read", "--repo", "a/b", "--repo", SLUG, "--issue", str(NEW)],
             lambda state: read_world(state), READ),
        Case("grammar[a number beyond Int64 reaches the forge]",
             ["read", "--repo", SLUG, "--issue", "9223372036854775808"],
             lambda state: not_found(state, get(9223372036854775808)), failure("gh_failed")),
    ]


def help_cases():
    return [Case(f"help[{' '.join(argv)}]", argv, expect=(0, None, None))
            for argv in (["-h"], ["--he"], ["create", "-h"], ["link", "--help"], ["read", "-h"], ["read", "--repo", "a/b", "-h"])]


@dataclass
class Outcome:
    code: int
    stdout: bytes
    calls: list


def child_env(bin_dir, home, state_dir, extra):
    return {"PATH": str(bin_dir), "HOME": str(home), "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
            "PARITY_GH_STATE": str(state_dir), "GITHUB_TOKEN": "harness-token", "GH_TOKEN": "harness-token", **extra}


class Harness:
    def __init__(self, work, dotnet, body):
        self.work, self.dotnet, self.body = work, dotnet, body
        self.bin = work / "bin"
        self.bin.mkdir()
        gh = self.bin / "gh"
        gh.write_text(FAKE_GH.replace("@PYTHON@", sys.executable), encoding="utf-8")
        gh.chmod(0o755)
        self.runs = 0

    def state_dir(self, state):
        self.runs += 1
        folder = self.work / f"state-{self.runs}"
        folder.mkdir()
        (folder / "state.json").write_text(json.dumps(state), encoding="utf-8")
        return folder

    def run(self, implementation, argv, folder):
        if implementation == "python":
            command = [sys.executable, "-m", "agent_tools.claims.forge_issue", *argv]
            extra = {"PYTHONPATH": str(ROOT / "python")}
        else:
            command = [self.dotnet, "forge-issue", *argv]
            extra = {}
        done = subprocess.run(command, capture_output=True, timeout=120, check=False,
                              env=child_env(self.bin, self.work, folder, extra))
        calls = [json.loads(line)["argv"] for line in (folder / "calls.jsonl").read_text("utf-8").splitlines()] \
            if (folder / "calls.jsonl").exists() else []
        return Outcome(done.returncode, done.stdout, calls)

    def fresh(self, implementation, case):
        state = new_state()
        case.arrange(state)
        state["apply_posts"] = case.apply_posts
        return self.run(implementation, case.argv, self.state_dir(state))


def verdict_of(outcome):
    lines = outcome.stdout.decode("utf-8", "replace").splitlines()
    try:
        line = json.loads(lines[0]) if len(lines) == 1 else {}
    except ValueError:
        line = {}
    return line.get("verdict", "unparsed"), line.get("error")


def unexpected(name, implementation, outcome, expect):
    verdict, error = verdict_of(outcome)
    if expect == (0, None, None):
        good = outcome.code == 0 and outcome.stdout.startswith(HELP_TEXT)
        verdict, error = None, None
    else:
        good = (outcome.code, verdict, error) == expect
    if good:
        return None
    return f"unexpected {name}: {implementation} exit={outcome.code} verdict={verdict} error={error}"


def compare(name, python, dotnet):
    out = []
    for field_name, a, b in (("exit", python.code, dotnet.code), ("stdout", python.stdout, dotnet.stdout),
                             ("gh calls", python.calls, dotnet.calls)):
        if a != b:
            out.append(f"differs {name}: {field_name} python={a!r} dotnet={b!r}")
    return out


def run_case(harness, case):
    python, dotnet = harness.fresh("python", case), harness.fresh("dotnet", case)
    lines = compare(case.name, python, dotnet)
    lines += [line for line in (unexpected(case.name, "python", python, case.expect),
                                unexpected(case.name, "dotnet", dotnet, case.expect)) if line]
    return lines or [f"same {case.name}"]


def run_rollback(harness):
    """The previous generation (Python) reads what the new one (.NET) wrote (ADR-system-007)."""
    name = "rollback[dotnet-create-python-read]"
    state = new_state()
    created_world(state, [], [])
    state["apply_posts"] = True
    folder = harness.state_dir(state)
    created = harness.run("dotnet", ["create", "--repo", SLUG, "--title", TITLE, "--body-file", harness.body,
                                     "--blocked-by", "555", "--blocks", "689"], folder)
    read = harness.run("python", ["read", "--repo", SLUG, "--issue", str(NEW)], folder)
    lines = [line for line in (unexpected(name, "dotnet", created, CREATED), unexpected(name, "python", read, READ)) if line]
    if not lines:
        got = json.loads(read.stdout)
        if (got["blocked_by"], got["blocks"], got["blocked_by_states"]) != (
                [ref(B1)], [ref(DOWN)], {ref(B1): "closed"}):
            lines.append(f"unexpected {name}: python exit={read.code} verdict=read error=None, but it did not read "
                         f"what dotnet wrote: {got['blocked_by']} {got['blocks']} {got['blocked_by_states']}")
    return lines or [f"same {name}"]


def all_cases(p):
    return [*create_cases(p), *link_cases(), *read_cases(), *usage_cases(p), *accepted_cases(p), *help_cases()]


def main(argv=None):
    parser = argparse.ArgumentParser(prog="forge_issue_parity")
    parser.add_argument("--dotnet", required=True)
    args = parser.parse_args(argv)
    dotnet = Path(args.dotnet)
    if not (dotnet.is_file() and os.access(dotnet, os.X_OK)):
        sys.stderr.write(f"--dotnet {args.dotnet} is not an executable file\n")
        return 2
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        files = work / "files"
        files.mkdir()
        paths = Paths(body=str(files / "body.md"), missing=str(files / "body.md.missing"),
                      directory=str(files / "a-directory"), invalid=str(files / "invalid.md"),
                      spaced=str(files / "x y"))
        Path(paths.body).write_text(BODY, encoding="utf-8")
        Path(paths.directory).mkdir()
        Path(paths.invalid).write_bytes(b"ab\xff")
        Path(paths.spaced).write_text(BODY, encoding="utf-8")
        harness = Harness(work, str(dotnet), paths.body)
        lines = [run_case(harness, case) for case in all_cases(paths)]
        lines.append(run_rollback(harness))
    differ = unexpected_count = 0
    for case_lines in lines:
        for line in case_lines:
            print(line)
        differ += any(line.startswith("differs ") for line in case_lines)
        unexpected_count += any(line.startswith("unexpected ") for line in case_lines)
    print(f"parity: {len(lines)} cases, {differ} differ, {unexpected_count} unexpected")
    return 0 if differ == 0 and unexpected_count == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
