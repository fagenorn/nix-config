"""`independent-review`: the configured Codex diff review of a delivery range, as a platform command.

`independent-review code --repo-root <root> --issue <n> --worktree-path <wt> --branch <b>
--integration-branch <int> --acceptance <JSON list>` prints one compact JSON line, keys sorted,
`{detail, findings, held, raw_summary, verdict}` (and `calibrated: true`, see below), and exits 0. `verdict` is
`pass`, `findings`, `none` or `unavailable`; `findings` is a list of `{class, failing_input, file, rule, severity, summary}` that every reply
carries. `class` is `fault`, `rule` or `style`, read from the class the reviewer ends the finding with
(`class: fault`, `class: rule <rule id or name>`, `class: style`); `rule` is the cited rule of a `rule` finding,
else empty. A finding with no class, or one that cannot be read (a bare `class: rule`, another word), is a `fault`.
A usage error is exit 2 and a resolver refusal exit 1, each with `verdict` `error` and an
empty `findings`.

`--trials <JSON map>` (optional) is the run's trial switches, a JSON object of switch name to bool; absent, every
switch reads off, and anything that is not such an object is a usage error. With `review-calibration` on, a Codex
reply is split before its verdict is computed: every critical or important finding whose class is not `fault` leaves
`findings` for `held` (`calibrate`), and the verdict (`findings` when a remaining finding is critical or important,
else `pass`; an `unavailable` reply keeps its verdict) and the detail counts the remaining findings and names how many were held. `held` is
a list of findings, in the shape of `findings`, that every reply carries: `[]` unless something was held. `calibrated` is
present, as `true`, only when the review's findings were split by `review-calibration` (the switch was on and at least one
reviewer answered, a clean answer included; a review whose every slice failed and whose fallback failed has none); a reply without it was not split, so a run that recorded the switch but whose review was given none (an
outline-build run) is told apart. The Codex
reply a failed fallback returns is split as Codex's own, and a Claude fallback's reply is split the same way (the
fallback is asked to end each finding with its class). `raw_summary` is not changed by the split.

The contract is `codex-collaboration`'s SKILL.md ("Direct configured review") and DIFF-REVIEW.md; the tail model and effort are the skill's, and a test pins them.

Routing reads `capabilities["review.code"]["state"]` of the resolved project: `unsupported` is
`none` and starts no process; `blocked` is `unavailable`, its detail naming the `reason_code`;
`available` selects `bindings.workflow.review.code` and its entry in `bindings.commands`.

The entry's argv must be the companion shape: the basename of `argv[0]` is `codex-companion`,
`argv[1]` is `task`, and the rest is exactly `--reviewer diff-review` plus an optional `--fresh`,
in either order. Otherwise the review is `unavailable` with no process, the detail `binding shape
error: diff-review review_id <id> argv <argv>: expected codex-companion task [--fresh] --reviewer
diff-review; <first failing cause>` (causes in order: executable, subcommand, reviewer,
unsupported token).

The range is `merge-base refs/remotes/origin/<integration> HEAD` to `HEAD` in the worktree, or with `--base <rev>`
(a stacked run's own base, so its blocker's change is not reviewed as its own) `merge-base <rev> HEAD` to `HEAD`; one that
does not resolve is `unavailable`. `diff-scope` measures it (`product.changed_files` as `M`,
`files[].path`, `files[].changed_lines`). More than `FILE_BUDGET` files (strictly) is cut into
consecutive slices of that many `files[].path` entries in emitted order, each dispatched once, so
every product file is reviewed once; exactly that many, or none, is dispatched whole. No measurement
(a non-zero exit, unparseable output, a selected path holding a newline) dispatches whole with
scope `unmeasured`, never a failure. Slices run at once, one thread each, and a retry runs in its
thread; the reply lists them in slice order.

The packet goes on stdin, with no positional argument and no diff: the operation name, invocation
directory, worktree, branch and shas; the scope; the criteria and issue number (routing context);
the declared verification ids (context only) and the `AGENTS.md`/`CLAUDE.md` that exist at the
worktree root; the standards paths; the read-only rules; and the reviewer output contract as a
requirement. A slice's packet is DIFF-REVIEW.md's over-budget form: a scoped scope paragraph, the
slice's paths with their `changed_lines` and the per-path `git diff` protocol, and the requirement
that the review start with `scoped to <N> of <M> product files`.

The invocation is `entry["argv"] + ["--model", MODEL, "--effort", EFFORT, "--cwd", <worktree>,
"--json"]` in `entry["cwd"]`, with the entry's declared env names removed, for `ATTEMPT_SECONDS`.
A slice's reply is valid when: exit 0; stdout is one JSON object; `status` is `0`; `touchedFiles`
is `[]`; `runtime.model` and `runtime.reasoningEffort` are `MODEL` and `EFFORT`; and `rawOutput`
is a non-empty string holding the headings `Critical`, `Important` and `Minor`. A failure is
retried once with the same packet; a second is `unavailable` with the detail `<class>: <message>`,
the class `runtime` (a non-zero exit, `status` other than 0, a timeout), `payload` (not one object,
a mismatched field) or `schema` (a heading missing), the message the payload's `error` when it is
a string, else the last non-blank stderr line (a description of the failure when there is neither).

A finding is a bullet (`- ` or `* `) under a heading, continued by the non-bullet lines after it;
a section whose text is `None.` has none; a section with text before its first bullet, or a top-level numbered line (`2. `) after one, is a `schema` failure; the severity is the heading in lower case; `file` is the
first token shaped `path:line`, else empty.

`findings` is every completed slice's findings in slice order, after the split above. The verdict is
`unavailable` when any slice fails its retry (the first failed slice's detail, followed by `; <n> held as not a fault`
when the split held any, the completed slices' findings kept), else `findings` when a critical or important finding exists, else `pass`.
`raw_summary` is `scope: full`, `scope: unmeasured` or `scope: <K> slices over <M> product files`;
`base <base> head <head>`; for a sliced review one `slice <i>: scoped to <N> of <M> product files;
<assessment>` line per slice; and `failed slices: <i>[, <j>]` when any failed.

The Claude fallback: when a review is `unavailable` and its first failed slice's message names a
usage or quota limit (`usage-limit`), a missing sign-in (`signed-out`) or a missing install
(`not-installed`) of Codex (`fallback_cause`), one session of the `reviewer` role, with no agent
slot (a command step takes none), reviews the whole range from the whole-range packet, never a
slice's, bounded by its role's wall time and by what is left of the command's own wall bound
(`fallback_seconds`; none left is a failed fallback), and its review replaces Codex's: the findings are the session's alone, the verdict is
`findings` when one is critical or important, else `pass`, and the reply carries one more key,
`fallback`: `{reason: <the failure>, reviewer: claude, role: reviewer}`. Its `raw_summary` is
`scope: full`, `base <base> head <head>` and last `fallback: Claude reviewer; Codex unavailable:
<reason>`. A fallback that fails (role unreadable, launcher failed or timed out, no reply, a reply
off its schema, a review missing a heading) returns Codex's `unavailable` reply unchanged, with no
`fallback` key and one line `fallback failed: <why>` inserted as the third line of its
`raw_summary`. Any other failure, and every refusal, stays `unavailable` with no session. A review
that completes on Codex is unchanged.

The session runs in a process group of its own, out of reach of the engine's SIGKILL of the command's
group, so a guardian (`independent-review guard <pgid>`, a process in a session of its own) holds the
read end of a pipe whose write end only the command holds: when the command ends without having
released it, the stream ends and the guardian ends the session's tree (`engine_stop.end_tree`).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path

from agent_tools.delivery import engine_reply, engine_session, engine_stop, stdin_args
from agent_tools.delivery.engine_commands import PLATFORM_WALL_SECONDS
from agent_tools.delivery.codex_review_effort import EFFORT
from agent_tools.delivery.issue_setup import REPOSITORY_ENV
from agent_tools.project_contract import resolve_project
from agent_tools.project_contract.agent_platform import PLATFORM_COMMANDS
from agent_tools.system.siblings import sibling_argv

FALLBACK_ROLE = "reviewer"
FALLBACK_STEP = "independent-fallback"   # the <step> of the session's <step>.1.system.md file
FALLBACK_LINE = "fallback: Claude reviewer; Codex unavailable: "
# The reviewer role has a reply shape of its own; this pass is read by the parser of the three sections.
FALLBACK_FORMAT = (
    "\n\nReply format, which replaces any other reply shape you were given: the `review` string is plain text "
    "with exactly these three lines as section headings, each alone on its line and in this order: `Critical`, "
    "`Important`, `Minor`. Under each, one `- ` bullet per finding, or the single line `None.` when it has none. "
    "End each finding with its class (`class: fault` for a fault in the code, `class: rule <rule id>` with the id or "
    "name as one word for a test or process rule, `class: style` for style or docs).")
FALLBACK_SCHEMA = {"type": "object", "properties": {"review": {"type": "string"}}, "required": ["review"],
                   "additionalProperties": False}
USAGE_LIMIT = re.compile(r"hit your usage limit|exceeded your (?:current )?quota|(?<!disk )quota exceeded|"
                         r"usage limit reached", re.I)
SIGNED_OUT = re.compile(r"not (?:logged|signed) in|(?:log|sign) in to codex|codex login|login required|"
                        r"unauthori[sz]ed", re.I)
NOT_INSTALLED = re.compile(r"codex(?:-companion)?(?: CLI)? is not installed|"
                           r"codex(?:-companion)?: (?:command )?not found|No such file or directory: '[^']*codex",
                           re.I)
COMMAND_SECONDS = PLATFORM_WALL_SECONDS["independent-review"]   # the engine SIGKILLs the command's group past it
FALLBACK_RESERVE = engine_stop.END_SECONDS + engine_session.DRAIN_SECONDS + 30   # a session's end, the reply
GUARD_DONE = b"done"
OPERATION = "diff-review"
MODEL = "gpt-6.3-astra"
FILE_BUDGET = 20
ATTEMPT_SECONDS = 1700
GIT_TIMEOUT = 120
MEASURE_TIMEOUT = 300
COMPANION = "codex-companion"
REVIEWER = PLATFORM_COMMANDS["codex-diff-review"]["argv"][-2]   # the one definition of the flag
EXPECTED_SHAPE = f"expected {COMPANION} task [--fresh] --reviewer {OPERATION}"
HEADINGS = ("Critical", "Important", "Minor")
FILE_TOKEN = re.compile(r"[A-Za-z0-9_./-]+:[0-9]+")
TOKEN_EDGES = "()[]{}<>`'\",.;"
CLASS_TOKEN = re.compile(r"(?:^|[;\s])class:\s*(fault|style|rule(?:\s+[^\s;]+)?)[\s.]*$", re.I)   # ends the finding
RULE_EDGES = " .,`*_'\""
NUMBERED = re.compile(r"[0-9]+[.)]\s")   # a top-level numbered list item, as `2. ` at the start of a line
STANDARDS = ("~/.agents/standards/the-bar.md", "~/.agents/standards/stacks/")

READ_ONLY_RULES = (
    "Remain read-only: do not edit files, mutate Git, create commits, branches or worktrees, "
    "change issues or PRs, install dependencies or ship. Use read-only repository and Git "
    "inspection of live HEAD files, within the assigned scope. A limit of your own sandbox is "
    "never a finding: report what you could not verify as an unreadable artifact or unresolved "
    "unknown. An artifact defect exposed by a failed command is still a finding, anchored in "
    "the artifact with evidence.")
WHOLE_SCOPE = (
    "Review the diff {base}..{head} in the worktree for code correctness (bugs, boundary error "
    "handling, dead branches, assertions that fail to pin the documented contract, DRY against "
    "existing helpers, cross-task integration), and any acceptance criterion below that the diff "
    "leaves unmet.")
SCOPED_SCOPE = (
    "Review the product files listed under `Scoped files` as changed across {base}..{head} in the "
    "worktree for code correctness (bugs, boundary error handling, dead branches, assertions that "
    "fail to pin the documented contract, DRY against existing helpers, cross-task integration), "
    "and any acceptance criterion below that the diff leaves unmet.\n\n"
    "This is a scoped review: {n} of {m} changed product files, one slice of the range. Files "
    "outside the list are not under review in this pass; do not treat their absence from the list "
    "as evidence they are clean. Every finding you report must be anchored in a listed file. An "
    "unlisted file may be consulted and cited as evidence for such a finding; a defect lying "
    "wholly within an unlisted file is outside this pass and is not reported.")
SCOPED_PROTOCOL = (
    "Collect exactly these diffs and treat them as the whole range. Run one invocation per path, "
    "`git diff {base}..{head} -- ':(literal)<path>'`, each path a single literal argument after "
    "`--`, never shell-joined with others; `:(literal)` disables pathspec magic.")
OUTPUT_CONTRACT = (
    "Reply with exactly three sections headed `Critical`, `Important` and `Minor` "
    "(must-fix-before-merge, should-fix, nice-to-have), at most 400 words. Give each finding a "
    "stable ID, live `path:line` evidence, a confidence (`high`, `medium` or `low`) and its "
    "unknowns (`none` when empty), as one `- ` bullet per finding. End each finding with its class: "
    "`class: fault` (a fault in the code), `class: rule <rule id>` (a test or process rule, the id or name as "
    "one word) or `class: style` (style or docs). Write `None.` under an empty section, and report unreadable "
    "artifacts.")


class Failure(Exception):
    """A slice attempt that failed: its class (`runtime`, `payload`, `schema`) and message."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(f"{kind}: {message}")
        self.kind = kind
        self.message = message

    def __str__(self) -> str:
        return f"{self.kind}: {self.message}"


class Refusal(Exception):
    """A review that ends `unavailable` before any process starts."""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        emit(reply("error", message))
        raise SystemExit(2)


def reply(verdict: str, detail: str, findings: Sequence[Mapping] = (), raw_summary: str = "",
          held: Sequence[Mapping] = (), calibrated: bool = False) -> dict:
    body = {"detail": detail, "findings": list(findings), "held": list(held), "raw_summary": raw_summary,
            "verdict": verdict}
    return {**body, "calibrated": True} if calibrated else body


def switched_on(trials: Mapping[str, bool]) -> bool:
    return trials.get("review-calibration") is True


def calibrate(findings: Sequence[Mapping], trials: Mapping[str, bool]) -> tuple[list, list]:
    """`(findings, held)`: with `review-calibration` on, a critical or important finding of a class other than
    `fault` is held; with it off or absent, every finding is kept."""
    if not switched_on(trials):
        return list(findings), []
    holds = [f["severity"] != "minor" and f["class"] != "fault" for f in findings]
    return ([f for f, hold in zip(findings, holds) if not hold], [f for f, hold in zip(findings, holds) if hold])


def counted(findings: Sequence[Mapping], held: Sequence[Mapping]) -> str:
    """The detail of a reply: the findings that block, and how many were held, so a held finding is never unseen."""
    text = f"{len(findings)} findings" if findings else "no findings"
    return f"{text}, {len(held)} held as not a fault" if held else text


def emit(value: Mapping) -> None:
    sys.stdout.write(json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n")


def classify(argv: Sequence[str]) -> str | None:
    """The first way `argv` is not the companion shape, or None when it is."""
    if not argv or os.path.basename(argv[0]) != COMPANION:
        return f"executable {argv[0] if argv else ''!r} is not {COMPANION}"
    if len(argv) < 2 or argv[1] != "task":
        return "subcommand is not task"
    rest = list(argv[2:])
    if rest.count(REVIEWER) != 1 or rest[rest.index(REVIEWER) + 1:][:1] != [OPERATION]:
        return f"missing or mismatched {REVIEWER} {OPERATION}"
    rest.remove(REVIEWER)
    rest.remove(OPERATION)
    extra = [token for token in rest if token != "--fresh"]
    if extra or rest.count("--fresh") > 1:
        return f"unsupported token {(extra or ['--fresh'])[0]}"
    return None


def _git(root: str, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if k not in REPOSITORY_ENV}
    try:
        done = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True,
                              timeout=GIT_TIMEOUT, check=False, env=env, stdin=subprocess.DEVNULL)
    except (subprocess.TimeoutExpired, OSError) as error:
        raise Refusal(f"git {args[0]} failed: {error}") from None
    if done.returncode != 0 or not done.stdout.strip():
        raise Refusal(f"git {' '.join(args)} failed: {done.stderr.strip()}")
    return done.stdout.strip()


def measure(base: str, head: str, worktree: str) -> list[dict] | None:
    """The files to slice when the range is over budget, `[]` when it is not, None unmeasured."""
    try:
        done = subprocess.run([*sibling_argv("delivery.diff_scope"), f"{base}..{head}", "--root", worktree,
                               "--format", "json"], capture_output=True, text=True,
                              timeout=MEASURE_TIMEOUT, check=False, stdin=subprocess.DEVNULL)
        if done.returncode != 0:
            return None
        document = json.loads(done.stdout)
        count = document["product"]["changed_files"]
        files = [{"path": row["path"], "changed_lines": row["changed_lines"]} for row in document["files"]]
    except (subprocess.TimeoutExpired, OSError, ValueError, KeyError, TypeError):
        return None
    if type(count) is not int or not all(
            isinstance(row["path"], str) and type(row["changed_lines"]) is int for row in files):
        return None
    if count <= FILE_BUDGET:
        return []
    if any("\n" in row["path"] for row in files):
        return None
    return files


def plan_slices(files: Sequence[Mapping]) -> list[list[Mapping]]:
    return [list(files[start:start + FILE_BUDGET]) for start in range(0, len(files), FILE_BUDGET)]


def packet(args: argparse.Namespace, snapshot: Mapping, base: str, head: str,
           slice_files: Sequence[Mapping] | None, total: int) -> str:
    root = Path(args.worktree_path)
    context = [str(root / name) for name in ("AGENTS.md", "CLAUDE.md") if (root / name).is_file()]
    standards = [os.path.expanduser(path) for path in STANDARDS] + list(snapshot["bindings"]["paths"]["standards"])
    sections = [
        f"Operation: {OPERATION}\nInvocation directory: {os.getcwd()}\nWorktree root: {args.worktree_path}\n"
        f"Branch: {args.branch}\nBase: {base}\nHead: {head}",
        "Scope:\n" + (WHOLE_SCOPE.format(base=base, head=head) if slice_files is None else
                      SCOPED_SCOPE.format(base=base, head=head, n=len(slice_files), m=total)),
        f"Routing context (not a request to act on it): issue {args.issue}.\n"
        f"Acceptance criteria:\n{json.dumps(args.acceptance, indent=2)}",
        "Context only, not a request to run anything (the runtime is read-only): the project verifies "
        f"with {', '.join(snapshot['bindings']['workflow']['verification'])}.\nApplicable instruction "
        "files:\n" + "\n".join(context),
        "Standards:\n" + "\n".join(standards),
        "Read-only rules:\n" + READ_ONLY_RULES,
    ]
    requirement = OUTPUT_CONTRACT
    if slice_files is not None:
        lines = "\n".join(f"{row['path']}\t{row['changed_lines']} changed lines" for row in slice_files)
        sections.insert(5, f"Scoped files (path, changed lines):\n{lines}\n\n"
                           + SCOPED_PROTOCOL.format(base=base, head=head))
        requirement += f" Start the review with `scoped to {len(slice_files)} of {total} product files`."
    return "\n\n".join([*sections, "Reviewer output contract (a requirement):\n" + requirement]) + "\n"


def _last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else ""


def _object(text: str) -> dict | None:
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


HEADING_TAIL = re.compile(r"(?: (?:findings|issues))?(?: ?\((?:[^()]*)\))?", re.I)


def _is_heading(line: str, name: str) -> bool:
    """Whether `line` is the section heading `name`.

    Codex writes the bare word. A Claude reviewer decorates it (`## Critical`, `**Critical**`, `Critical:`,
    `Critical findings`, `Critical (must-fix-before-merge)`), so the Markdown marks, a trailing colon, the words
    `findings` or `issues` and one parenthesis are not part of the name. A bullet is never a heading."""
    text = line.strip()
    if text.startswith(("- ", "* ")):
        return False
    text = text.lstrip("#> ").strip().strip("*_`").strip().removesuffix(":").strip().strip("*_`").strip()
    if not text.lower().startswith(name.lower()):
        return False
    return HEADING_TAIL.fullmatch(text[len(name):]) is not None


def parse_findings(raw: str) -> list[dict]:
    """The findings of a validated review text, in section order."""
    findings: list[dict] = []
    heading = None
    for line in raw.splitlines():
        named = next((name for name in HEADINGS if _is_heading(line.strip(), name)), None)
        if named:
            heading = named
            continue
        text = line.strip()
        if heading is None or not text:
            continue
        if line.startswith(("- ", "* ")):
            findings.append({"class": "fault", "failing_input": "", "file": "", "rule": "",
                             "severity": heading.lower(), "summary": text[2:].strip()})
        elif findings and findings[-1]["severity"] == heading.lower() and text != "None.":
            findings[-1]["summary"] += " " + text
    for finding in findings:
        for token in finding["summary"].split():
            if FILE_TOKEN.fullmatch(token.strip(TOKEN_EDGES)):
                finding["file"] = token.strip(TOKEN_EDGES)
                break
        ending = CLASS_TOKEN.search(finding["summary"])
        word, _, cited = ending.group(1).partition(" ") if ending else ("fault", "", "")
        word, cited = word.lower(), cited.strip(RULE_EDGES)
        if word == "style" or (word == "rule" and cited):
            finding["class"], finding["rule"] = word, cited if word == "rule" else ""
    return findings


def unread_sections(raw: str) -> list[str]:
    """The headings, in order, of the sections with text other than `None.` before their first `- ` bullet finding.

    `parse_findings` reads only bullets: text before a section's first bullet is a finding it would drop, so a section
    that also has a later bullet is refused too. A top-level numbered line (`2. `) after a bullet is refused as well: it
    is a second finding written in the other list style, and read as a continuation it would take the first finding's
    class (`parse_findings`); an indented one is a continuation."""
    bulleted: set[str] = set()
    texts: set[str] = set()
    heading = None
    for line in raw.splitlines():
        named = next((name for name in HEADINGS if _is_heading(line.strip(), name)), None)
        if named:
            heading = named
        elif heading and line.strip():
            if line.startswith(("- ", "* ")):
                bulleted.add(heading)
            elif heading not in bulleted and line.strip().rstrip(".").lower() != "none":
                texts.add(heading)
            elif NUMBERED.match(line):
                texts.add(heading)
    return [name for name in HEADINGS if name in texts]


def validate(done: subprocess.CompletedProcess) -> str:
    """The `rawOutput` of a valid companion reply, else the `Failure` it earns."""
    document = _object(done.stdout)
    error = document.get("error") if document else None
    message = error if isinstance(error, str) and error else _last_line(done.stderr)
    if done.returncode != 0:
        raise Failure("runtime", message or f"exit {done.returncode}")
    if document is None:
        raise Failure("payload", message or "stdout is not exactly one JSON object")
    if type(document.get("status")) is not int or document["status"] != 0:
        raise Failure("runtime", message or f"status {document.get('status')!r}")
    runtime = document.get("runtime") if isinstance(document.get("runtime"), dict) else {}
    raw = document.get("rawOutput")
    problems = [name for name, ok in (
        ("touchedFiles", document.get("touchedFiles") == []),
        ("runtime.model", runtime.get("model") == MODEL),
        ("runtime.reasoningEffort", runtime.get("reasoningEffort") == EFFORT),
        ("rawOutput", isinstance(raw, str) and bool(raw.strip()))) if not ok]
    if problems:
        raise Failure("payload", message or f"unexpected {', '.join(problems)}")
    missing = [name for name in HEADINGS if not any(_is_heading(line.strip(), name) for line in raw.splitlines())]
    if missing:
        raise Failure("schema", message or f"missing heading {', '.join(missing)}")
    unread = unread_sections(raw)
    if unread:
        raise Failure("schema", message or f"section {', '.join(unread)} has text but no `- ` bullet finding")
    return raw


def attempt(entry: Mapping, text: str, worktree: str) -> str:
    declared = set(entry["env"])
    env = {k: v for k, v in os.environ.items() if k not in declared}
    argv = [*entry["argv"], "--model", MODEL, "--effort", EFFORT, "--cwd", worktree, "--json"]
    try:
        done = subprocess.run(argv, input=text, capture_output=True, text=True, cwd=entry["cwd"], env=env,
                              timeout=ATTEMPT_SECONDS, check=False)
    except subprocess.TimeoutExpired:
        raise Failure("runtime", f"timed out after {ATTEMPT_SECONDS} seconds") from None
    except OSError as error:
        raise Failure("runtime", str(error)) from None
    return validate(done)


def review_slice(entry: Mapping, text: str, worktree: str, out: list, index: int) -> None:
    """One slice, retried once with the same packet; its findings or its `Failure` into `out[index]`."""
    try:
        try:
            raw = attempt(entry, text, worktree)
        except Failure:
            raw = attempt(entry, text, worktree)
        out[index] = parse_findings(raw)
    except Failure as failure:
        out[index] = failure


def run_review(args: argparse.Namespace) -> dict:
    started = time.monotonic()
    snapshot = resolve_project.resolve(args.repo_root)
    state = snapshot["capabilities"]["review.code"]
    if state["state"] == "unsupported":
        return reply("none", "review.code is unsupported; no review was started")
    if state["state"] == "blocked":
        return reply("unavailable", f"review.code is blocked: {state['reason_code']}")
    review_id = snapshot["bindings"]["workflow"]["review"]["code"]
    entry = snapshot["bindings"]["commands"][review_id]
    cause = classify(entry["argv"])
    if cause:
        return reply("unavailable", f"binding shape error: {OPERATION} review_id {review_id} argv "
                                    f"{entry['argv']}: {EXPECTED_SHAPE}; {cause}")
    try:
        base = _git(args.worktree_path, "merge-base", args.base or f"refs/remotes/origin/{args.integration_branch}", "HEAD")
        head = _git(args.worktree_path, "rev-parse", "HEAD")
    except Refusal as refusal:
        return reply("unavailable", str(refusal))
    files = measure(base, head, args.worktree_path)
    slices = plan_slices(files) if files else [None]
    total = len(files) if files else 0
    texts = [packet(args, snapshot, base, head, rows, total) for rows in slices]
    out: list = [None] * len(slices)
    threads = [threading.Thread(target=review_slice, args=(entry, text, args.worktree_path, out, index))
               for index, text in enumerate(texts)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    answer = disposition(base, head, files, slices, out, args.trials)
    failure = next((result for result in out if isinstance(result, Failure)), None)
    if failure is not None and fallback_cause(failure.message) is not None:
        return fall_back(args, snapshot, base, head, answer, str(failure), started)
    return answer


def fallback_cause(message: str) -> str | None:
    """`usage-limit`, `signed-out` or `not-installed` when a Codex failure message names one, else None."""
    for cause, pattern in (("usage-limit", USAGE_LIMIT), ("signed-out", SIGNED_OUT),
                           ("not-installed", NOT_INSTALLED)):
        if pattern.search(message):
            return cause
    return None


def _fallback_failed(codex: dict, why: str) -> dict:
    """Codex's `unavailable` reply with the line `fallback failed: <why>` as the third line of its summary."""
    lines = codex["raw_summary"].splitlines()
    lines.insert(2, "fallback failed: " + " ".join(why.split()))
    return {**codex, "raw_summary": "\n".join(lines)}


def fallback_seconds(elapsed: float) -> float:
    """The wall time the fallback session may take: its role's bound, within what the command's own wall bound
    leaves after `elapsed` seconds and the reserve for ending the session and printing the reply."""
    return min(engine_session.bounds(FALLBACK_ROLE).wall_seconds, COMMAND_SECONDS - elapsed - FALLBACK_RESERVE)


def guard(pgid: int) -> int:
    """The guardian of a session's process group: end its tree when stdin ends without `GUARD_DONE`.

    The session lives in its own process group (`engine_session.launch`), out of the reach of the engine's SIGKILL of
    the command's group. The command holds the write end of this guardian's stdin, so the end of the command by any
    signal ends the stream, and the guardian, itself in a session of its own, ends the session's tree
    (`engine_stop.end_tree`)."""
    seen = b""
    while chunk := os.read(0, 64):
        seen += chunk
    if GUARD_DONE not in seen:
        engine_stop.end_tree(pgid)
    return 0


def _guardian(pgid: int) -> subprocess.Popen:
    return subprocess.Popen([*sibling_argv("delivery.independent_review"), "guard", str(pgid)],
                            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True)


def _release(guardian: subprocess.Popen) -> None:
    """Tell the guardian the session ended by itself, then reap it."""
    try:
        guardian.stdin.write(GUARD_DONE)
        guardian.stdin.close()
    except OSError:
        pass
    try:
        guardian.wait(timeout=engine_session.DRAIN_SECONDS)
    except subprocess.TimeoutExpired:
        guardian.kill()
        guardian.wait()


def _fallback_review(args: argparse.Namespace, text: str, seconds: float) -> str:
    """The review text of one Claude `reviewer` session on `text`, ended after `seconds` at the latest;
    `RoleError` or `OSError` when it gives none."""
    if seconds <= 0:
        raise OSError("no time is left in the command's wall bound")
    role = engine_session.read_role(engine_session.roles_dir(os.environ), FALLBACK_ROLE)
    session = str(uuid.uuid4())
    scratch = tempfile.mkdtemp(prefix="independent-fallback-")
    guardians: list[subprocess.Popen] = []
    try:
        system = Path(scratch) / f"{FALLBACK_STEP}.1.system.md"
        system.write_text(role.body, encoding="utf-8")
        argv = engine_session.launch_argv(role, FALLBACK_SCHEMA, session, system)
        env = {k: v for k, v in os.environ.items() if k not in REPOSITORY_ENV}
        launched = engine_session.launch(
            argv, args.worktree_path, text, on_start=lambda pid: guardians.append(_guardian(pid)),
            timeout=seconds, env=engine_session.session_environment(env))
    finally:
        for guardian in guardians:
            _release(guardian)
        shutil.rmtree(scratch, ignore_errors=True)
    if launched.timed_out:
        raise OSError("the session timed out")
    if launched.exit_code != 0:
        tail = _last_line(launched.stderr.decode("utf-8", "replace"))
        raise OSError(f"the launcher exited {launched.exit_code}" + (f": {tail}" if tail else ""))
    reading = engine_session.read_result(launched.stdout)
    if reading.reply is None:
        raise OSError("the session gave no structured reply")
    problem = engine_reply.reply_problem(FALLBACK_SCHEMA, reading.reply)
    if problem is not None:
        raise OSError(f"the reply does not fit the schema: {problem}")
    review = reading.reply["review"]
    missing = [name for name in HEADINGS if not any(_is_heading(line.strip(), name) for line in review.splitlines())]
    if missing:
        start = " ".join(review.split())[:160]
        raise OSError(f"the review misses the heading {', '.join(missing)}; it begins: {start}")
    unread = unread_sections(review)
    if unread:
        raise OSError(f"the review's section {', '.join(unread)} has text but no `- ` bullet finding")
    return review


def fall_back(args: argparse.Namespace, snapshot: Mapping, base: str, head: str, codex: dict,
              reason: str, started: float) -> dict:
    """The review of one Claude `reviewer` session on the whole-range packet, or `codex` with its failure.

    `started` is the `time.monotonic()` of the command's start: the session is bounded by what is left of the
    command's wall bound."""
    try:
        review = _fallback_review(args, packet(args, snapshot, base, head, None, 0) + FALLBACK_FORMAT,
                                  fallback_seconds(time.monotonic() - started))
    except (engine_session.RoleError, OSError) as error:
        return _fallback_failed(codex, str(error))
    findings, held = calibrate(parse_findings(review), args.trials)
    blocking = any(finding["severity"] != "minor" for finding in findings)
    lines = ["scope: full", f"base {base} head {head}", FALLBACK_LINE + reason]
    return {**reply("findings" if blocking else "pass", counted(findings, held), findings, "\n".join(lines), held,
                    switched_on(args.trials)),
            "fallback": {"reason": reason, "reviewer": "claude", "role": FALLBACK_ROLE}}


def disposition(base: str, head: str, files: list[dict] | None, slices: list, out: list,
                trials: Mapping[str, bool]) -> dict:
    findings = [finding for result in out if not isinstance(result, Failure) for finding in result]
    failed = [(index, result) for index, result in enumerate(out, 1) if isinstance(result, Failure)]
    if files is None:
        scope = "scope: unmeasured"
    elif not files:
        scope = "scope: full"
    else:
        scope = f"scope: {len(slices)} slices over {len(files)} product files"
    lines = [scope, f"base {base} head {head}"]
    if files:
        for index, (rows, result) in enumerate(zip(slices, out), 1):
            assessment = str(result) if isinstance(result, Failure) else (
                "findings" if any(f["severity"] != "minor" for f in result) else "pass")
            lines.append(f"slice {index}: scoped to {len(rows)} of {len(files)} product files; {assessment}")
    if failed:
        lines.append("failed slices: " + ", ".join(str(index) for index, _ in failed))
    summary = "\n".join(lines)
    findings, held = calibrate(findings, trials)
    reached = switched_on(trials) and len(failed) < len(out)   # a reviewer answered, so the split had findings to read
    if failed:
        return reply("unavailable", str(failed[0][1]) + (f"; {len(held)} held as not a fault" if held else ""),
                     findings, summary, held, reached)
    blocking = any(finding["severity"] != "minor" for finding in findings)
    return reply("findings" if blocking else "pass", counted(findings, held), findings, summary, held,
                 switched_on(trials))


def _trials(text: str) -> dict:
    value = json.loads(text)
    if not isinstance(value, dict) or not all(isinstance(on, bool) for on in value.values()):
        raise ValueError("not a JSON object of switch name to bool")
    return value


def _acceptance(text: str) -> list:
    value = json.loads(text)
    if not isinstance(value, list):
        raise ValueError("not a JSON list")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="independent-review", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
    code = commands.add_parser("code", help="the configured Codex review of the delivery range")
    for flag in ("--repo-root", "--worktree-path", "--branch", "--integration-branch"):
        code.add_argument(flag, required=True)
    code.add_argument("--issue", type=int, required=True)
    code.add_argument("--base", help="the revision the range starts from, in place of origin/<integration>")
    code.add_argument("--acceptance", type=_acceptance, required=True, help="the criteria, a JSON list")
    code.add_argument("--trials", type=_trials, default={},
                      help="the run's trial switches, a JSON object of switch name to bool")
    watch = commands.add_parser("guard", help=argparse.SUPPRESS)   # the fallback session's guardian
    watch.add_argument("pgid", type=int)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(stdin_args.expand(argv, parser))
    if args.command == "guard":
        return guard(args.pgid)
    try:
        document = run_review(args)
    except resolve_project.ContractError as error:
        emit(reply("error", json.dumps({"code": error.code, "repair_id": error.repair_id,
                                        "violations": error.violations}, sort_keys=True)))
        return 1
    emit(document)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
