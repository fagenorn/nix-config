"""The claims commands' recorded parity corpus: record it from the Python, replay it against any implementation (issue 2071).

`python3 tests/claims_parity.py` replays every case of `tests/fixtures/claims-parity/*.json` against
the implementation named on its command line and prints `<case>: same` or `<case>: differs (<what>)`
per case, with `<what>` the comma-joined parts that differ (`exit`, `stdout`, `gh calls`), then
`parity: <n> cases, <d> differ`. It exits 0 only when `d` is 0 and `n` is above 0.

`--forge-claim "<argv prefix>"` names the implementation of `forge-claim` (the default is the
Python source entry, `python -m agent_tools.claims.forge_claim`). The case's argv is appended to the
prefix. `--record` runs each case of `CASES` against that implementation twice, refuses a case whose
two runs differ, and writes the corpus: it is the one way the corpus changes, and the Python
changing on purpose is its one reason. The module imports nothing of `agent_tools.claims`, so
it keeps replaying once the Python is deleted.

Each case runs in a fresh temporary sandbox, removed after the case: the stateful fake `gh` of
`forge_world.py` serves one issue's comments (an unregistered call exits 64, a visible token exits
65), `HOME` is empty inside it, and the child's environment is fixed: `PATH` is the fake `bin`
alone, `COLUMNS=80`, `LC_ALL=C.UTF-8`, `TZ=UTC`, a harness `GITHUB_TOKEN` that must never reach `gh`,
and `CLAUDE_CODE_SESSION_ID` and `CONSOLE_SPRINT_ID` only as the case sets them. The sandbox root
reads `<ROOT>` in every recorded argv, stdout and `gh` call.

A transient forge error sleeps for forge-claim's backoff (20 s, then 40 s), so the corpus holds
non-transient errors only; the retry path stays with the unit tests.
"""
import argparse
import hashlib
import json
import shlex
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from forge_world import ForgeWorld  # noqa: E402 -- after the path line

CORPUS = HERE / "fixtures" / "claims-parity"
SOURCE_ROOT = HERE.parent / "python"
SOURCE_ENTRY = {"forge-claim": [sys.executable, "-m", "agent_tools.claims.forge_claim"]}
TOKEN = "harness-token"
TIMEOUT = 120
ROOT = "<ROOT>"
SLUG, ISSUE = "octo/widgets", 7
SERVER_DATE = "Fri, 06 Nov 2026 10:00:00 GMT"
CLOCK = "2026-11-06T10:00:00Z"  # the same instant, for a comment the fake forge writes
OLD = "2026-11-01T00:00:00Z"  # five days before the server's now: past the 24 hour staleness
RECENT = "2026-11-06T09:00:00Z"
ME, OTHER, BATCH = "host-a/session-a", "host-b/session-b", "host-a/b-1e2d"
SESSION, SPRINT = "0a1b2c3d-1111-2222-3333-444455556666", "0123456789abcdef"
NOW = ["api", "--include", "rate_limit"]
LIST = ["api", "--paginate", "--slurp", f"repos/{SLUG}/issues/{ISSUE}/comments?per_page=100"]
PUSH = ["api", f"repos/{SLUG}/activity?ref=refs/heads/topic&activity_type=push&per_page=1"]
PRS = ["api", f"repos/{SLUG}/pulls?state=all&head=octo:topic&per_page=100"]
FORBIDDEN = {"exit": 1, "stderr": "gh: Forbidden (HTTP 403)"}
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


class _Sandbox(unittest.TestCase):
    """The owner of one case's cleanups: `ForgeWorld` hangs its temporary directory on a test case."""

    def runTest(self) -> None:  # unittest requires the method; the case is never run as a test
        raise AssertionError("not a test")


def _normalized(value, root: str):
    """`value` with the sandbox root replaced by `<ROOT>`, through lists and dicts."""
    if isinstance(value, str):
        return value.replace(root, ROOT)
    if isinstance(value, list):
        return [_normalized(item, root) for item in value]
    if isinstance(value, dict):
        return {key: _normalized(item, root) for key, item in value.items()}
    return value


def _arrange(world: ForgeWorld, arrange: dict) -> None:
    slug, issue = arrange.get("repo", SLUG), arrange.get("issue", ISSUE)
    if arrange.get("labels", True):
        for argv in LABEL_ROUTES:
            world.respond("gh", argv)
    comments = [{"created_at": c["updated_at"], "author_association": "OWNER", "user": {"login": "octo"}, **c}
                for c in arrange.get("comments", [])]
    if arrange.get("store", True):
        world.comment_store(slug, issue, comments, next_id=arrange.get("next_id", 40),
                            clock=arrange.get("clock", CLOCK))
    for response in arrange.get("gh", []):
        world.respond("gh", response["argv"], exit=response.get("exit", 0),
                      stdout=response.get("stdout", ""), stderr=response.get("stderr", ""))


def run_case(case: dict, prefix: list[str]) -> dict:
    """The result of one case against the implementation `prefix`: exit, stdout and the `gh` calls."""
    sandbox = _Sandbox()
    try:
        world = ForgeWorld(sandbox)
        root = str(world.state.parent)
        (world.state.parent / "home").mkdir()
        _arrange(world, case["arrange"])
        files = case["arrange"].get("files", {})
        (world.state.parent / "files").mkdir()
        for name, text in files.items():
            (world.state.parent / "files" / name).write_text(text, encoding="utf-8")
        env = {"PATH": str(world.bin), "FORGE_WORLD": str(world.state), "HOME": f"{root}/home",
               "COLUMNS": "80", "LC_ALL": "C.UTF-8", "TZ": "UTC", "GITHUB_TOKEN": TOKEN,
               "PYTHONPATH": str(SOURCE_ROOT), "PYTHONDONTWRITEBYTECODE": "1",
               **{key: value.replace(ROOT, root) for key, value in case.get("env", {}).items()}}
        argv = [arg.replace(ROOT, root) for arg in case["argv"]]
        done = subprocess.run([*prefix, *argv], input=case.get("stdin") or "", capture_output=True, text=True,
                              env=env, cwd=world.checkout, timeout=TIMEOUT)
        calls = [{"tool": c["tool"], "argv": c["argv"], "stdin": c["stdin"]} for c in world.calls()]
        return _normalized({"exit": done.returncode, "stdout": done.stdout, "gh": calls}, root)
    finally:
        sandbox.doCleanups()


def differences(recorded: dict, got: dict) -> list[str]:
    parts = (("exit", "exit"), ("stdout", "stdout"), ("gh calls", "gh"))
    return [name for name, key in parts if recorded[key] != got[key]]


def load_corpus(directory: Path) -> list[tuple[str, dict]]:
    """Every case of every corpus file under `directory`, each with its command's name."""
    cases = []
    for path in sorted(directory.glob("*.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        cases += [(document["command"], case) for case in document["cases"]]
    return cases


def replay(directory: Path, prefixes: dict[str, list[str]], only: str = "") -> int:
    cases = [(command, case) for command, case in load_corpus(directory) if case["name"].startswith(only)]
    differing = 0
    for command, case in cases:
        got = run_case(case, prefixes[command])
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
        first = run_case(case, prefixes[command])
        if first != run_case(case, prefixes[command]):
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
        case("acquire/held-by-another", verb("acquire"), [claim(5, OTHER)]),
        case("acquire/stale-claim-is-not-stolen", verb("acquire", ME, "--branch", "issue-7-x"),
             [claim(5, OTHER, OLD)]),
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
        case("status/free", verb("status")),
        case("status/free-after-a-release", verb("status"), [claim(5, ME, released="done"), ended(6, 5)]),
        case("status/held-by-another", verb("status"), [claim(5, OTHER)], gh=clock),
        case("status/held-by-this-holder", verb("status"), [held], gh=clock),
        case("status/stale-posts-the-owner-action-prompt", verb("status"), [claim(5, OTHER, OLD)], gh=clock),
        case("status/stale-prompt-already-posted", verb("status"), [claim(5, OTHER, OLD), prompt(6, 5, OTHER)],
             gh=clock),
        case("status/stale-keeps-a-verify-prompt", verb("status"), [claim(5, OTHER, OLD), verify_prompt(31)],
             gh=clock),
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
    ]
    cases += [case(f"usage/{name}", argv) for name, argv in usage]
    helps = [("top-level", ["-h"]), ("top-level-long", ["--help"]), ("acquire", ["acquire", "-h"]),
             ("renew", ["renew", "-h"]), ("release", ["release", "-h"]), ("status", ["status", "-h"])]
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


CASES = forge_cases() + owner_action_cases()


def prefix_of(option: str | None, command: str) -> list[str]:
    return shlex.split(option) if option else SOURCE_ENTRY[command]


def main() -> int:
    parser = argparse.ArgumentParser(description="Replay (or --record) the claims commands' parity corpus.")
    parser.add_argument("--record", action="store_true", help="record the corpus from the implementation")
    parser.add_argument("--corpus", type=Path, default=CORPUS, help="the corpus directory")
    parser.add_argument("--only", default="", help="replay only the cases whose name starts with this")
    parser.add_argument("--forge-claim", help="the forge-claim implementation's argv prefix, one string")
    args = parser.parse_args()
    prefixes = {"forge-claim": prefix_of(args.forge_claim, "forge-claim")}
    if args.record:
        return record(args.corpus, prefixes)
    if not any(args.corpus.glob("*.json")):
        print(f"no corpus under {args.corpus}", file=sys.stderr)
        return 2
    return replay(args.corpus, prefixes, args.only)


if __name__ == "__main__":
    sys.exit(main())
