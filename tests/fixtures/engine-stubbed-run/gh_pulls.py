"""The stubbed world's fake pull-request forge: a `gh` front.

Run as `python gh_pulls.py <state.json> <forge gh> <args...>`. It answers the pull-request calls
a landing makes from the state file, against the bare `origin` the state names, and execs
`<forge gh>` (the tracker fake) for every other argv:

  pr create --repo S --base B --head H --title T --body Y [--draft]
  pr ready N --repo S    a draft becomes ready; a pull request that is not a draft is answered with gh's notice, exit 0
  pr list --repo S --head H --state open|merged|all --json <fields>
  pr view N --repo S --json <fields>
  pr merge N --repo S --merge --match-head-commit SHA --delete-branch   refused while the pull request is a draft
  api -X PATCH repos/S/pulls/N -f body=T   the pull request's body becomes T
  api repos/S/commits/<sha>/pulls?per_page=100   the pull requests headed at <sha>, and open ones containing it
  api --paginate --slurp repos/S/pulls/N/commits?per_page=100   one page: each commit's `commit.message`
  api repos/S/pulls?state=<open|closed|all>&base=...&head=...
  api repos/S/branches/<b>/protection      GitHub's plan-gated 403, as `gh` reports it
  api repos/S/branches/<b>
  api repos/S/branches/<b>/protection/required_status_checks   classic protection that requires nothing
  api repos/S/pulls/N      the REST pull request: number, state (open|closed), merged, merge_commit_sha,
                           head {sha, ref, repo}, base {ref, repo}
  api repos/S/compare/<spec> and api repos/S/contents/<path>   GitHub's 404 as `gh` reports it, so the world
                           declares no look file set and a kept approval never holds there
  api --paginate --slurp repos/S/rules/branches/<b>?per_page=100   one page: `[]` when `forge_required` is
                           empty, else one `required_status_checks` rule holding `forge_required`
  api --paginate --slurp repos/S/commits/<sha>/check-runs?per_page=100   one page `{total_count, check_runs}`
                           built from the `CheckRun` entries of the rollup answered at <sha> (the same
                           `rollup`/`rollups` choice as `statusCheckRollup`, registering the head): `name`,
                           lower-cased `status` and `conclusion`, `started_at` and `completed_at` from
                           `startedAt`, and `app.id` from the entry's `appId` (default `FIXTURE_APP`, 1)
                           A <sha> of `main` that no pull request has as its head answers `main_runs_at` instead, and
                           registers no head: the `main_runs` sequence given per run, one entry per read of the newest
                           commit (a landing's `main` reading, issue 1999)
  api --paginate --slurp repos/S/commits/<sha>/statuses?per_page=100   one page: that rollup's
                           `StatusContext` entries as `{context, state (lower-cased), updated_at}`
  api graphql (the closingIssuesReferences query of a pull request: its body's `Closes #<n>` lines)
  api --include rate_limit   with the state's `clock` true: the forge's clock, a `date` header of the host's time,
                           or of the instant the state's `clock_at` names when it is set

The state is `{"slug", "bare", "git", "next", "pulls", "rollup", "events", "rollups",
"rollup_heads", "advance", "advanced", "main_change", "main_moves", "merge_behind", "merge_policy",
"blocked_once", "strict", "forge_required"}`, read and written under an exclusive lock; `forge_required` (a list of
the rulesets' `{context, integration_id}` entries, default empty) is what the rules read answers. A merge lands only the head named by
`--match-head-commit` and only with `--delete-branch`; it is a real `--no-ff` merge into `main` of
the bare, and it does not close the issue. Each event of `events` fires once. `move-head` (adds a
commit on top of the head branch) and `steal-lock` (moves the land lock of `main`, in the tracker
fake's ref store, to the sha of a second open pull request) fire on the first read of
`statusCheckRollup` of a pull request, after that read's answer is computed; `close-pull` fires there
too and sets the pull request read to `CLOSED` (`pr list --state open` then omits it and `pr view`
answers `CLOSED`). `steal-lock-at-head`
(the same move) and `drop-lock-at-head` (deletes the lock ref) fire before the answer, on a
`pr view` whose `--json` is exactly `headRefOid`; one entry per distinct name fires on each such
read, so a name listed twice fires on two reads. A token variable in the environment is refused with
exit 65.

`rollups`, when not null, answers the i-th distinct head a `statusCheckRollup` is read at (heads
are listed in `rollup_heads` in order of first read) with `rollups[min(i, len(rollups) - 1)]`.
After the answer of each of the first `advance` reads of `statusCheckRollup`, one commit goes to
the bare's `main`: `main_change` (`{"path", "text"}`) for the first, `main-<k>.txt` otherwise (k
counts every commit this fake makes to `main`, from 1). `mergeStateStatus` reads `BEHIND` when the
bare's `main` tip is not an ancestor of an open pull request's head, else `CLEAN`; with `strict`
false (branch protection's up-to-date rule off; the state's default is true) it reads `CLEAN` either
way, and a merge of a head that does not contain `main` is still the real `--no-ff` merge. Each of the
first `merge_behind` merges commits to `main` and fails (exit 1, the base is not up to date)
and each of the next `merge_policy` merges fails with the policy refusal and makes the next read of
`mergeStateStatus` answer `BLOCKED`, once; a refused merge changes no pull request. Every commit
runs with `commit.gpgsign=false` and a fixed identity.

Two runs of one fake forge (`tests/engine_two_runs.py`) share this state, one bare and one ref store: a run whose
environment names
`FORGE_REFS_WORLD` has its ref calls (the land lock's) answered from that tracker fake's state directory, and one whose
environment names `FORGE_ISSUE_WORLDS` (a JSON object of issue number to tracker fake state directory) has each call about
one of those issues (its comments, the claim's) answered from that issue's directory, so a landing that reads the claim of
the run holding the lock finds it.

The tracker fake answers a read of the issue from one fixed response; once the tracker fake's store
holds the issue closed, this front lays that state over the read's `state` and `state_reason`.
"""

import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path

PLAN_GATED = ('{"message":"Upgrade to GitHub Pro or make this repository public to enable this '
              'feature.","documentation_url":"https://docs.github.com/rest/branches/'
              'branch-protection#get-branch-protection","status":"403"}')
LOCK_REF = "refs/agent-locks/land/main"
FIXTURE_APP = 1
HEAD_EVENTS = ("steal-lock-at-head", "drop-lock-at-head")
PLAIN = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
         "GIT_AUTHOR_NAME": "forge", "GIT_AUTHOR_EMAIL": "forge@example.invalid",
         "GIT_COMMITTER_NAME": "forge", "GIT_COMMITTER_EMAIL": "forge@example.invalid"}


def fail(message: str, code: int = 1) -> None:
    sys.stderr.write(f"fake gh: {message}\n")
    sys.exit(code)


def git(state: dict, *args: str, cwd: str | None = None, check: bool = True) -> str:
    done = subprocess.run([state["git"], *args], cwd=cwd, capture_output=True, text=True,
                          env={**os.environ, **PLAIN})
    if check and done.returncode != 0:
        fail(f"git {' '.join(args)} failed: {done.stderr.strip()}")
    return done.stdout.strip() if done.returncode == 0 else ""


def tip(state: dict, branch: str) -> str:
    return git(state, "-C", state["bare"], "rev-parse", "--verify", "--quiet",
               f"refs/heads/{branch}^{{commit}}", check=False)


def scratch(state: dict, branch: str) -> str:
    """A clone of the bare on `branch`, in a new temporary directory."""
    clone = tempfile.mkdtemp(prefix="forge-scratch-")
    git(state, "clone", "--quiet", "--branch", branch, state["bare"], clone)
    return clone


def options(argv: list[str]) -> dict:
    found: dict = {}
    index = 0
    while index < len(argv):
        word = argv[index]
        if word.startswith("--") and index + 1 < len(argv) and not argv[index + 1].startswith("--"):
            found[word] = argv[index + 1]
            index += 2
        else:
            found[word] = True
            index += 1
    return found


def head_of(state: dict, pull: dict) -> str:
    if pull["state"] == "OPEN" and "fixedHead" not in pull:
        return tip(state, pull["headRefName"]) or pull["headRefOid"]
    return pull.get("fixedHead", pull["headRefOid"])


def commits_of(state: dict, pull: dict) -> list[dict]:
    if pull["state"] == "MERGED":
        span = f"{pull['mergeCommit']['oid']}^1..{pull['mergeCommit']['oid']}^2"
    elif "fixedHead" in pull:
        return []
    else:
        span = f"refs/heads/main..{head_of(state, pull)}"
    text = git(state, "-C", state["bare"], "log", "--reverse", "--format=%H%x00%s%x00%b%x01", span)
    commits = []
    for entry in text.split("\x01"):
        if entry.strip():
            oid, headline, body = (entry.strip("\n").split("\x00") + ["", ""])[:3]
            commits.append({"oid": oid, "messageHeadline": headline, "messageBody": body.strip()})
    return commits


def behind(state: dict, pull: dict, head: str) -> bool:
    """True when `strict` and the bare's `main` tip is not an ancestor of the open pull request's head."""
    if not state.get("strict", True) or pull["state"] != "OPEN" or "fixedHead" in pull:
        return False
    done = subprocess.run([state["git"], "-C", state["bare"], "merge-base", "--is-ancestor",
                           "refs/heads/main", head], capture_output=True, text=True)
    return done.returncode == 1


def contains(state: dict, pull: dict, sha: str) -> bool:
    """True when `sha` is the pull request's head or, for an open one, an ancestor of it (GitHub lists a
    commit's pull requests by the commits they contain)."""
    head = head_of(state, pull)
    if head == sha:
        return True
    if pull["state"] != "OPEN" or "fixedHead" in pull:
        return False
    done = subprocess.run([state["git"], "-C", state["bare"], "merge-base", "--is-ancestor", sha, head],
                          capture_output=True, text=True)
    return done.returncode == 0


def rollup_at(state: dict, head: str, fields: str) -> list:
    """The rollup answered for `head`; a read of `statusCheckRollup` registers the head in order."""
    rollups = state["rollups"]
    if rollups is None or "statusCheckRollup" not in fields.split(","):
        return state["rollup"]
    heads = state["rollup_heads"]
    if head not in heads:
        heads.append(head)
    return rollups[min(heads.index(head), len(rollups) - 1)]


def view(state: dict, pull: dict, fields: str = "") -> dict:
    head = head_of(state, pull)
    return {**pull, "isDraft": pull.get("isDraft", False), "headRefOid": head, "mergeStateStatus": "BEHIND" if behind(state, pull, head) else "CLEAN",
            "statusCheckRollup": rollup_at(state, head, fields), "commits": commits_of(state, pull),
            "closingIssuesReferences": [], "mergeCommit": pull.get("mergeCommit")}


def rest(state: dict, pull: dict) -> dict:
    repo = {"full_name": state["slug"]}
    merged = pull["state"] == "MERGED"
    return {"number": pull["number"], "state": "open" if pull["state"] == "OPEN" else "closed",
            "merged_at": "2026-11-06T10:00:00Z" if merged else None,
            "html_url": pull["url"], "updated_at": "2026-11-06T10:00:00Z",
            "base": {"ref": pull["baseRefName"], "repo": repo},
            "head": {"ref": pull["headRefName"], "sha": head_of(state, pull), "repo": repo}}


def rest_pull(state: dict, pull: dict) -> dict:
    """The REST pull request `api repos/S/pulls/N` answers: `rest` with its merge state."""
    merged = pull["state"] == "MERGED"
    return {**rest(state, pull), "merged": merged, "body": pull.get("body", ""),
            "merge_commit_sha": pull["mergeCommit"]["oid"] if merged else None}


def check_runs_at(state: dict, sha: str) -> dict:
    """The check-runs page of `sha`: the `CheckRun` entries of the rollup answered at that head."""
    entries = [e for e in rollup_at(state, sha, "statusCheckRollup") if e.get("__typename") == "CheckRun"]
    runs = [{"name": e["name"], "status": e["status"].lower(), "conclusion": e["conclusion"].lower(),
             "started_at": e["startedAt"], "completed_at": e["startedAt"],
             "app": {"id": e.get("appId", FIXTURE_APP)}} for e in entries]
    return {"total_count": len(runs), "check_runs": runs}


def is_main_commit(state: dict, sha: str) -> bool:
    """Whether `sha` is a commit of the bare's `main` that no pull request has as its head."""
    if any(head_of(state, pull) == sha for pull in state["pulls"]):
        return False
    done = subprocess.run([state["git"], "-C", state["bare"], "merge-base", "--is-ancestor", sha, "refs/heads/main"],
                          capture_output=True, text=True)
    return done.returncode == 0


def main_runs_at(state: dict, sha: str) -> dict:
    """The check-runs page of a commit of `main` (issue 1999): `main_runs` answers the newest commit, the i-th read of it
    with `main_runs[min(i, len(main_runs) - 1)]` (a run is `{name, status, conclusion, started_at, completed_at}`), and
    every older commit of `main` has no run. With `main_runs` null the newest commit has one green `Fixture Checks` run."""
    runs = state.get("main_runs") or [[{"name": "Fixture Checks", "status": "completed", "conclusion": "success",
                                        "started_at": "2026-11-06T09:00:00Z", "completed_at": "2026-11-06T09:05:00Z"}]]
    if sha != tip(state, "main"):
        return {"total_count": 0, "check_runs": []}
    reads = state["main_reads"] = state.get("main_reads", 0) + 1
    found = [{**run, "app": {"id": FIXTURE_APP}} for run in runs[min(reads - 1, len(runs) - 1)]]
    return {"total_count": len(found), "check_runs": found}


def statuses_at(state: dict, sha: str) -> list[dict]:
    """The statuses page of `sha`: the `StatusContext` entries of the rollup answered at that head."""
    return [{"context": e["context"], "state": e["state"].lower(), "updated_at": e["startedAt"]}
            for e in rollup_at(state, sha, "statusCheckRollup") if e.get("__typename") == "StatusContext"]


def not_found() -> None:
    """GitHub's 404 as `gh` reports it."""
    sys.stdout.write('{"message":"Not Found","status":"404"}\n')
    fail("Not Found (HTTP 404)")


def find(state: dict, number: str) -> dict:
    for pull in state["pulls"]:
        if str(pull["number"]) == number:
            return pull
    fail(f"no pull request {number}")
    raise SystemExit(1)


def main_commit(state: dict, change: dict | None = None) -> None:
    """One commit to the bare's `main`: `change`'s file, else `main-<k>.txt`."""
    state["main_moves"] += 1
    path, text = (change["path"], change["text"]) if change else (
        f"main-{state['main_moves']}.txt", f"main moved {state['main_moves']}\n")
    clone = scratch(state, "main")
    target = Path(clone, path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    git(state, "-C", clone, "add", path)
    git(state, "-C", clone, "-c", "commit.gpgsign=false", "commit", "--quiet", "-m",
        f"move main {state['main_moves']}")
    git(state, "-C", clone, "push", "--quiet", state["bare"], "HEAD:refs/heads/main")


def advance(state: dict) -> None:
    """After a read of `statusCheckRollup`: one commit to `main` for each of the first `advance` reads."""
    if state["advanced"] >= state["advance"]:
        return
    state["advanced"] += 1
    main_commit(state, state["main_change"] if state["advanced"] == 1 else None)


def steal_pull(state: dict, sha: str) -> None:
    """Open a second pull request headed at `sha` and hand the land lock of `main` to it."""
    number = state["next"]
    state["next"] += 1
    state["pulls"].append({
        "number": number, "state": "OPEN", "baseRefName": "main",
        "headRefName": "stolen-lock", "headRefOid": sha, "fixedHead": sha,
        "title": "A second pull request", "body": "",
        "url": f"https://github.com/{state['slug']}/pull/{number}"})
    set_lock(sha)


def fire_at_head(state: dict) -> None:
    """Before the answer of a `headRefOid`-only read: one pending entry of each lock-at-head name."""
    kept, seen = [], set()
    for event in state["events"]:
        name = event["event"]
        if name not in HEAD_EVENTS or name in seen:
            kept.append(event)
            continue
        seen.add(name)
        if name == "steal-lock-at-head":
            steal_pull(state, event["sha"])
        else:
            set_lock(None)
    state["events"] = kept


def fire(state: dict, read: dict) -> None:
    """Fire every pending read event, once; the read of `read` that called this has already been answered."""
    pending = [e for e in state["events"] if e["event"] not in HEAD_EVENTS]
    state["events"] = [e for e in state["events"] if e["event"] in HEAD_EVENTS]
    for event in pending:
        if event["event"] == "move-head":
            pull = next(p for p in state["pulls"] if p["state"] == "OPEN")
            clone = scratch(state, pull["headRefName"])
            Path(clone, "moved.txt").write_text("the head moved\n", encoding="utf-8")
            git(state, "-C", clone, "add", "moved.txt")
            git(state, "-C", clone, "commit", "--quiet", "-m", "move the head")
            git(state, "-C", clone, "push", "--quiet", state["bare"],
                f"HEAD:refs/heads/{pull['headRefName']}")
        elif event["event"] == "steal-lock":
            steal_pull(state, event["sha"])
        elif event["event"] == "close-pull":
            read["state"] = "CLOSED"


def set_lock(sha: str | None) -> None:
    """Move the land lock of `main` in the tracker fake's ref store to `sha`; None deletes it."""
    forge = Path(os.environ.get("FORGE_REFS_WORLD") or os.environ["FORGE_WORLD"])
    with open(forge / "refs.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        store = json.loads((forge / "refs.json").read_text("utf-8"))
        if sha is None:
            store["refs"].pop(LOCK_REF, None)
        else:
            store["refs"][LOCK_REF] = sha
        scratch_file = forge / "refs.json.tmp"
        scratch_file.write_text(json.dumps(store), encoding="utf-8")
        os.replace(scratch_file, forge / "refs.json")


def create(state: dict, flags: dict) -> None:
    head = tip(state, flags["--head"])
    if not head:
        fail(f"no branch {flags['--head']} on the remote")
    number = state["next"]
    state["next"] += 1
    url = f"https://github.com/{state['slug']}/pull/{number}"
    state["pulls"].append({"number": number, "state": "OPEN", "baseRefName": flags["--base"],
                           "headRefName": flags["--head"], "headRefOid": head, "isDraft": "--draft" in flags,
                           "title": flags["--title"], "body": flags.get("--body", ""), "url": url})
    print(url)


def merge(state: dict, number: str, flags: dict) -> None:
    pull = find(state, number)
    head = head_of(state, pull)
    if pull["state"] != "OPEN":
        fail(f"pull request {number} is not open")
    if pull.get("isDraft"):
        fail(f"Pull request #{number} is still a draft")
    if "--delete-branch" not in flags:
        fail("this fake lands only with --delete-branch")
    if flags.get("--match-head-commit") != head:
        fail(f"head branch was modified: the head is {head}")
    if state["merge_behind"] > 0:
        state["merge_behind"] -= 1
        main_commit(state)
        fail(f"Pull request #{number} is not mergeable: the head branch is not up to date with the "
             "base branch")
    if state["merge_policy"] > 0:
        state["merge_policy"] -= 1
        state["blocked_once"] = True
        fail("the base branch policy prohibits the merge")
    clone = scratch(state, pull["baseRefName"])
    git(state, "-C", clone, "merge", "--quiet", "--no-ff", "--no-edit", f"origin/{pull['headRefName']}")
    git(state, "-C", clone, "push", "--quiet", state["bare"], f"HEAD:refs/heads/{pull['baseRefName']}")
    git(state, "-C", state["bare"], "update-ref", "-d", f"refs/heads/{pull['headRefName']}")
    pull.update(state="MERGED", headRefOid=head,
                mergeCommit={"oid": tip(state, pull["baseRefName"])})


def ready(state: dict, number: str) -> None:
    pull = find(state, number)
    if pull["state"] != "OPEN":
        fail(f"pull request {number} is not open")
    if not pull.get("isDraft"):
        sys.stderr.write(f'! Pull request #{number} is already "ready for review"\n')
        return
    pull["isDraft"] = False
    sys.stderr.write(f"✓ Pull request #{number} is marked as \"ready for review\"\n")


def listing(state: dict, flags: dict) -> list[dict]:
    wanted = {"open": ("OPEN",), "merged": ("MERGED",), "closed": ("MERGED", "CLOSED"),
              "all": ("OPEN", "MERGED", "CLOSED")}[flags.get("--state", "open")]
    return [p for p in state["pulls"] if p["state"] in wanted
            and ("--head" not in flags or p["headRefName"] == flags["--head"])]


def project(entry: dict, fields: str) -> dict:
    return {name: entry[name] for name in fields.split(",") if name in entry}


def api(state: dict, path: str, paged: bool = False) -> object:
    route, _, query = path.partition("?")
    params = dict(part.partition("=")[::2] for part in query.split("&") if part)
    parts = route.split("/")
    prefix = ["repos", *state["slug"].split("/")]
    if parts[:3] != prefix:
        return None
    rest_of = parts[3:]
    if len(rest_of) == 3 and rest_of[0] == "commits" and rest_of[2] == "pulls":
        return [rest(state, p) for p in state["pulls"] if contains(state, p, rest_of[1])]
    if len(rest_of) == 3 and rest_of[0] == "pulls" and rest_of[2] == "commits":
        pull = find(state, rest_of[1])
        return [[{"sha": c["oid"], "commit": {"message": "\n\n".join(
            part for part in (c["messageHeadline"], c["messageBody"]) if part)}}
            for c in commits_of(state, pull)]]
    if rest_of == ["pulls"]:
        if params.get("page", "1") != "1":
            return []
        wanted = {"open": ("OPEN",), "closed": ("MERGED", "CLOSED"),
                  "all": ("OPEN", "MERGED", "CLOSED")}[params.get("state", "open")]
        found = [p for p in state["pulls"] if p["state"] in wanted
                 and ("base" not in params or p["baseRefName"] == params["base"])
                 and ("head" not in params or f"{prefix[1]}:{p['headRefName']}" == params["head"])]
        return [rest(state, p) for p in found]
    if len(rest_of) == 2 and rest_of[0] == "pulls":
        return rest_pull(state, find(state, rest_of[1]))
    if rest_of[:1] in (["compare"], ["contents"]):
        not_found()
    if len(rest_of) == 3 and rest_of[0] == "rules" and rest_of[1] == "branches":
        page = [] if not state.get("forge_required") else [{
            "type": "required_status_checks",
            "parameters": {"required_status_checks": state["forge_required"]}}]
        return [page] if paged else page
    if len(rest_of) == 3 and rest_of[0] == "commits" and rest_of[2] in ("check-runs", "statuses"):
        if is_main_commit(state, rest_of[1]):
            page = main_runs_at(state, rest_of[1]) if rest_of[2] == "check-runs" else []
        else:
            page = (check_runs_at if rest_of[2] == "check-runs" else statuses_at)(state, rest_of[1])
        return [page] if paged else page
    if len(rest_of) == 4 and rest_of[0] == "branches" and rest_of[2:] == ["protection", "required_status_checks"]:
        return {"checks": [], "contexts": []}
    if len(rest_of) == 3 and rest_of[0] == "branches" and rest_of[2] == "protection":
        sys.stdout.write(PLAN_GATED + "\n")
        sys.stderr.write("gh: Upgrade to GitHub Pro or make this repository public to enable this "
                         "feature. (HTTP 403)\n")
        sys.exit(1)
    if len(rest_of) == 2 and rest_of[0] == "branches":
        found_tip = tip(state, rest_of[1])
        if not found_tip:
            sys.stdout.write('{"message":"Branch not found","status":"404"}\n')
            fail("Branch not found (HTTP 404)")
        return {"name": rest_of[1], "commit": {"sha": found_tip}}
    return None


def handle(state: dict, argv: list[str]) -> bool:
    """Answer `argv` and return true, or return false when it is not a pull-request call."""
    flags = options(argv[2:] if argv[:1] == ["pr"] and len(argv) > 1 else argv)
    if argv[:2] == ["pr", "create"] and flags.get("--repo") == state["slug"]:
        create(state, flags)
        return True
    if argv[:2] == ["pr", "list"] and "--search" not in flags and flags.get("--repo") == state["slug"]:
        print(json.dumps([project(view(state, p, flags["--json"]), flags["--json"])
                          for p in listing(state, flags)]))
        return True
    if argv[:2] == ["pr", "view"] and len(argv) > 2 and flags.get("--repo") == state["slug"]:
        pull = find(state, argv[2])
        fields = flags["--json"]
        if fields == "headRefOid":
            fire_at_head(state)
        answer = project(view(state, pull, fields), fields)
        if "mergeStateStatus" in answer and state["blocked_once"]:
            answer["mergeStateStatus"], state["blocked_once"] = "BLOCKED", False
        print(json.dumps(answer))
        if "statusCheckRollup" in fields.split(","):
            fire(state, pull)
            advance(state)
        return True
    if argv[:2] == ["pr", "ready"] and len(argv) > 2 and flags.get("--repo") == state["slug"]:
        ready(state, argv[2])
        return True
    if argv[:2] == ["pr", "merge"] and len(argv) > 2 and flags.get("--repo") == state["slug"]:
        merge(state, argv[2], flags)
        return True
    patched = None
    if argv[:3] == ["api", "-X", "PATCH"] and len(argv) > 3:
        patched = re.fullmatch(rf"repos/{re.escape(state['slug'])}/pulls/(\d+)", argv[3])
    if patched is not None:
        pull = find(state, patched.group(1))
        pull["body"] = next((a[len("body="):] for a in argv if a.startswith("body=")), pull["body"])
        print(json.dumps(rest_pull(state, pull)))
        return True
    if argv[:2] == ["api", "graphql"] and "closingIssuesReferences" in " ".join(argv):
        number = next((a[len("number="):] for a in argv if a.startswith("number=")), "")
        pull = next((p for p in state["pulls"] if str(p["number"]) == number), None)
        closes = re.findall(r"^Closes #(\d+)", pull["body"], re.MULTILINE) if pull else []
        print(json.dumps({"data": {"repository": {"pullRequest": {"closingIssuesReferences": {
            "nodes": [{"number": int(n)} for n in closes]}}}}}))
        return True
    if state.get("clock") and argv == ["api", "--include", "rate_limit"]:
        at = (datetime.fromisoformat(state["clock_at"].replace("Z", "+00:00")).astimezone(timezone.utc)
              if state.get("clock_at") else datetime.now(timezone.utc))
        print(f"HTTP/2.0 200 OK\ndate: {format_datetime(at, usegmt=True)}\n\n{{}}")
        return True
    paged = argv[:3] == ["api", "--paginate", "--slurp"] and len(argv) == 4
    if (paged and re.search(r"/(pulls/\d+/commits|rules/branches/[^/?]+|commits/[^/?]+/(check-runs|statuses))\?", argv[3])
            or len(argv) == 2 and argv[0] == "api"):
        answer = api(state, argv[-1], paged)
        if answer is None:
            return False
        print(json.dumps(answer))
        return True
    return False


def issue_read(state: dict, forge: str, argv: list[str]) -> bool:
    """Answer a read of the tracker's issue with the store's closed state laid over the fixed answer."""
    if len(argv) != 2 or argv[0] != "api" or not argv[1].startswith(f"repos/{state['slug']}/issues/"):
        return False
    number = argv[1].rsplit("/", 1)[1]
    store = json.loads((Path(os.environ["FORGE_WORLD"]) / "store.json").read_text("utf-8"))
    held = store.get("issue_state")
    if not number.isdigit() or held is None or int(number) != store["issue"] or held["state"] != "closed":
        return False
    done = subprocess.run([forge, *argv], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        sys.stdout.write(done.stdout)
        sys.stderr.write(done.stderr)
        sys.exit(done.returncode)
    answer = json.loads(done.stdout)
    answer.update(state="closed", state_reason=held["state_reason"])
    print(json.dumps(answer))
    return True


def ref_call(slug: str, argv: list[str]) -> bool:
    """Whether `argv` is a call the tracker fake answers from its ref store (the land lock's refs)."""
    if argv[:1] != ["api"] or len(argv) < 2:
        return False
    return (any(word.startswith(f"repos/{slug}/git/") for word in argv[1:])
            or argv[1:] == [f"repos/{slug}", "--jq", ".node_id"]
            or (argv[1] == "graphql" and any("updateRefs(" in word for word in argv)))


def issue_world(slug: str, argv: list[str]) -> str | None:
    """The tracker fake's state directory of the issue `argv` is about, when `FORGE_ISSUE_WORLDS` names it."""
    worlds = json.loads(os.environ.get("FORGE_ISSUE_WORLDS") or "{}")
    for word in argv[1:]:
        match = re.fullmatch(rf"repos/{re.escape(slug)}/issues/(\d+)(?:/.*)?", word.partition("?")[0])
        if match and match.group(1) in worlds:
            return worlds[match.group(1)]
    return None


def main() -> None:
    state_path, forge, argv = Path(sys.argv[1]), sys.argv[2], sys.argv[3:]
    if os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN"):
        fail("a token variable reached the child", 65)
    with open(f"{state_path}.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = json.loads(state_path.read_text(encoding="utf-8"))
        before = json.dumps(state, sort_keys=True)
        try:
            handled = handle(state, argv)
        finally:
            if json.dumps(state, sort_keys=True) != before:
                scratch_file = Path(f"{state_path}.tmp")
                scratch_file.write_text(json.dumps(state), encoding="utf-8")
                os.replace(scratch_file, state_path)
    if not handled and not issue_read(state, forge, argv):
        if os.environ.get("FORGE_REFS_WORLD") and ref_call(state["slug"], argv):
            os.environ["FORGE_WORLD"] = os.environ["FORGE_REFS_WORLD"]
        elif issue_world(state["slug"], argv):
            os.environ["FORGE_WORLD"] = issue_world(state["slug"], argv)
        os.execv(forge, [forge, *argv])


if __name__ == "__main__":
    main()
