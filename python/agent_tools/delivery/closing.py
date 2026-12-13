"""`closing`: the steps an engine closes one merged issue out with, each an act that never forces.

Every call prints exactly one compact JSON object on one stdout line with a `verdict`.
Exit 0 carries any verdict but `error`; exit 1 is `error` (`{verdict, error, transient,
detail}`, `error` the closed code, `transient` true for a failure worth retrying); a usage
error is exit 2 with `error` `usage`. Nothing here forces, resets or stashes, and a branch is deleted only once its tip is an ancestor of the branch that merged it.

`read --repo-root <path> --issue <n> --repo <owner/name> [--head <sha>]` reads `gh pr list --head
<branch> --state merged` and prints `merged` (`branch`, `worktree_path`, `integration_branch`,
`closes` from the issue body as `landing.prepare` reads it, `pr`, `merge_commit`) or `unmerged`.
Given `--head`, only a merged pull request whose head is `<sha>` counts, so an earlier merged pull
request on the same branch at another head is `unmerged`.

`main-run --repo-root <path> --repo <owner/name> --integration-branch <i> --merge-commit <sha>` (issue 1999, ADR-delivery-033)
reads the push run of the merge commit `<sha>` that merged the pull request into `<i>`, with `landing.push_run`, every
`MAIN_RUN_POLL_SECONDS` for at most `MAIN_RUN_BOUND_SECONDS` (under this command's wall bound): `green` when each check the
contract declares as required has a completed passing run on it, `red` (`failing`, the names, `commit`, `branch`, and `named`,
one `{finding: <check>, restates: a red push run on <i> at <sha>}` each, which the stop names in the run table) as soon as one
failed unless `landing main` reads `<i>` green (a later commit's passing run has superseded the red one, so a retry after
the fix gets past it), `pending` when the bound passes with a check still without a completed run. A pending run goes on unreported.

`worktree --repo-root <path> --worktree-path <w>` runs `git worktree remove <w>` with no
`--force`: `removed` (removed now, or `<w>` is no worktree of the repository) or `dirty` (git
refused for changes: the worktree is kept). It first removes, the same way, each registered worktree
whose path starts with `<w>-lane-` (the lanes an outline build leaves behind), so a dirty lane is `dirty`
too and the issue worktree stays. After the issue worktree is removed it deletes each
`<branch>-lane-*` branch whose tip is an ancestor of the issue branch `<branch>` (the branch `<w>` was on),
while that branch exists; any other lane branch is kept and `removed` names them in `kept_lanes`.

`forward --repo-root <path> --integration-branch <i>` fetches origin, then fast-forwards the
checkout to `origin/<i>`: `forwarded` (also when already up to date) or `skipped` (the checkout is
not on `<i>`, or a tracked file has changes; untracked files do not count).

`branch --repo-root <path> --branch <b>` prints `gone` (no `refs/heads/<b>`) or `kept`.

`issue --repo <owner/name> --issue <n> --closes <true|false>` prints `closed` (the issue is
closed, now as `completed` and read back, or already) or `open-criteria` (`--closes false`: the
issue's criteria do not let the pull request close it, and nothing changed).

`measures --repo <owner/name> --issue <n>` reads the issue body and prints `none` or `some` with `asked`, one `{id,
measure, text}` for each criterion whose `measured`/`measure` clause asks to post a result
(`issue_body.posted_measures`; `id` is `AC<i>`, `measure` the clause, `text` the criterion's whole text).
`measured --repo <owner/name> --issue <n> --pr <n> --asked <json> --citations <json>` prints `posted` when each asked
criterion has a citation of its id (any case) whose url is a comment of the issue or the pull request
(`https://github.com/<owner/name>/issues|pull/<n>#issuecomment-<id>` with `<n>` that issue or pull request and the
comment listed there now), else `missing` with `missing` (the ids) and `named`, one `{finding: <id>, restates: no
posted result: <measure>}` each. Nothing is stored: a continue reads the comments again.

The four `hold-*` subcommands read what the close-out hold decides from and post, edit,
label, file and close nothing. Every flag is the member name of the procedure input that feeds it; a
JSON-valued flag is strict JSON (no repeated key, no NaN), and one that does not parse is a usage error.

`hold-facts --repo-root <path> --repo <owner/name> --issue <n> --pr <n> --merge-commit <sha> --asked <json>` reads
the issue body: `bad-kinds` (`acs`) when a criterion's kind is not code, evidence, human or note; `closes` when
`landing.criteria_close` holds, or when every criterion is code, note or an evidence criterion whose id (any case) is
in `--asked` (an id `--asked` lacks is never met) with the text and the measure clause the criterion has now (a
criterion edited or replaced since `measures` keeps the issue open),
after that one read; else it fetches origin and checks the merge commit
(`absent-merge` when the checkout lacks it) and prints `open` with `criteria` and `open` (evidence and human
ones), both without the met evidence criteria, `met` (their ids), `verification`, `blocks`, `pr_head`, `pr_branch`,
`workflows` and `posted` (`holding.posted_fences`).
Both verdicts carry `closes` (true for `closes`, false for `open`): the criteria the close step goes by, read
now, since an issue edited after `read` must not be closed on the earlier answer.
`--asked` is `measures.asked`, which the step counts as posted because the procedure reaches `hold-facts` by two routes
only: `measures` answering `none` (nothing asked), and `measured` answering `posted`, which it does only when each asked
criterion cites a comment that exists now. A new route into `hold-facts` must not let an unchecked `asked` in. Only an
`evidence` criterion is counted met: a human one asked to post still goes to the hold, a code one is unaffected.

`hold-graded --verdict <v> --code-unmet <json> --acceptance <json> --criteria <json>` re-reads the regrade's whole
reply against the criteria: `unmet` (`code_unmet`: the ids it names, every graded criterion with `met` false and
every `code` criterion the reply does not grade) when the verdict is not `met` or any id is unmet, else `met`.

`hold-look --repo <owner/name> --issue <n> --pr <n> --pr-head <sha> --merge-commit <sha> --posted <json> --met
<json>` prints `stale` (`answered`, `stale`) when a criterion answered (by the owner's approved look, or met by
`hold-facts`, `--met`) is still checked by a posted fence the hold may not rewrite, else `clear` (`answered`: the
look-marked criteria when the look is approved, then the `--met` ids, so a continued hold reconciles a fence that
still checks a met evidence criterion the way it does a look-answered one).

`hold-gate --repo-root <path> --issue <n> --merge-commit <sha> --criteria <json> --posted <json> --blocks
<json> --answered <json> --written <json>` prints the `holding.gate` dict as is: `ready` or the refusal
verdict (`missing-checks`, `human-checks`, `unattended`, `owner-checks`, `script-checks`, `note-checks`). The gate is
given the contract's declared command ids (`bindings.commands`, resolved at `--repo-root`): `unattended` names only
a command id the contract does not declare, so a declared command outside `workflow.verification` is held, and
`human-checks` admits a kind human `ask` check for an evidence criterion whose command is prose (issue 2183).

`hold-lint --repo-root <path> --repo <owner/name> --issue <n> --pr-head <sha> --pr-branch <b> --workflows
<json> --blocks <json> --answered <json> --block <json> --split <json>` prints `valid` or `invalid` with
`lints`, one `{issue, ac, ok, errors}` for the parent block (its posted fence less the checks naming an
answered criterion, else `--block`, skipped when null) and for each `--split` entry (the child's posted
fence, else the entry's block, linted with no blocked issues).

The write-side `hold-*` subcommands post, label, file, close and run. Each is idempotent by
itself, because the engine owes a check only to an arrival a rewind discarded: a second call with the same
flags posts, files, labels and closes nothing more. Each prints the members its check prints (the engine
stores the check's document as the step's result), and its check changes nothing.

`hold-split --repo <owner/name> --issue <n> --pr <n> --merge-commit <sha> --split <json>` (`--split`: the
`hold-gate` list of `{ac, block}`) files, for each entry in order, the open `needs-verification` issue whose
body starts `Split from #<n>: <AC> after the merge <sha>.` unless one exists, then posts its hold comment
unless it has a fence: `split` or `none` (an empty `--split`), with `children`, one `{ac, issue}` per entry.
`hold-split-check` (same flags) prints `split` or `none` with the same `children` when every entry has its
child holding a fence, else `absent`.

`hold-post --repo --issue --pr --merge-commit --criteria <json> --answered <json> --block <json> --children
<json>` posts the hold comment of `--block` (naming the criteria its checks name) unless the issue has a
fence; when it has one whose checks name an answered criterion it edits those checks, and their lines, out
in place: `posted` with `comment_id` and the `block` as it stands. A null `--block` (every open criterion was
split) posts `Delivered by PR #<pr>; the human checks are held on #<child>, ...` once and closes the issue
as completed: `closed` with a null `comment_id` and `block`. `hold-posted` (same flags) prints `posted` or
`closed` when that holds now, else `absent`.

`hold-label --repo --issue` adds `needs-verification` (creating the label) unless the issue carries it:
`labelled`; `hold-labelled` prints `labelled` or `absent`.

`hold-run --repo --issue --holder <host/..> --verdict <v> --children <json>` runs `verify-pending run` once
for each child in order, then for the issue only when `--verdict` is `posted`, on the host that is the
holder's text before its first `/`, lower-cased (`failed` with `reason` `host` and no run when that is no
hostname): `ran` or `failed` (a run exited non-zero) with `runs`, one `{issue, exit}` each, and `issue_state`
(`OPEN` or `CLOSED`), read after the runs.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys

from agent_tools.canonical import reject_duplicate_keys, reject_nonfinite_literal
from agent_tools.claims import issue_body
from agent_tools.delivery import holding, landing, look_marker, stdin_args
from agent_tools.delivery.landing import Failure, emit
from agent_tools.system import forge_api
from agent_tools.verification import verify_block

GIT_TIMEOUT = 120
MERGED_FIELDS = "number,mergeCommit,headRefOid"
COMMENT_URL = re.compile(r"https://github\.com/(?P<slug>[^/\s]+/[^/\s]+)/(?:issues|pull)/(?P<number>\d+)#issuecomment-(?P<id>\d+)")
DIRTY = "contains modified or untracked files"
MAIN_RUN_POLL_SECONDS = landing.CHECK_POLL_SECONDS
MAIN_RUN_BOUND_SECONDS = 1100  # `main-run` polls under the 1200 s wall of `closing` in the engine's command table


def _run(root: str, *args: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in landing.REPOSITORY_ENV}
    try:
        return subprocess.run(["git", "-C", root, *args], capture_output=True, text=True,
                              timeout=GIT_TIMEOUT, check=False, env=env, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise Failure("git_failed", "timeout", transient=True) from None
    except OSError as error:
        raise Failure("git_failed", str(error)) from None


def _git(root: str, *args: str) -> str:
    done = _run(root, *args)
    if done.returncode != 0:
        raise Failure("git_failed", done.stderr.strip())
    return done.stdout


def _forge(argv: list[str]):
    try:
        return forge_api.gh_json(argv)
    except forge_api.ForgeError as error:
        raise Failure(error.code, error.detail, error.transient) from None


def _issue(slug: str, number: int) -> dict:
    issue = _forge(["api", f"repos/{slug}/issues/{number}"])
    if not isinstance(issue, dict):
        raise Failure("payload_invalid", "the issue is not an object")
    return issue


def read(args: argparse.Namespace) -> dict:
    place = landing.placement(args.repo_root, args.issue)
    pulls = _forge(["pr", "list", "--repo", args.repo, "--head", place["branch"], "--state", "merged",
                    "--json", MERGED_FIELDS])
    if not isinstance(pulls, list) or not all(isinstance(pull, dict) for pull in pulls):
        raise Failure("payload_invalid", "the pull request list is not an array of objects")
    if args.head is not None:
        pulls = [pull for pull in pulls if pull.get("headRefOid") == args.head]
    if not pulls:
        return {"verdict": "unmerged"}
    pull = max(pulls, key=lambda entry: entry.get("number") if isinstance(entry.get("number"), int) else 0)
    commit = pull.get("mergeCommit")
    oid = commit.get("oid") if isinstance(commit, dict) else None
    if not isinstance(pull.get("number"), int) or not isinstance(oid, str):
        raise Failure("payload_invalid", "the merged pull request has no number or merge commit")
    body = _issue(args.repo, args.issue).get("body")
    return {"verdict": "merged", "branch": place["branch"], "worktree_path": place["worktree_path"],
            "integration_branch": place["integration_branch"],
            "closes": landing.criteria_close(body if isinstance(body, str) else ""),
            "pr": pull["number"], "merge_commit": oid}


def main_run(args: argparse.Namespace) -> dict:
    started = landing.monotonic()
    while True:
        state, failing = landing.push_run(args.repo_root, args.repo, args.merge_commit, args.integration_branch)
        if state == "red" and landing.main_red(argparse.Namespace(
                repo_root=args.repo_root, repo=args.repo, integration_branch=args.integration_branch,
                head=args.merge_commit))["verdict"] == "green":
            return {"verdict": "green", "commit": args.merge_commit}  # a newer passing run of each check supersedes it
        if state == "red":
            return {"verdict": "red", "failing": failing, "commit": args.merge_commit, "branch": args.integration_branch,
                    "named": [{"finding": name,
                               "restates": f"a red push run on {args.integration_branch} at {args.merge_commit}"}
                              for name in failing]}
        if state == "green":
            return {"verdict": "green", "commit": args.merge_commit}
        if landing.monotonic() - started >= MAIN_RUN_BOUND_SECONDS:
            return {"verdict": "pending", "commit": args.merge_commit}
        landing.sleep(MAIN_RUN_POLL_SECONDS)


def _worktrees(root: str) -> list[dict]:
    """The registered worktrees of the repository: `{path, real, branch}` each, `branch` the full ref or None."""
    found: list[dict] = []
    for line in _git(root, "worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            path = line[len("worktree "):]
            found.append({"path": path, "real": os.path.realpath(path), "branch": None})
        elif line.startswith("branch ") and found:
            found[-1]["branch"] = line[len("branch "):]
    return found


def _remove(root: str, path: str) -> bool:
    """Remove the worktree at `path` without force; False when git refused for changes."""
    done = _run(root, "worktree", "remove", path)
    if done.returncode == 0:
        return True
    if DIRTY in done.stderr:
        return False
    raise Failure("git_failed", done.stderr.strip())


def _lane_branches(root: str, branch: str) -> list[str]:
    """The `<branch>-lane-*` branches of the repository that are not yet merged into `branch`, after deleting those that
    are; empty when `branch` no longer exists."""
    if _run(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}").returncode != 0:
        return []
    kept = []
    for lane in _git(root, "for-each-ref", "--format=%(refname:short)", "refs/heads/").split():
        if not lane.startswith(f"{branch}-lane-"):
            continue
        if _run(root, "merge-base", "--is-ancestor", f"refs/heads/{lane}", f"refs/heads/{branch}").returncode == 0:
            # `branch -d` would compare a lane with no upstream against the root checkout's HEAD, which close-out has not
            # yet forwarded to the merge; the ancestor check above is the merged test, so the delete is not a force.
            _git(root, "branch", "-D", lane)
        else:
            kept.append(lane)
    return kept


def worktree(args: argparse.Namespace) -> dict:
    root, wanted = args.repo_root, os.path.realpath(args.worktree_path)
    registered = _worktrees(root)
    issue = next((entry for entry in registered if entry["real"] == wanted), None)
    branch = issue["branch"].removeprefix("refs/heads/") if issue and issue["branch"] else None
    for entry in registered:  # the lanes an outline build left behind, named as the build names them
        if entry["real"].startswith(f"{wanted}-lane-") and not _remove(root, entry["path"]):
            return {"verdict": "dirty"}
    if issue is not None and not _remove(root, args.worktree_path):
        return {"verdict": "dirty"}
    kept = _lane_branches(root, branch) if branch else []
    return {"verdict": "removed", "kept_lanes": kept} if kept else {"verdict": "removed"}


def forward(args: argparse.Namespace) -> dict:
    root, integration = args.repo_root, args.integration_branch
    _git(root, "fetch", "origin")
    if _git(root, "branch", "--show-current").strip() != integration:
        return {"verdict": "skipped"}
    if _git(root, "status", "--porcelain", "--untracked-files=no").strip():
        return {"verdict": "skipped"}
    _git(root, "merge", "--ff-only", f"origin/{integration}")
    return {"verdict": "forwarded"}


def branch(args: argparse.Namespace) -> dict:
    done = _run(args.repo_root, "rev-parse", "--verify", "--quiet", f"refs/heads/{args.branch}")
    if done.returncode == 0:
        return {"verdict": "kept"}
    if done.returncode == 1:
        return {"verdict": "gone"}
    raise Failure("git_failed", done.stderr.strip())


def issue(args: argparse.Namespace) -> dict:
    if not args.closes:
        return {"verdict": "open-criteria"}
    if str(_issue(args.repo, args.issue).get("state", "")).lower() != "closed":
        try:
            forge_api.close_issue(args.repo, args.issue, "completed")
        except forge_api.ForgeError as error:
            raise Failure(error.code, error.detail, error.transient) from None
        if str(_issue(args.repo, args.issue).get("state", "")).lower() != "closed":
            raise Failure("issue_still_open", "the issue is open after the close", transient=True)
    return {"verdict": "closed"}


def _body(slug: str, number: int) -> str:
    body = _issue(slug, number).get("body")
    return body if isinstance(body, str) else ""


def measures(args: argparse.Namespace) -> dict:
    wanted = issue_body.posted_measures(issue_body.acceptance_criteria(_body(args.repo, args.issue)))
    asked = [{"id": issue_body.ac_id(c), "measure": issue_body.measure_clause(c.text), "text": c.text}
             for c in wanted]
    return {"verdict": "some" if asked else "none", "asked": asked}


def _comment_ids(slug: str, number: int) -> set[int]:
    try:
        pages = forge_api.api_pages(f"repos/{slug}/issues/{number}/comments?per_page=100")
    except forge_api.ForgeError as error:
        raise Failure(error.code, error.detail, error.transient) from None
    return {c["id"] for page in pages if isinstance(page, list) for c in page
            if isinstance(c, dict) and isinstance(c.get("id"), int)}


def measured(args: argparse.Namespace) -> dict:
    cited = {entry["id"].upper(): entry["url"] for entry in args.citations}
    listed: dict[int, set[int]] = {}
    named: list[dict] = []
    for ask in args.asked:
        found = COMMENT_URL.fullmatch(cited.get(ask["id"].upper(), "").strip())
        number = int(found["number"]) if found else 0
        held = bool(found) and found["slug"].lower() == args.repo.lower() and number in (args.issue, args.pr)
        if held:
            if number not in listed:
                listed[number] = _comment_ids(args.repo, number)
            held = int(found["id"]) in listed[number]
        if not held:
            named.append({"finding": ask["id"], "restates": f"no posted result: {ask['measure']}"})
    if not named:
        return {"verdict": "posted"}
    return {"verdict": "missing", "missing": [entry["finding"] for entry in named], "named": named}


def hold_facts(args: argparse.Namespace) -> dict:
    body = _body(args.repo, args.issue)
    every = holding.criteria(body)
    bad = [item["id"] for item in every if item["kind"] not in holding.KINDS]
    if bad:
        return {"verdict": "bad-kinds", "acs": bad}
    asked = {ask["id"].upper(): ask for ask in args.asked}
    met = [item["id"] for item in every if item["kind"] == "evidence" and item["id"].upper() in asked
           and asked[item["id"].upper()].get("text") == item["text"]
           and asked[item["id"].upper()]["measure"] == issue_body.measure_clause(item["text"])]
    counted = [item for item in every if item["id"] not in met]
    settled = bool(met) and all(item["kind"] in ("code", "note") for item in counted)
    if landing.criteria_close(body) or settled:
        return {"verdict": "closes", "closes": True}
    _git(args.repo_root, "fetch", "origin")
    if _run(args.repo_root, "cat-file", "-e", f"{args.merge_commit}^{{commit}}").returncode != 0:
        return {"verdict": "absent-merge"}
    return {"verdict": "open", "closes": False, "criteria": counted,
            "open": [item for item in counted if item["kind"] in holding.OPEN_KINDS],
            "verification": holding.verification(args.repo_root),
            "blocks": holding.blocking(args.repo, args.issue),
            **holding.pr_facts(args.repo, args.pr),
            "posted": holding.posted_fences(args.repo, args.issue, args.merge_commit), "met": met}


def hold_graded(args: argparse.Namespace) -> dict:
    graded = {entry["id"].upper() for entry in args.acceptance}
    refused = [entry["id"] for entry in args.acceptance if entry["met"] is not True]
    ungraded = [item["id"] for item in args.criteria if item.get("kind") == "code" and item["id"].upper() not in graded]
    unmet = list(dict.fromkeys([*args.code_unmet, *refused, *ungraded]))
    return {"verdict": "unmet" if args.verdict != "met" or unmet else "met", "code_unmet": unmet}


def hold_look(args: argparse.Namespace) -> dict:
    body = _body(args.repo, args.issue)
    answered: list[str] = []
    if look_marker.read_look(body).marked:
        status = holding.look_status(repo=args.repo, issue=args.issue, pr=args.pr, head=args.pr_head,
                                     merge=args.merge_commit)
        if status.get("verdict") == "approved":
            answered = look_marker.look_acs(body)
    answered = [*answered, *(name for name in args.met if name not in answered)]
    entries = holding.stale(args.posted, answered, args.issue, holding.criteria(body))
    return {"verdict": "stale", "answered": answered, "stale": entries} if entries else {
        "verdict": "clear", "answered": answered}


def hold_gate(args: argparse.Namespace) -> dict:
    return holding.gate(criteria=args.criteria, posted=args.posted, blocks=args.blocks, answered=args.answered,
                        written=args.written, merge=args.merge_commit, issue=args.issue,
                        declared=holding.declared(args.repo_root))


def hold_lint(args: argparse.Namespace) -> dict:
    return holding.lint_all(repo_root=args.repo_root, repo=args.repo, issue=args.issue, pr_head=args.pr_head,
                            pr_branch=args.pr_branch, workflows=args.workflows, blocks=args.blocks,
                            answered=args.answered, block=args.block, split=args.split)


def hold_split(args: argparse.Namespace) -> dict:
    return holding.file_split(args.repo, args.issue, args.pr, args.merge_commit, args.split)


def hold_split_check(args: argparse.Namespace) -> dict:
    return holding.split_state(args.repo, args.issue, args.merge_commit, args.split)


def hold_post(args: argparse.Namespace) -> dict:
    return holding.post_hold(args.repo, args.issue, args.pr, args.merge_commit, args.criteria, args.answered,
                             args.block, args.children)


def hold_posted(args: argparse.Namespace) -> dict:
    return holding.post_state(args.repo, args.issue, args.answered, args.block)


def hold_label(args: argparse.Namespace) -> dict:
    holding.label_hold(args.repo, args.issue)
    return {"verdict": "labelled"}


def hold_labelled(args: argparse.Namespace) -> dict:
    return {"verdict": "labelled" if holding.label_state(args.repo, args.issue) else "absent"}


def hold_run(args: argparse.Namespace) -> dict:
    host = args.holder.split("/", 1)[0].lower()
    if not verify_block.HOST.fullmatch(host):
        return {"verdict": "failed", "reason": "host"}
    wanted = [child["issue"] for child in args.children] + ([args.issue] if args.verdict == "posted" else [])
    runs = [{"issue": number, "exit": holding.verify_run(host, args.repo, number)} for number in wanted]
    state = str(_issue(args.repo, args.issue).get("state", "")).upper()
    return {"verdict": "ran" if all(run["exit"] == 0 for run in runs) else "failed", "runs": runs,
            "issue_state": state}


def _json(text: str):
    try:
        return json.loads(text, object_pairs_hook=reject_duplicate_keys, parse_constant=reject_nonfinite_literal)
    except (ValueError, RecursionError) as error:
        raise argparse.ArgumentTypeError(f"not strict JSON: {error}") from None


def _shaped(name: str, check):
    """A JSON flag type: strict JSON that `check` accepts."""
    def parse(text: str):
        value = _json(text)
        if not check(value):
            raise argparse.ArgumentTypeError(f"not a {name}")
        return value
    return parse


def _each(item):
    return lambda value: isinstance(value, list) and all(item(entry) for entry in value)


def _int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _text(value) -> bool:
    return isinstance(value, str)


def _is_criterion(value) -> bool:
    return (isinstance(value, dict) and _text(value.get("id")) and _text(value.get("text"))
            and (value.get("kind") is None or _text(value.get("kind"))))


def _is_ask(value) -> bool:
    return isinstance(value, dict) and _text(value.get("id")) and _text(value.get("measure"))


def _is_citation(value) -> bool:
    return isinstance(value, dict) and _text(value.get("id")) and _text(value.get("url"))


def _is_posted(value) -> bool:
    return (isinstance(value, dict) and _int(value.get("issue")) and isinstance(value.get("checks"), list)
            and isinstance(value.get("results"), bool) and (value.get("merge") is None or _text(value.get("merge"))))


def _is_graded(value) -> bool:
    return isinstance(value, dict) and _text(value.get("id")) and isinstance(value.get("met"), bool)


def _is_written(value) -> bool:
    return isinstance(value, dict) and _text(value.get("ac")) and _text(value.get("check"))


def _is_child(value) -> bool:
    return isinstance(value, dict) and _text(value.get("ac")) and _int(value.get("issue"))


def _is_split(value) -> bool:
    return isinstance(value, dict) and _text(value.get("ac")) and "block" in value


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        emit({"verdict": "error", "error": "usage", "transient": False, "detail": message})
        raise SystemExit(2)


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="closing", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)

    def number(text: str) -> int:
        if not text.isdigit() or int(text) < 1:
            raise argparse.ArgumentTypeError(f"not a positive integer: {text!r}")
        return int(text)

    def flag(text: str) -> bool:
        if text not in ("true", "false"):
            raise argparse.ArgumentTypeError(f"not true or false: {text!r}")
        return text == "true"

    sub = commands.add_parser("read")
    sub.add_argument("--repo-root", required=True)
    sub.add_argument("--issue", required=True, type=number)
    sub.add_argument("--repo", required=True)
    sub.add_argument("--head")
    sub = commands.add_parser("main-run")
    sub.add_argument("--repo-root", required=True)
    sub.add_argument("--repo", required=True)
    sub.add_argument("--integration-branch", required=True)
    sub.add_argument("--merge-commit", required=True)
    sub = commands.add_parser("worktree")
    sub.add_argument("--repo-root", required=True)
    sub.add_argument("--worktree-path", required=True)
    sub = commands.add_parser("forward")
    sub.add_argument("--repo-root", required=True)
    sub.add_argument("--integration-branch", required=True)
    sub = commands.add_parser("branch")
    sub.add_argument("--repo-root", required=True)
    sub.add_argument("--branch", required=True)
    sub = commands.add_parser("issue")
    sub.add_argument("--repo", required=True)
    sub.add_argument("--issue", required=True, type=number)
    sub.add_argument("--closes", required=True, type=flag)
    sub = commands.add_parser("measures")
    sub.add_argument("--repo", required=True)
    sub.add_argument("--issue", required=True, type=number)
    sub = commands.add_parser("measured")
    sub.add_argument("--repo", required=True)
    sub.add_argument("--issue", required=True, type=number)
    sub.add_argument("--pr", required=True, type=number)
    sub.add_argument("--asked", required=True, type=_shaped("list of asked measures", _each(_is_ask)))
    sub.add_argument("--citations", required=True, type=_shaped("list of citations", _each(_is_citation)))
    texts = _shaped("list of strings", _each(_text))
    numbers = _shaped("list of integers", _each(_int))
    hold = commands.add_parser("hold-facts")
    hold.add_argument("--repo-root", required=True)
    hold.add_argument("--repo", required=True)
    hold.add_argument("--issue", required=True, type=number)
    hold.add_argument("--pr", required=True, type=number)
    hold.add_argument("--merge-commit", required=True)
    hold.add_argument("--asked", required=True, type=_shaped("list of asked measures", _each(_is_ask)))
    hold = commands.add_parser("hold-graded")
    hold.add_argument("--verdict", required=True)
    hold.add_argument("--code-unmet", required=True, type=texts)
    hold.add_argument("--acceptance", required=True, type=_shaped("list of graded criteria", _each(_is_graded)))
    hold.add_argument("--criteria", required=True, type=_shaped("list of criteria", _each(_is_criterion)))
    hold = commands.add_parser("hold-look")
    hold.add_argument("--repo", required=True)
    hold.add_argument("--issue", required=True, type=number)
    hold.add_argument("--pr", required=True, type=number)
    hold.add_argument("--pr-head", required=True)
    hold.add_argument("--merge-commit", required=True)
    hold.add_argument("--posted", required=True, type=_shaped("list of posted fences", _each(_is_posted)))
    hold.add_argument("--met", required=True, type=texts)
    hold = commands.add_parser("hold-gate")
    hold.add_argument("--repo-root", required=True)
    hold.add_argument("--issue", required=True, type=number)
    hold.add_argument("--merge-commit", required=True)
    hold.add_argument("--criteria", required=True, type=_shaped("list of criteria", _each(_is_criterion)))
    hold.add_argument("--posted", required=True, type=_shaped("list of posted fences", _each(_is_posted)))
    hold.add_argument("--blocks", required=True, type=numbers)
    hold.add_argument("--answered", required=True, type=texts)
    hold.add_argument("--written", required=True, type=_shaped("list of written checks", _each(_is_written)))
    hold = commands.add_parser("hold-lint")
    hold.add_argument("--repo-root", required=True)
    hold.add_argument("--repo", required=True)
    hold.add_argument("--issue", required=True, type=number)
    hold.add_argument("--pr-head", required=True)
    hold.add_argument("--pr-branch", required=True)
    hold.add_argument("--workflows", required=True, type=texts)
    hold.add_argument("--blocks", required=True, type=numbers)
    hold.add_argument("--answered", required=True, type=texts)
    hold.add_argument("--block", required=True, type=_json)
    hold.add_argument("--split", required=True, type=_shaped("list of split entries", _each(_is_split)))
    split = _shaped("list of split entries", _each(_is_split))
    children = _shaped("list of split children", _each(_is_child))
    for name in ("hold-split", "hold-split-check"):
        hold = commands.add_parser(name)
        hold.add_argument("--repo", required=True)
        hold.add_argument("--issue", required=True, type=number)
        hold.add_argument("--pr", required=True, type=number)
        hold.add_argument("--merge-commit", required=True)
        hold.add_argument("--split", required=True, type=split)
    for name in ("hold-post", "hold-posted"):
        hold = commands.add_parser(name)
        hold.add_argument("--repo", required=True)
        hold.add_argument("--issue", required=True, type=number)
        hold.add_argument("--pr", required=True, type=number)
        hold.add_argument("--merge-commit", required=True)
        hold.add_argument("--criteria", required=True, type=_shaped("list of criteria", _each(_is_criterion)))
        hold.add_argument("--answered", required=True, type=texts)
        hold.add_argument("--block", required=True,
                          type=_shaped("block or null", lambda value: value is None or isinstance(value, dict)))
        hold.add_argument("--children", required=True, type=children)
    for name in ("hold-label", "hold-labelled"):
        hold = commands.add_parser(name)
        hold.add_argument("--repo", required=True)
        hold.add_argument("--issue", required=True, type=number)
    hold = commands.add_parser("hold-run")
    hold.add_argument("--repo", required=True)
    hold.add_argument("--issue", required=True, type=number)
    hold.add_argument("--holder", required=True)
    hold.add_argument("--verdict", required=True)
    hold.add_argument("--children", required=True, type=children)
    return parser


COMMANDS = {"read": read, "main-run": main_run, "measures": measures, "measured": measured, "worktree": worktree, "forward": forward, "branch": branch, "issue": issue,
            "hold-facts": hold_facts, "hold-graded": hold_graded, "hold-look": hold_look, "hold-gate": hold_gate, "hold-lint": hold_lint,
            "hold-split": hold_split, "hold-split-check": hold_split_check, "hold-post": hold_post,
            "hold-posted": hold_posted, "hold-label": hold_label, "hold-labelled": hold_labelled,
            "hold-run": hold_run}


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(stdin_args.expand(argv, parser))
    try:
        emit(COMMANDS[args.command](args))
    except Failure as failure:
        emit({"verdict": "error", "error": failure.code, "transient": failure.transient,
              "detail": failure.detail})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
