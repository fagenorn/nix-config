"""A fake provider world for the forge adapter suites (#124 D12, D22).

`ForgeWorld(test_case, tools=())` writes executable `gh`, `git` and `claude-bash-lifecycle-guard`
scripts, plus one more for each name in `tools`, into a temporary `bin/` and patches
`os.environ` until the test's cleanup: `PATH` is that `bin/` alone, `GITHUB_TOKEN` is a harness token, and `FORGE_WORLD` names the state
directory. Each script logs `{tool, argv, stdin, token_visible}` to `calls.jsonl` and answers
from `responses.json`, keyed by `json.dumps([tool, *argv])`. An unregistered call exits 64,
and a `gh` that sees a token variable exits 65, so a leaked credential fails loudly.

The standard responses are built from the shared spelling fixture, never from copied
literals, so the world and the guard suite cannot disagree about a provider spelling.

`invoke_ready(...)` registers the invoke happy path (D12, D23): `checkout` is a real temporary
directory the fake `git rev-parse --show-toplevel` names. A call whose argv carries
`--notes-file <path>` is keyed with that path replaced by `<NOTES>`; the real path is logged.

`merge_ready(...)` registers the `pr_merge` invoke path (issue 554 D6, D13): the protection
read, the head-branch auto-delete read, the pull request view, the base ref and the one
`gh pr merge`, each adjustable by a keyword. `FLOOR_PROTECTION` is the protection payload that
meets the release floor, and `verification_ready` registers it for its default checks.

`verification_ready(...)` registers the three `gh api` reads of `release_verification` (#128
D12). They stay outside the spelling fixture: the fixture pins the guard's rows, and these
reads are read-only paths the guard never adjudicates.

`merge_observation_ready(...)` registers the three reads of `release_verification.observe_merge`
(issue 554 D3): the open release pull requests, the default branch tip and the compare of that
tip against the candidate. The tip read spells the fixture's `pr_merge.base_ref` row, so it
agrees with `merge_ready` on the same `base_tip`.

`sync_ready(...)` registers the post-release sync path (issue 845) on the fixture's `sync` rows:
the containment compare of the merge commit against the integration branch, the sync branch's
ref and compare, the sync pull request listing, the local branch lookup and creation, the
branch push and the `gh pr create`. It needs `invoke_ready()` for the shared invoke steps and a
merged release pull request. `sync_pull(**overrides)` is one entry of that listing. The fake
guard admits whatever it is registered to; the real guard's verdict on the two sync mutation rows
is asserted per repository class by the guard suite, which reads the same rows.

`comment_store(slug, issue, comments, ...)` makes the fake `gh` serve one issue's comments from
shared state (issue 623): list, POST, PATCH and DELETE of that issue's comments act on one
`store.json` under an exclusive `flock`, and every other argv falls through to the registered
responses. An optional `schedule` forces the order of named store operations across concurrent
callers: an operation that matches a schedule entry beyond the cursor waits until the cursor
reaches it, and one that matches no entry at or past the cursor runs unscheduled. `stored()`
reads the comments now and `wait_cursor(n)` blocks until `n` entries have run. Given `labels`
(issue 630) the store also holds the issue's state, labels and created issues, posted comments
carry `author_association` `OWNER`, and the fake serves the GraphQL listing, label add and
remove, close, issue creation (labels, then optionally one final `-F milestone=<digits>`, stored as the created
entry's `milestone`, an int or None), the labelled issue listing and the closed issue listing (`issues?state=closed&per_page=100`), and the comment list and POST of a created issue
number (its `comments`, ids from the store's one counter, kept in that created entry; a seeded entry without a
`comments` member is left to the registered responses), and the GraphQL listing also returns each open created issue
labelled `needs-verification` with its comments; `fail_once` names operations
(`graphql`, `add_label`, `remove_label`, `close`, `create_issue`, `list_issues`, `post`, `edit`)
that each answer `HTTP 502` once and change nothing (a bare kind is matched first; `add_label:<label>` and
`remove_label:<label>` fail only that operation on that label, so the claim's own `in-progress` add is left
alone); a created issue can be closed by number
and keeps its `state`; with `body` given to `comment_store` the issue's own read (`repos/<slug>/issues/<n>`: number,
state, state_reason, body) is served too, so the state a close changed is read back; the GraphQL comment nodes carry `fullDatabaseId` (a BigInt, so a string) and no `databaseId`,
which is a 32-bit Int the forge cannot fill for today's comment ids. The GraphQL issue node carries `comments.totalCount` (every stored comment) and only the last 100
comment nodes, as the forge does for `comments(last: 100)`, and the issues object carries a `pageInfo` with no next page. `host_clock`
makes every host-clock read of the named modules return one instant, so a module that reads
the host clock instead of the server's fails its test.

`ref_store(slug, refs, node_id=..., schedule=(), cas_lies=0)` serves a repository's git refs
from shared state (issue 629, see REF_HANDLER): the single-ref read, the prefix listing
(`git/matching-refs`, never scheduled), the ref create (HTTP 422
when it exists), the repository node id and the `updateRefs` compare-and-swap, which applies
only from the observed oid. `cas_lies=n` makes the next n applied swaps answer failure, the
spike's observed lie. `refuse_to=[oid, ...]` makes every swap that would move a ref to one of
those oids answer failure with a reason (`REFUSED`), changing nothing, and `refuse_create=True` does so for every ref create; `refusal` replaces the reason (issue 1132). Schedule entries are the bare op names `get`, `create` and `cas`, with
the comment store's semantics. `refs()` reads the store, `set_ref(ref, sha)` moves a ref.
`changes=[{"ref": r, "after": n, "value": sha_or_None}]` scripts the store by read count: after the
n-th single-ref read of `r` it takes `sha`, and None deletes it, so a waiter sees a lock freed on a chosen poll.
`prefix=...` leaves the read of a ref outside that prefix to the registered responses, which is
how `land_lock_ready` serves the land lock beside a release's own branch and tag reads (issue 875).

Transport faults (issue 740): `outage(calls=None, stderr=NETWORK_DOWN)` makes the next `calls`
`gh` invocations (every one when `None`, none when `0`) exit 1 with `stderr` after being logged,
changing no store; `reset()` forgets it. `comment_store(..., lose_reply=[...])` (operations
`post`, `edit`, `delete`, `list`) and `ref_store(..., lose_reply=[...])` (`get`, `create`,
`cas`) make the next call of each named operation make its change, save the store and then exit 1
with `NETWORK_DOWN` and nothing on stdout, the reply lost on the way back; each entry is consumed once.

`answer(command, env=..., input=...)` answers one call of a fake tool in this process by running the
same script text, with the same log, store and response table, and returns a `CompletedProcess`;
`answer_in_process(*modules)` replaces each module's `subprocess` with a stand-in whose `run`
answers this world's tools that way until the test's cleanup, real `subprocess` for anything
else, `Popen` included. An in-process answer ignores `timeout`, so a registered `sleep` really
sleeps and a schedule entry that waits on another caller waits in this thread; tests whose
callers race keep real children.
"""
import contextlib
import errno
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import types
import unittest
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures/forge-adapter-spellings.json").read_text("utf-8"))
CANONICAL = FIXTURE["canonical"]
ROWS = {row["id"]: row for row in FIXTURE["rows"]}
SYNC = FIXTURE["sync"]["canonical"]
SYNC_ROWS = {row["id"]: row for row in FIXTURE["sync"]["rows"]}
SYNC_URL = f"https://github.com/{CANONICAL['slug']}/pull/{SYNC['pr']}"
TOOLS = ("gh", "git", "claude-bash-lifecycle-guard")
LAND_LOCK = "refs/agent-locks/land/{branch}"
CLASS_BRANCHES = {"elevenyellow/nodocom": "dev"}
FLOOR_PROTECTION = {
    "required_status_checks": {
        "strict": True, "contexts": ["Nix Eval", "Instruction Budget"],
        "checks": [{"context": "Nix Eval", "app_id": None},
                   {"context": "Instruction Budget", "app_id": None}]},
    "enforce_admins": {"enabled": True}}

NETWORK_DOWN = 'Post "https://api.github.com/graphql": dial tcp 20.250.119.72:443: connect: network is unreachable'

OUTAGE_HANDLER = f"LOST_REPLY = {NETWORK_DOWN!r}\n" + """\
if tool == "gh" and (state / "outage.json").exists():
    import fcntl
    with open(state / "outage.lock", "a") as outage_lock:
        fcntl.flock(outage_lock, fcntl.LOCK_EX)
        outage = json.loads((state / "outage.json").read_text("utf-8"))
        if outage["remaining"] != 0:
            if outage["remaining"] > 0:
                outage["remaining"] -= 1
            (state / "outage.json").write_text(json.dumps(outage), encoding="utf-8")
            sys.stderr.write(outage["stderr"] + "\\n")
            sys.exit(1)
"""

REF_HANDLER = """\
if tool == "gh" and (state / "refs.json").exists():
    import fcntl
    ZERO = "0" * 40
    LIE = ("Something went wrong while executing your query. "
           "This may be the result of a timeout, or it could be a GitHub bug.")

    def ref_op(store):
        global REFUSED
        REFUSED = store.get("refusal") or "Could not resolve to a Ref: the update to that object is not allowed"
        slug = store["slug"]
        one = "repos/" + slug + "/git/ref/"
        if len(argv) == 2 and argv[0] == "api" and argv[1].startswith(one):
            name = "refs/" + argv[1][len(one):]
            return ("get", name) if name.startswith(store.get("prefix", "")) else None
        many = "repos/" + slug + "/git/matching-refs/"
        if len(argv) == 2 and argv[0] == "api" and argv[1].startswith(many):
            return "list", "refs/" + argv[1][len(many):].split("?")[0]
        if (len(argv) == 8 and argv[:4] == ["api", "-X", "POST", "repos/" + slug + "/git/refs"]
                and argv[4] == "-f" and argv[5].startswith("ref=")
                and argv[6] == "-f" and argv[7].startswith("sha=")):
            return "create", (argv[5][4:], argv[7][4:])
        if argv == ["api", "repos/" + slug, "--jq", ".node_id"]:
            return "node", None
        if (len(argv) == 12 and argv[:2] == ["api", "graphql"] and argv[2] == "-f"
                and argv[3].startswith("query=") and "updateRefs(" in argv[3]
                and [argv[i] for i in (4, 6, 8, 10)] == ["-f"] * 4
                and [argv[i].split("=", 1)[0] for i in (5, 7, 9, 11)]
                == ["repositoryId", "name", "before", "after"]):
            return "cas", tuple(argv[i].split("=", 1)[1] for i in (5, 7, 9, 11))
        return None

    def save_refs(store):
        tmp = state / "refs.json.tmp"
        tmp.write_text(json.dumps(store), encoding="utf-8")
        os.replace(tmp, state / "refs.json")

    waiting_for = None
    deadline = time.monotonic() + 10
    while True:
        with open(state / "refs.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            store = json.loads((state / "refs.json").read_text("utf-8"))
            op = ref_op(store)
            if op is None:
                break
            kind, arg = op
            cursor = store["cursor"]
            matches = [i for i, entry in enumerate(store["schedule"]) if i >= cursor and entry == kind]
            if not matches or matches[0] == cursor:
                if matches:
                    store["cursor"] = cursor + 1
                refs = store["refs"]
                if kind == "node":
                    save_refs(store)
                    sys.stdout.write(store["node_id"] + "\\n")
                    sys.exit(0)
                lose = kind in store.get("lose_reply", [])
                if lose:
                    store["lose_reply"].remove(kind)

                def lost_reply():
                    save_refs(store)
                    sys.stderr.write(LOST_REPLY + "\\n")
                    sys.exit(1)

                if kind == "list":
                    save_refs(store)
                    sys.stdout.write(json.dumps([{"ref": name, "object": {"sha": refs[name], "type": "commit"}}
                                                 for name in sorted(refs) if name.startswith(arg)]))
                    sys.exit(0)
                if kind == "get":
                    seen = refs.get(arg)
                    reads = store.setdefault("reads", {})
                    reads[arg] = reads.get(arg, 0) + 1
                    for change in store.get("changes", []):  # after this read, the ref takes the value
                        if change["ref"] == arg and change["after"] == reads[arg]:
                            if change["value"] is None:
                                refs.pop(arg, None)
                            else:
                                refs[arg] = change["value"]
                    if lose:
                        lost_reply()
                    save_refs(store)
                    if seen is None:
                        sys.stderr.write("gh: Not Found (HTTP 404)\\n")
                        sys.exit(1)
                    sys.stdout.write(json.dumps({"ref": arg, "node_id": "REF_x",
                                                 "object": {"sha": seen, "type": "commit"}}))
                    sys.exit(0)
                if kind == "create":
                    name, sha = arg
                    if store.get("refuse_create"):  # a forge that refuses the creation, changing nothing
                        if lose:
                            lost_reply()
                        save_refs(store)
                        sys.stdout.write(json.dumps({"message": REFUSED, "status": "422"}))
                        sys.stderr.write("gh: " + REFUSED + " (HTTP 422)\\n")
                        sys.exit(1)
                    if name in refs:
                        if lose:
                            lost_reply()
                        save_refs(store)
                        sys.stdout.write(json.dumps({"message": "Reference already exists", "status": "422"}))
                        sys.stderr.write("gh: Reference already exists (HTTP 422)\\n")
                        sys.exit(1)
                    refs[name] = sha
                    if lose:
                        lost_reply()
                    save_refs(store)
                    sys.stdout.write(json.dumps({"ref": name, "object": {"sha": sha, "type": "commit"}}))
                    sys.exit(0)
                repo_id, name, before, after = arg
                if after in store.get("refuse_to", []):  # a forge that refuses the write, changing nothing
                    if lose:
                        lost_reply()
                    save_refs(store)
                    sys.stdout.write(json.dumps({"data": {"updateRefs": None}, "errors": [
                        {"type": "UNPROCESSABLE", "path": ["updateRefs"], "message": REFUSED}]}))
                    sys.stderr.write("gh: " + REFUSED + "\\n")
                    sys.exit(1)
                applied = repo_id == store["node_id"] and before == refs.get(name, ZERO)
                if applied:
                    if after == ZERO:
                        refs.pop(name, None)
                    else:
                        refs[name] = after
                lied = applied and store["cas_lies"] > 0
                if lied:
                    store["cas_lies"] -= 1
                if lose:
                    lost_reply()
                save_refs(store)
                if applied and not lied:
                    sys.stdout.write(json.dumps({"data": {"updateRefs": {"clientMutationId": None}}}))
                    sys.exit(0)
                sys.stdout.write(json.dumps({"data": {"updateRefs": None}, "errors": [
                    {"type": "UNPROCESSABLE", "path": ["updateRefs"], "message": LIE}]}))
                sys.stderr.write("gh: " + LIE + "\\n")
                sys.exit(1)
            waiting_for = matches[0]
        if time.monotonic() > deadline:
            sys.stderr.write("fake gh: schedule entry " + str(waiting_for) + " never reached\\n")
            sys.exit(66)
        time.sleep(0.01)
"""

STORE_HANDLER = """\
if tool == "gh" and (state / "store.json").exists():
    import fcntl
    from urllib.parse import unquote

    ISSUE_KINDS = ("graphql", "add_label", "remove_label", "close", "create_issue", "list_issues",
                   "child_list", "child_post", "list_closed", "get_issue")

    def st_created(store):
        return [made for made in store["issue_state"]["created"] if "comments" in made]

    def store_op(store):
        slug, issue = store["slug"], store["issue"]
        issue_url = "repos/" + slug + "/issues/" + str(issue)
        if "issue_state" in store:
            if "body" in store["issue_state"] and argv == ["api", issue_url]:
                return "get_issue", None, None
            if (len(argv) == 8 and argv[:3] == ["api", "graphql", "-f"] and argv[3].startswith("query=")
                    and argv[4] == "-f" and argv[5].startswith("owner=") and argv[6] == "-f"
                    and argv[7].startswith("name=") and argv[5][6:] + "/" + argv[7][5:] == slug):
                return "graphql", None, None
            if (len(argv) == 6 and argv[:4] == ["api", "-X", "POST", issue_url + "/labels"]
                    and argv[4] == "-f" and argv[5].startswith("labels[]=")):
                return "add_label", argv[5][len("labels[]="):], None
            if (len(argv) == 4 and argv[:3] == ["api", "-X", "DELETE"]
                    and argv[3].startswith(issue_url + "/labels/")):
                return "remove_label", unquote(argv[3][len(issue_url + "/labels/"):]), None
            prefix = "repos/" + slug + "/issues/"
            if (len(argv) == 8 and argv[:3] == ["api", "-X", "PATCH"] and argv[3].startswith(prefix)
                    and argv[3][len(prefix):].isdigit() and argv[4] == "-f"
                    and argv[5] == "state=closed" and argv[6] == "-f" and argv[7].startswith("state_reason=")):
                return "close", (int(argv[3][len(prefix):]), argv[7][len("state_reason="):]), None
            tail = argv[8:]
            milestone = None
            if len(tail) >= 2 and tail[-2] == "-F" and tail[-1].startswith("milestone=") and tail[-1][10:].isdigit():
                milestone, tail = int(tail[-1][len("milestone="):]), tail[:-2]
            if (len(argv) >= 8 and len(tail) % 2 == 0 and argv[:4] == ["api", "-X", "POST", "repos/" + slug + "/issues"]
                    and argv[4] == "-f" and argv[5].startswith("title=") and argv[6] == "-f"
                    and argv[7].startswith("body=")
                    and all(a == "-f" for a in tail[0::2]) and all(a.startswith("labels[]=") for a in tail[1::2])):
                return "create_issue", (argv[5][6:], argv[7][5:], [a[len("labels[]="):] for a in tail[1::2]],
                                        milestone), None
            if argv == ["api", "--paginate", "--slurp", "repos/" + slug + "/issues?state=closed&per_page=100"]:
                return "list_closed", None, None
            if (len(argv) == 4 and argv[:3] == ["api", "--paginate", "--slurp"]
                    and argv[3].startswith("repos/" + slug + "/issues?labels=")):
                query = argv[3].split("?labels=", 1)[1].split("&")
                return "list_issues", (unquote(query[0]), "state=open" in query[1:]), None
            for made in st_created(store):
                at = "repos/" + slug + "/issues/" + str(made["number"]) + "/comments"
                if argv == ["api", "--paginate", "--slurp", at + "?per_page=100"]:
                    return "child_list", made["number"], None
                if (len(argv) == 6 and argv[:4] == ["api", "-X", "POST", at] and argv[4] == "-f"
                        and argv[5].startswith("body=")):
                    return "child_post", made["number"], argv[5][5:]
        base = "repos/" + slug + "/issues/" + str(issue) + "/comments"
        one = "repos/" + slug + "/issues/comments/"
        body = argv[5][5:] if len(argv) == 6 and argv[4] == "-f" and argv[5].startswith("body=") else None
        if argv == ["api", "--paginate", "--slurp", base + "?per_page=100"]:
            return "list", None, None
        if body is not None and argv[:4] == ["api", "-X", "POST", base]:
            return "post", None, body
        if body is not None and argv[:3] == ["api", "-X", "PATCH"] and argv[3].startswith(one) and argv[3][len(one):].isdigit():
            return "patch", int(argv[3][len(one):]), body
        if len(argv) == 4 and argv[:3] == ["api", "-X", "DELETE"] and argv[3].startswith(one) and argv[3][len(one):].isdigit():
            return "delete", int(argv[3][len(one):]), None
        return None

    def entry_matches(entry, op):
        kind, target, body = op
        parts = entry.split(":", 1) if kind == "post" else entry.split(":", 2)
        if parts[0] != kind:
            return False
        if kind in ISSUE_KINDS or kind == "list":
            return len(parts) == 1
        if kind == "post":
            return len(parts) == 2 and parts[1] in body.split("\\n", 1)[0]
        if len(parts) < 2 or parts[1] != str(target):
            return False
        return len(parts) == 2 or (kind == "patch" and parts[2] in body.split("\\n", 1)[0])

    def save(store):
        tmp = state / "store.json.tmp"
        tmp.write_text(json.dumps(store), encoding="utf-8")
        os.replace(tmp, state / "store.json")

    def fail_404():
        sys.stderr.write("gh: Not Found (HTTP 404)\\n")
        sys.exit(1)

    def graphql_node(number, labels, comments):
        every = [{"fullDatabaseId": str(c["id"]), "authorAssociation": c.get("author_association", "OWNER"),
                  "body": c["body"], "createdAt": c["created_at"], "updatedAt": c["updated_at"]}
                 for c in sorted(comments, key=lambda c: c["id"])]
        return {"number": number, "labels": {"nodes": [{"name": n} for n in labels]},
                "comments": {"totalCount": len(every), "nodes": every[-100:]}}

    def issue_op(store, kind, target, body):
        st = store["issue_state"]
        out = None
        if kind == "graphql":
            nodes = []
            if st["state"] == "open" and "needs-verification" in st["labels"]:
                nodes = [graphql_node(store["issue"], st["labels"], store["comments"])]
            nodes += [graphql_node(c["number"], c["labels"], c.get("comments", [])) for c in st["created"]
                      if c["state"] == "open" and "needs-verification" in c["labels"]]
            out = {"data": {"repository": {"issues": {"pageInfo": {"hasNextPage": False, "endCursor": None},
                                                       "nodes": nodes}}}}
        elif kind == "get_issue":
            out = {"number": store["issue"], "state": st["state"], "state_reason": st["state_reason"],
                   "body": st["body"]}
        elif kind == "add_label":
            if target not in st["labels"]:
                st["labels"].append(target)
            out = [{"name": n} for n in st["labels"]]
        elif kind == "remove_label":
            if target not in st["labels"]:
                fail_404()
            st["labels"].remove(target)
            out = [{"name": n} for n in st["labels"]]
        elif kind == "close":
            number, reason = target
            if number == store["issue"]:
                st["state"], st["state_reason"] = "closed", reason
            else:
                made = [c for c in st["created"] if c["number"] == number]
                if not made:
                    fail_404()
                made[0]["state"], made[0]["state_reason"] = "closed", reason
            out = {"state": "closed"}
        elif kind == "create_issue":
            title, issue_body, labels, milestone = target
            number = st["next_issue"]
            st["next_issue"] += 1
            st["created"].append({"number": number, "title": title, "body": issue_body, "labels": labels,
                                  "milestone": milestone,
                                  "author_association": "OWNER", "updated_at": store["clock"],
                                  "state": "open", "state_reason": None, "comments": []})
            out = {"number": number}
        elif kind == "child_list":
            made = [c for c in st["created"] if c["number"] == target][0]
            out = [sorted(made["comments"], key=lambda c: c["id"])]
        elif kind == "child_post":
            made = [c for c in st["created"] if c["number"] == target][0]
            out = {"id": store["next_id"], "body": body, "author_association": "OWNER",
                   "created_at": store["clock"], "updated_at": store["clock"]}
            store["next_id"] += 1
            made["comments"].append(out)
        elif kind == "list_closed":
            out = [[c for c in st["created"] if c["state"] == "closed"]]
        elif target[1]:
            label = target[0]
            rows = [{"number": c["number"], "state": "open", "labels": [{"name": n} for n in c["labels"]]}
                    for c in st["created"] if c["state"] == "open" and label in c["labels"]]
            if st["state"] == "open" and label in st["labels"]:
                rows.append({"number": store["issue"], "state": "open",
                             "labels": [{"name": n} for n in st["labels"]]})
            out = [rows]
        else:
            out = [[c for c in st["created"] if target[0] in c["labels"]]]
        save(store)
        if out is not None:
            sys.stdout.write(json.dumps(out))
        sys.exit(0)

    waiting_for = None
    deadline = time.monotonic() + 10
    while True:
        with open(state / "store.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            store = json.loads((state / "store.json").read_text("utf-8"))
            op = store_op(store)
            if op is None:
                break
            kind, target, body = op
            cursor = store["cursor"]
            matches = [i for i, entry in enumerate(store["schedule"])
                       if i >= cursor and entry_matches(entry, op)]
            if not matches or matches[0] == cursor:
                if matches:
                    store["cursor"] = cursor + 1
                name = {"patch": "edit"}.get(kind, kind)
                fails = store.get("fail_once", [])
                hit = next((f for f in (name, name + ":" + str(target)) if f in fails), None)
                if hit is not None:
                    fails.remove(hit)
                    save(store)
                    sys.stderr.write("gh: Server Error (HTTP 502)\\n")
                    sys.exit(1)
                if kind in ISSUE_KINDS:
                    issue_op(store, kind, target, body)
                comments = store["comments"]
                found = [c for c in comments if c["id"] == target]
                if kind == "list":
                    # With the store's `default_association` (see `comment_store`) a comment that names none has it.
                    default = store.get("default_association")
                    out = [{**({} if default is None else {"author_association": default}), **c}
                           for c in sorted(comments, key=lambda c: c["id"])]
                elif kind == "post":
                    out = {"id": store["next_id"], "body": body, "created_at": store["clock"],
                           "updated_at": store["clock"]}
                    if "issue_state" in store:
                        out["author_association"] = "OWNER"
                    store["next_id"] += 1
                    comments.append(out)
                elif not found:
                    fail_404()
                elif kind == "patch":
                    found[0]["body"] = body
                    found[0]["updated_at"] = store["clock"]
                    out = found[0]
                else:
                    comments.remove(found[0])
                    out = None
                save(store)
                if name in store.get("lose_reply", []):
                    store["lose_reply"].remove(name)
                    save(store)
                    sys.stderr.write(LOST_REPLY + "\\n")
                    sys.exit(1)
                if kind == "list":
                    out = [out]
                if out is not None:
                    sys.stdout.write(json.dumps(out))
                sys.exit(0)
            waiting_for = matches[0]
        if time.monotonic() > deadline:
            sys.stderr.write("fake gh: schedule entry " + str(waiting_for) + " never reached\\n")
            sys.exit(66)
        time.sleep(0.01)
"""

SCRIPT = """#!{python}
import json, os, sys, time
from pathlib import Path

state = Path(os.environ["FORGE_WORLD"])
tool = Path(sys.argv[0]).name
argv = sys.argv[1:]
token = bool(os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN"))
stdin = sys.stdin.read() if tool == "claude-bash-lifecycle-guard" else ""
with open(state / "calls.jsonl", "a", encoding="utf-8") as log:
    log.write(json.dumps({{"tool": tool, "argv": argv, "stdin": stdin,
                          "token_visible": token}}) + "\\n")
if tool == "gh" and token:
    sys.stderr.write("gh: a token variable reached the child\\n")
    sys.exit(65)
# store handler
responses = json.loads((state / "responses.json").read_text("utf-8"))
keyed = list(argv)
if "--notes-file" in keyed:
    keyed[keyed.index("--notes-file") + 1] = "<NOTES>"
response = responses.get(json.dumps([tool, *keyed]))
if response is None:
    sys.stderr.write("fake " + tool + ": unregistered call\\n")
    sys.exit(64)
time.sleep(response["sleep"])
sys.stdout.write(response["stdout"])
sys.stderr.write(response["stderr"])
sys.exit(response["exit"])
"""


def _script_text() -> str:
    """The text of every fake tool file."""
    return SCRIPT.format(python=sys.executable).replace(
        "# store handler\n", OUTAGE_HANDLER + REF_HANDLER + STORE_HANDLER)


class _ToolExit(BaseException):
    def __init__(self, code) -> None:
        self.code = code


_COMPILED: list[types.CodeType] = []


def _tool_code() -> types.CodeType:
    """The script compiled once per process, without its `#!` line, reading `os` and `sys` from its namespace."""
    if not _COMPILED:
        text = _script_text().split("\n", 1)[1]
        if text.count("import json, os, sys, time\n") != 1:
            raise AssertionError("the fake tool script no longer has its one import line")
        text = text.replace("import json, os, sys, time\n", "import json, time\n")
        _COMPILED.append(compile(text, "<forge_world fake tool>", "exec"))
    return _COMPILED[0]


def _universal_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _find_tool(name: str, env: Mapping[str, str] | None) -> str:
    """Where a child started with `env` would find `name`: the search a real `subprocess.run` makes
    (`os.get_exec_path`, which falls back to the OS default path when `env` has no `PATH`)."""
    found = shutil.which(name, path=os.pathsep.join(os.get_exec_path(env)))
    if found is None:
        raise FileNotFoundError(errno.ENOENT, "No such file or directory", name)
    return found


class _InProcessSubprocess:
    """Stands in for a module's `subprocess`: this world's tools answer in process, all else is real."""

    def __init__(self, world: "ForgeWorld", also: tuple[Path, ...] = ()) -> None:
        self.world = world
        self.also = also

    def run(self, command, **kwargs):
        env = kwargs.get("env")
        found = _find_tool(command[0], env)
        if Path(found).parent not in (self.world.bin, *self.also):
            return subprocess.run(command, **kwargs)
        done = self.world.answer(command, env=env, input=kwargs.get("input"), also=self.also)
        if kwargs.get("check") and done.returncode:
            raise subprocess.CalledProcessError(done.returncode, command, done.stdout, done.stderr)
        return done

    def __getattr__(self, name: str):
        return getattr(subprocess, name)


class ForgeWorld:
    def __init__(self, test_case: unittest.TestCase, tools: tuple[str, ...] = ()) -> None:
        tmp = tempfile.TemporaryDirectory()
        test_case.addCleanup(tmp.cleanup)
        self._test_case = test_case
        root = Path(tmp.name).resolve()
        self.state, self.bin, self.checkout = root / "state", root / "bin", root / "checkout"
        self.state.mkdir()
        self.bin.mkdir()
        self.checkout.mkdir()
        for tool in TOOLS + tuple(tools):
            path = self.bin / tool
            path.write_text(_script_text(), encoding="utf-8")
            path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        patch = mock.patch.dict(os.environ, {"PATH": str(self.bin), "GITHUB_TOKEN": "harness-token",
                                             "FORGE_WORLD": str(self.state)})
        patch.start()
        test_case.addCleanup(patch.stop)
        self.reset()

    def env(self) -> dict[str, str]:
        """The child environment that reaches this world: its `bin/` as `PATH`, and its state."""
        return {"PATH": str(self.bin), "FORGE_WORLD": str(self.state)}

    def reset(self) -> None:
        """Forget every registered response and every logged call."""
        (self.state / "responses.json").write_text("{}", encoding="utf-8")
        (self.state / "calls.jsonl").write_text("", encoding="utf-8")
        for name in ("store.json", "store.lock", "refs.json", "refs.lock", "outage.json", "outage.lock"):
            (self.state / name).unlink(missing_ok=True)

    def outage(self, calls: int | None = None, stderr: str = NETWORK_DOWN) -> None:
        """Fail the next `calls` `gh` invocations (all when None, none when 0) with `stderr`."""
        (self.state / "outage.json").write_text(json.dumps(
            {"remaining": -1 if calls is None else calls, "stderr": stderr}), encoding="utf-8")

    def respond(self, tool: str, argv: list[str], *, exit: int = 0, stdout: str = "",
                stderr: str = "", sleep: float = 0) -> None:
        path = self.state / "responses.json"
        responses = json.loads(path.read_text("utf-8"))
        responses[json.dumps([tool, *argv])] = {
            "exit": exit, "stdout": stdout, "stderr": stderr, "sleep": sleep}
        path.write_text(json.dumps(responses), encoding="utf-8")

    def respond_json(self, tool: str, argv: list[str], value: object, **kwargs) -> None:
        self.respond(tool, argv, stdout=json.dumps(value), **kwargs)

    def not_found(self, tool: str, argv: list[str]) -> None:
        self.respond(tool, argv, exit=1, stderr="gh: Not Found (HTTP 404)")

    def forbidden(self, tool: str, argv: list[str]) -> None:
        self.respond(tool, argv, exit=1, stderr="gh: Forbidden (HTTP 403)")

    def comment_store(self, slug: str, issue: int, comments=(), *, next_id: int = 100,
                      clock: str = "2026-11-06T10:00:00Z", schedule=(), labels=None,
                      next_issue: int = 500, fail_once=(), created=(), lose_reply=(),
                      default_association: str | None = None, body: str | None = None) -> None:
        """Serve one issue's comments from shared state (see STORE_HANDLER); `labels` (a list)
        also gives the issue its state, labels and issue creation and listing, and `created`
        seeds the issues it already holds (dicts shaped like the ones the fake creates). With
        `default_association` the listing gives each comment that names no `author_association`
        that one, the posted ones included, so a trusted listing reads them; a comment that names
        its own keeps it. With `labels` and `body` the issue's own read is served too (see the module docstring)."""
        store = {"slug": slug, "issue": issue, "comments": list(comments), "next_id": next_id,
                 "clock": clock, "schedule": list(schedule), "cursor": 0, "fail_once": list(fail_once),
                 "lose_reply": list(lose_reply), "default_association": default_association}
        if labels is not None:
            store["issue_state"] = {"state": "open", "state_reason": None, "labels": list(labels),
                                    "created": [dict(c) for c in created], "next_issue": next_issue}
            if body is not None:
                store["issue_state"]["body"] = body
        (self.state / "store.json").write_text(json.dumps(store), encoding="utf-8")

    def append_comment(self, comment: dict) -> None:
        """Add a comment between two calls of the code under test (no `gh` child is running)."""
        path = self.state / "store.json"
        store = json.loads(path.read_text("utf-8"))
        store["comments"].append(comment)
        path.write_text(json.dumps(store), encoding="utf-8")

    def issue(self) -> dict:
        """The stored issue now: state, state reason, labels and the issues created."""
        store = json.loads((self.state / "store.json").read_text("utf-8"))["issue_state"]
        return {key: store[key] for key in ("state", "state_reason", "labels", "created")}

    def ref_store(self, slug: str, refs: dict[str, str] | None = None, *, node_id: str = "R_kgDOtest",
                  schedule=(), cas_lies: int = 0, lose_reply=(), prefix: str = "", refuse_to=(),
                  refuse_create: bool = False, refusal: str = "", changes=()) -> None:
        """Serve one repository's git refs from shared state (see REF_HANDLER); with `prefix`,
        a read of a ref outside it is left to the registered responses. `changes` (dicts `ref`,
        `after`, `value`) script the store: after the `after`-th read of `ref` it takes `value`,
        and None deletes it."""
        (self.state / "refs.json").write_text(json.dumps({
            "slug": slug, "refs": dict(refs or {}), "node_id": node_id, "prefix": prefix,
            "schedule": list(schedule), "cursor": 0, "cas_lies": cas_lies,
            "refuse_to": list(refuse_to), "refuse_create": refuse_create, "refusal": refusal,
            "lose_reply": list(lose_reply), "changes": [dict(c) for c in changes], "reads": {}}),
            encoding="utf-8")

    def refs(self) -> dict[str, str]:
        """The ref store's refs now: full name to sha."""
        with self._ref_lock():
            return json.loads((self.state / "refs.json").read_text("utf-8"))["refs"]

    def set_ref(self, ref: str, sha: str | None) -> None:
        """Move a ref between polls; None removes it."""
        with self._ref_lock():
            store = json.loads((self.state / "refs.json").read_text("utf-8"))
            if sha is None:
                store["refs"].pop(ref, None)
            else:
                store["refs"][ref] = sha
            tmp = self.state / "refs.json.tmp"
            tmp.write_text(json.dumps(store), encoding="utf-8")
            os.replace(tmp, self.state / "refs.json")

    @contextlib.contextmanager
    def _ref_lock(self):
        import fcntl
        with open(self.state / "refs.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def stored(self) -> list[dict]:
        """The store's comments now, ascending id."""
        store = json.loads((self.state / "store.json").read_text("utf-8"))
        return sorted(store["comments"], key=lambda c: c["id"])

    def wait_cursor(self, at_least: int, timeout: float = 10.0) -> None:
        """Block until `at_least` schedule entries have run; AssertionError after `timeout`."""
        deadline = time.monotonic() + timeout
        while True:
            store = json.loads((self.state / "store.json").read_text("utf-8"))
            if store["cursor"] >= at_least:
                return
            if time.monotonic() > deadline:
                raise AssertionError(f"schedule cursor stayed at {store['cursor']}, wanted {at_least}")
            time.sleep(0.01)

    def calls(self) -> list[dict]:
        text = (self.state / "calls.jsonl").read_text("utf-8")
        return [json.loads(line) for line in text.splitlines()]

    def argvs(self, tool: str) -> list[list[str]]:
        return [call["argv"] for call in self.calls() if call["tool"] == tool]

    def answer(self, command: list[str], *, env: Mapping[str, str] | None = None,
               input: str | None = None, also: Sequence[Path] = ()) -> subprocess.CompletedProcess:
        """Answer one call of a fake tool in this process, as `bin/<tool>` would as a child. `also` names
        further directories holding a copy of a tool (the caller's `gh` only directory) answered the same."""
        found = _find_tool(command[0], env)
        if Path(found).parent not in (self.bin, *also):
            raise ValueError(f"{found} is not a tool of this world")
        out, err = io.StringIO(), io.StringIO()

        def leave(code=0):
            raise _ToolExit(code)

        sys_stub = types.SimpleNamespace(argv=[found, *command[1:]], stdin=io.StringIO(input or ""),
                                         stdout=out, stderr=err, exit=leave)
        os_stub = types.SimpleNamespace(environ=dict(env if env is not None else os.environ),
                                        replace=os.replace)
        namespace = {"__name__": "__forge_world_tool__", "sys": sys_stub, "os": os_stub}
        code = 0
        try:
            exec(_tool_code(), namespace)
        except _ToolExit as left:
            code = left.code or 0
        return subprocess.CompletedProcess(command, code, _universal_newlines(out.getvalue()),
                                           _universal_newlines(err.getvalue()))

    def answer_in_process(self, *modules: types.ModuleType, also: Sequence[Path] = ()) -> None:
        """Make each module's `subprocess.run` answer this world's tools in process until cleanup.
        A tool found in a directory of `also` (a copy of a fake tool, as `gh_only` makes) is answered the
        same way as one found in `bin`."""
        for module in modules:
            standin = _InProcessSubprocess(self, tuple(Path(d) for d in also))
            patch = mock.patch.object(module, "subprocess", standin)
            patch.start()
            self._test_case.addCleanup(patch.stop)

    def canonical(self, slug: str = CANONICAL["slug"], **overrides: object) -> None:
        """Register the happy-path responses for the fixture's canonical values, with `slug`
        (and, for a repository class that has one, its branch) substituted. `overrides` name
        canonical values to replace: branch, tag, commit, tag_object, pr, base_tip,
        merge_commit."""
        values = {**CANONICAL, "slug": slug,
                  "branch": CLASS_BRANCHES.get(slug, CANONICAL["branch"]), **overrides}

        def argv(row_id: str) -> list[str]:
            swaps = [(CANONICAL["slug"], values["slug"]), (CANONICAL["tag"], values["tag"]),
                     (CANONICAL["tag_object"], values["tag_object"]),
                     (CANONICAL["merge_commit"], values["merge_commit"]),
                     ("/heads/" + CANONICAL["branch"], "/heads/" + values["branch"]),
                     ("/branches/" + CANONICAL["branch"] + "/", "/branches/" + values["branch"] + "/")]
            out = []
            for part in ROWS[row_id]["argv"][1:]:
                for old, new in swaps:
                    part = part.replace(old, new)
                out.append(str(values["pr"]) if part == str(CANONICAL["pr"]) else part)
            return out

        url = f"https://github.com/{values['slug']}"
        self.respond_json("gh", argv("tag.ref"),
                          {"object": {"type": "tag", "sha": values["tag_object"]}})
        self.respond_json("gh", argv("tag.object"),
                          {"object": {"type": "commit", "sha": values["commit"]}})
        self.respond_json("gh", argv("release.view"), {
            "tag_name": values["tag"], "draft": False, "html_url": f"{url}/releases/tag/{values['tag']}"})
        self.respond_json("gh", argv("pr_merge.view"), {
            "state": "MERGED", "baseRefName": values["branch"], "headRefName": "topic",
            "headRefOid": values["commit"], "mergeCommit": {"oid": values["merge_commit"]},
            "url": f"{url}/pull/{values['pr']}", "statusCheckRollup": []})
        self.respond_json("gh", argv("pr_merge.base_ref"), {"object": {"sha": values["base_tip"]}})
        self.respond_json("gh", argv("pr_merge.merge_commit"),
                          {"parents": [{"sha": values["base_tip"]}, {"sha": values["commit"]}]})
        self.respond_json("gh", argv("pr_merge.protection"), FLOOR_PROTECTION)

    def merge_ready(self, *, protection=FLOOR_PROTECTION, auto_delete="false", pr_state="OPEN",
                    pr_base=CANONICAL["branch"], pr_head=CANONICAL["commit"],
                    base_tip=CANONICAL["base_tip"], merge_exit=0, merge_stderr="",
                    merge_sleep=0.0) -> None:
        """Register the `pr_merge` invoke path on the fixture rows' argv (issue 554 D6, D13).

        `protection` is a payload dict, `404` or `403` for those statuses, `"fail"` for an
        HTTP 500, or `"timeout"` for the floor payload after a 6 s sleep. The merge answers
        with `merge_exit`, `merge_stderr` and `merge_sleep`.
        """

        def row(row_id: str) -> list[str]:
            return ROWS[row_id]["argv"][1:]

        if isinstance(protection, dict):
            self.respond_json("gh", row("pr_merge.protection"), protection)
        elif protection == 404:
            self.not_found("gh", row("pr_merge.protection"))
        elif protection == 403:
            self.forbidden("gh", row("pr_merge.protection"))
        elif protection == "fail":
            self.respond("gh", row("pr_merge.protection"), exit=1,
                         stderr="gh: Internal Server Error (HTTP 500)")
        elif protection == "timeout":
            self.respond_json("gh", row("pr_merge.protection"), FLOOR_PROTECTION, sleep=6)
        else:
            raise ValueError(f"unknown protection answer {protection!r}")
        self.respond("gh", row("pr_merge.head_auto_delete"), stdout=auto_delete + "\n")
        self.respond_json("gh", row("pr_merge.view"), {
            "state": pr_state, "baseRefName": pr_base, "headRefName": "dev", "headRefOid": pr_head,
            "mergeCommit": None, "url": f"https://github.com/{CANONICAL['slug']}/pull/{CANONICAL['pr']}",
            "statusCheckRollup": []})
        self.respond_json("gh", row("pr_merge.base_ref"), {"object": {"sha": base_tip}})
        self.respond("gh", row("pr_merge.merge"), exit=merge_exit, stderr=merge_stderr,
                     sleep=merge_sleep)

    def invoke_ready(self, slug: str = CANONICAL["slug"], *, origin: str | None = None,
                     full_name: str | None = None, push_urls: list[str] | None = None, tag_local: str | None = None,
                     tag_lookup_exit: int = 0, tag_create_exit: int = 0, compare: str = "ahead",
                     merged_compare: str = "identical", fetch_exit: int = 0,
                     guard_exit: int = 0, push_exit: int = 0, push_stderr: str = "",
                     push_sleep: float = 0, create_exit: int = 0,
                     create_stdout: str = f"https://github.com/{CANONICAL['slug']}/releases/tag/"
                                          f"{CANONICAL['tag']}\n",
                     create_stderr: str = "") -> None:
        """Register the invoke happy path, each step's answer adjustable by a keyword.

        `slug` changes only what `origin` is: the target repository stays the canonical one,
        which `invoke.repository` and `tag.compare` are keyed on. `origin` replaces the whole
        origin URL (and so the default push URL), host included. `tag_local` names the commit
        an existing annotated local tag peels to; by default no local tag exists.
        `merged_compare` answers the containment read of the release PR's merge commit and
        `fetch_exit` the `git fetch` that precedes tagging it (issue 554 D8); both are inert
        for a candidate without `merge`.
        """
        tag, commit = CANONICAL["tag"], CANONICAL["commit"]
        origin = origin or f"git@github.com:{slug}.git"
        self.respond("git", ["rev-parse", "--show-toplevel"], stdout=f"{self.checkout}\n")
        self.respond("git", ["remote", "get-url", "origin"], stdout=origin + "\n")
        self.respond("git", ["remote", "get-url", "--push", "--all", "origin"],
                     stdout="".join(url + "\n" for url in (push_urls or [origin])))
        self.respond("gh", ROWS["invoke.repository"]["argv"][1:],
                     stdout=(full_name or CANONICAL["slug"]) + "\n")
        self.respond("gh", ROWS["tag.compare"]["argv"][1:], stdout=compare + "\n")
        listing = ["for-each-ref", "--format=%(objecttype)", f"refs/tags/{tag}"]
        if tag_local is None:
            self.respond("git", listing, exit=tag_lookup_exit)
        else:
            self.respond("git", listing, stdout="tag\n", exit=tag_lookup_exit)
            self.respond("git", ["rev-parse", f"refs/tags/{tag}^{{commit}}"], stdout=tag_local + "\n")
        self.respond("gh", ROWS["tag.merged_compare"]["argv"][1:], stdout=merged_compare + "\n")
        self.respond("git", ["fetch", "--no-tags", "origin", f"refs/heads/{CANONICAL['branch']}"],
                     exit=fetch_exit)
        self.respond("git", ["tag", "-a", tag, commit, "-m", f"release: {tag}"], exit=tag_create_exit)
        self.respond("git", ["tag", "-a", tag, CANONICAL["merge_commit"], "-m", f"release: {tag}"],
                     exit=tag_create_exit)
        self.respond("claude-bash-lifecycle-guard", [], exit=guard_exit,
                     stderr="lifecycle guard: refused" if guard_exit else "")
        self.respond("git", ROWS["tag.push"]["argv"][1:], exit=push_exit, stderr=push_stderr,
                     sleep=push_sleep)
        create = [("<NOTES>" if part == CANONICAL["notes_path"] else part)
                  for part in ROWS["release.create"]["argv"][1:]]
        self.respond("gh", create, exit=create_exit, stdout=create_stdout, stderr=create_stderr)

    def sync_ready(self, *, contained="behind", branch_tip=None, branch_compare="ahead", prs=(),
                   local_branch=None, branch_exit=0, push_exit=0, push_stderr="",
                   create_exit=0, create_stdout=SYNC_URL + "\n", create_stderr="") -> None:
        """Register the post-release sync path on the fixture's `sync` rows (issue 845).

        `contained` answers the compare of the merge commit against the integration branch
        (`identical` or `ahead` is the no-op). `branch_tip` is the remote sync branch's tip, None
        for no such branch, and `branch_compare` the compare of the merge commit against it.
        `prs` is the sync pull request listing and `local_branch` the commit of an existing local
        sync branch. The push, the local branch creation and the `gh pr create` answer with their
        own keywords.
        """
        def row(row_id: str) -> list[str]:
            return SYNC_ROWS[row_id]["argv"][1:]

        branch = SYNC["branch"]
        self.respond_json("gh", row("sync.contained"), {"status": contained})
        if branch_tip is None:
            self.not_found("gh", row("sync_branch.ref"))
        else:
            self.respond_json("gh", row("sync_branch.ref"),
                              {"object": {"sha": branch_tip, "type": "commit"}})
        self.respond_json("gh", row("sync_branch.compare"), {"status": branch_compare})
        self.respond_json("gh", row("sync_pr.list"), list(prs))
        self.respond("git", ["for-each-ref", "--format=%(objectname)", f"refs/heads/{branch}"],
                     stdout=f"{local_branch}\n" if local_branch else "")
        self.respond("git", ["branch", "--no-track", branch, CANONICAL["merge_commit"]],
                     exit=branch_exit)
        self.respond("git", row("sync_branch.push"), exit=push_exit, stderr=push_stderr)
        self.respond("gh", row("sync_pr.create"), exit=create_exit, stdout=create_stdout,
                     stderr=create_stderr)

    def verification_ready(self, *, tip=CANONICAL["commit"], commit=CANONICAL["commit"],
                           checks=None, runs=None, total_count=None, protection_exit=0,
                           slug=CANONICAL["slug"], integration=CANONICAL["branch"],
                           default=CANONICAL["branch"], sleep=0.0):
        """Register release_verification's three reads (spec §3). Defaults: required
        `Nix Eval` and `Instruction Budget` (app_id null), one completed success run each."""
        checks = [{"context": "Nix Eval", "app_id": None},
                  {"context": "Instruction Budget", "app_id": None}] if checks is None else checks
        if runs is None:
            runs = [{"id": index + 1, "name": entry["context"], "status": "completed",
                     "conclusion": "success", "app": {"id": 15368}}
                    for index, entry in enumerate(checks)]
        self.respond_json("gh", ["api", f"repos/{slug}/git/ref/heads/{integration}"],
                          {"object": {"sha": tip, "type": "commit"}}, sleep=sleep)
        protection = ["api", f"repos/{slug}/branches/{default}/protection"]
        if protection_exit:
            self.respond("gh", protection, exit=protection_exit, stderr="gh: Not Found (HTTP 404)")
        else:
            self.respond_json("gh", protection, {
                "required_status_checks": {"strict": True, "contexts": [c["context"] for c in checks],
                                           "checks": checks},
                "enforce_admins": {"enabled": True}})
        self.respond_json("gh", ["api", f"repos/{slug}/commits/{commit}/check-runs?per_page=100"],
                          {"total_count": len(runs) if total_count is None else total_count,
                           "check_runs": runs})

    def merge_observation_ready(self, *, prs=None, base_tip=CANONICAL["base_tip"], compare="ahead",
                                slug=CANONICAL["slug"], integration="dev",
                                default=CANONICAL["branch"], commit=CANONICAL["commit"]):
        """Register observe_merge's three reads (issue 554 D3). By default one open pull request
        from `integration` is at `commit`, and the default branch is `compare` of `base_tip`."""
        if prs is None:
            prs = [{"number": CANONICAL["pr"], "head": {"sha": commit, "ref": integration}}]
        owner = slug.split("/")[0]
        self.respond_json("gh", ["api", f"repos/{slug}/pulls?state=open&base={default}"
                                        f"&head={owner}:{integration}&per_page=2"], prs)
        self.respond_json("gh", ["api", f"repos/{slug}/git/ref/heads/{default}"],
                          {"object": {"sha": base_tip, "type": "commit"}})
        self.respond_json("gh", ["api", f"repos/{slug}/compare/{base_tip}...{commit}"],
                          {"status": compare})

    def land_lock_ready(self, *, lock=CANONICAL["commit"], head=CANONICAL["commit"],
                        slug=CANONICAL["slug"], integration="dev",
                        default=CANONICAL["branch"]) -> None:
        """Serve the land lock of `integration` (issue 875): the lock ref at `lock` (None is
        free) and one open release pull request from `integration` at `head` into `default`."""
        self.ref_store(slug, {LAND_LOCK.format(branch=integration): lock} if lock else {},
                       prefix=LAND_LOCK.format(branch=""))
        repo = {"full_name": slug}
        self.respond_json("gh", ["api", f"repos/{slug}/commits/{head}/pulls?per_page=100"], [{
            "number": CANONICAL["pr"], "state": "open", "merged_at": None,
            "base": {"ref": default, "repo": repo},
            "head": {"ref": integration, "sha": head, "repo": repo}}])
        self.respond("gh", ["api", f"repos/{slug}", "--jq", ".default_branch"],
                     stdout=default + "\n")


def sync_pull(**overrides) -> dict:
    """One entry of the sync pull request listing: open, from the sync branch at the merge commit."""
    return {"number": SYNC["pr"], "state": "open", "merged_at": None, "html_url": SYNC_URL,
            "head": {"ref": SYNC["branch"], "sha": CANONICAL["merge_commit"]}, **overrides}


def checkout(root: Path, slug: str | None, *, remote: str = "origin", url: str | None = None) -> Path:
    """A plain checkout at `root`: a `.git/config` whose `remote` names `slug` on github.com."""
    (root / ".git").mkdir(parents=True)
    lines = ["[core]", "\tbare = false"]
    if slug is not None or url is not None:
        lines += [f'[remote "{remote}"]', f"\turl = {url or f'git@github.com:{slug}.git'}",
                  "\tfetch = +refs/heads/*:refs/remotes/origin/*"]
    (root / ".git" / "config").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return root


@contextlib.contextmanager
def host_clock(instant: datetime, *modules):
    """Make every host-clock read return `instant`: `time.time`, and `now`/`utcnow`/`today`
    on the `datetime` name of each module in `modules` (issue 623 D5)."""
    class WrongClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)

        @classmethod
        def utcnow(cls):
            return instant.astimezone(timezone.utc).replace(tzinfo=None)

        @classmethod
        def today(cls):
            return cls.now()

    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch("time.time", return_value=instant.timestamp()))
        for module in modules:
            stack.enter_context(mock.patch.object(module, "datetime", WrongClock))
        yield
