"""look-approval (issues 1138, 1139): post, read and judge the owner's approval of a look.

An issue whose body carries a look marker (`look_marker`) waits for the owner to look at the
pull request head before it merges. The owner's answer is a `look` marker comment on the issue.
Every call prints one JSON object on one stdout line with `command` (`look-approval`) and
`action`. Exit 0 success, 1 a refusal or a forge error, 2 usage.

    look-approval post --repo <owner/name> --issue <n> --pr <n> --head <sha> --answer <approved|changes> --message <id>
    look-approval post ... --answer <fix|changes> --message <id> --words-file <path|->
    look-approval status --repo <owner/name> --issue <n> --pr <n> --head <sha> [--merge-commit <sha>]
    look-approval tick --repo <owner/name> --issue <n> --pr <n> --head <sha> [--merge-commit <sha>]
    look-approval marked --repo <owner/name> --issue <n>
    look-approval carry --repo <owner/name> --issue <n> --pr <n> --from <sha> --head <sha> [--before <path>] [--after <path>] [--picture <path> ...]
    look-approval latest --repo <owner/name> --issue <n> --pr <n>
    look-approval keep --repo <owner/name> --issue <n> --pr <n> --head <sha>
    look-approval rematch --repo <owner/name> --issue <n> --pr <n> --head <sha> --run-dir <path>   (`--root-dir` is the same flag: the engine passes `run.root_dir` by that name)
    look-approval judge            (no options; reads stdin; no network)

1. `post` writes `look_marker.approval_body(...)` with `forge_markers.post`, then reads the issue's
   markers by trusted authors; `verdict` is `posted` (exit 0) when the new comment is among them,
   else `untrusted` (exit 1: the comment stays and never counts). Output keys: `repo`, `issue`,
   `pr`, `head`, `answer`, `message`, `verdict`, `comment_id`. The answer `fix` approves the head
   with one fix and takes `--words-file <path>` (the owner's words, UTF-8; `-` reads stdin), which
   goes into the comment as `look_marker.approval_body` renders it. The answer `changes` takes
   `--words-file` too (optional): its words go in as line 3 `The changes: <words>`, and a `changes`
   without the option is the two-line comment as before. `--words-file` with `approved`, `fix` without
   it, an unreadable file and words `approval_body` rejects are usage errors
   (exit 2) before any `gh` call. The output gains nothing.
2. `status` reads the issue body and comments and prints `verdict`: `unmarked` (the body carries no
   look marker), `approved` (the latest trusted live `look` marker naming this issue, pull request
   and head has `answer=approved`) or `needed`; a matching marker with no `answer` field approves
   nothing but, being the latest, still decides. Exit 0. Output keys: `repo`, `issue`, `pr`,
   `head`, `verdict`, `covers` (the criteria text), `answer` (the latest marker's, or null),
   `words` (`look_marker.answer_words` of that latest exact marker: the owner's words of a `fix` or
   `changes` answer; null for any other answer, for a `changes` answer with no words, for an
   `unmarked` issue whatever comment remains, for no exact marker and for a verdict resting on a kept
   approval), `comment_id` (the latest marker's, or null) and `kept_from`. An issue object with no `body` key
   is a forge error (`payload_invalid`, exit 1), never an unmarked issue.
   When the issue is marked and no trusted live look marker names the head, but
   `look_marker.carry_candidate` names an earlier approval, `status` reads `repos/<repo>/pulls/<pr>`
   once and asks `look_marker.settle` for the pinned base B, reading through `gh api` with a 404 as
   an absent read. `read_status(repo, issue, pr, head, merge_commit=None)` is the same reading, returned as
   the object `status` prints (`landing held` reads it in a marked delivery). For a pull request merged at `head` (`look_marker.merged_head`), B is the merge
   commit's first parent, read as `tick` reads it (`look_marker.merged_under_look`:
   `repos/<repo>/commits/<merge_commit_sha>`), never the base branch after the merge. Any other pull
   request keeps the base branch tip: its `base.ref` and `repos/<repo>/branches/<ref>`
   (`commit.sha`). When it holds the
   verdict is `approved` with the candidate's `answer` and `comment_id`, and `kept_from` is the
   candidate's head; otherwise it is `needed` with `answer` and `comment_id` null. `kept_from` is
   null when the verdict does not rest on a kept approval. A failed read, an unreadable field (no
   `base.ref`, a `commit.sha` that is not 40 lowercase hex) or a malformed successful answer
   (`look_marker.Unreadable`) is a forge error (`payload_invalid` for the last two), never `needed`.
   `--merge-commit <sha>` (40 lowercase hex, a usage error otherwise) names the landing commit when
   the caller resolved it, and replaces the pull request's `merge_commit_sha` in that read: a pull
   request merged indirectly has a null `merge_commit_sha`, which alone is `payload_invalid`. It
   changes nothing else.
3. `marked` reads the issue body only (no comment, nothing posted) and prints `verdict` `marked` or
   `unmarked`, `covers` (the criteria text) and `acs` (the `AC<n>` id of each acceptance criterion whose
   body line is a look marker that `tick` ticks (`look_marker.marker_lines`), `n` its 1-based place among the checkbox lines of the first
   `Acceptance criteria` section, the id a plan and a verify block give it; a plan that rewords the
   criterion is still named by its place). Two limits are stated, not handled: an issue whose
   checkboxes are reordered by hand while its delivery waits (an `AC<n>` id is a place, so it then
   names another checkbox), and fence layouts no generator writes (a fence opened on a list bullet
   and closed on an indented line), where the console's criteria parser and the marker reader may
   disagree. Exit 0, with the same `payload_invalid` rule as
   `status`: an issue object with no `body` key is a forge error. The delivery programs (issue
   1139) use it to decide whether a delivery stops at awaiting look. Output keys: `repo`, `issue`,
   `verdict`, `covers`, `acs`.
3a. `latest` reads the issue body and comments and names the approval a resume may carry
   from: the newest trusted live `look` marker naming this issue and pull request, whatever its head,
   when its answer is `approved` (`look_marker.latest_approval`). A
   marker for another pull request is never named. `verdict` is `unmarked` (the body carries no look
   marker), `approved` (that marker; adds `head` and `comment_id`), `none` (no such marker, or the
   newest one is a `changes`, `fix` or answerless marker, so a later changes answer outranks an earlier
   approval) or `error` (a `forge_api.ForgeError`, with `error` the code and `detail`, or `malformed`
   when that approval's head is not 40 lowercase hex; exit 1). Exit 0
   otherwise. Output keys: `command`, `action`, `repo`, `issue`, `pr`, `verdict`, then `head` and
   `comment_id` for `approved`. It writes nothing and reads no pull request or compare: carrying the
   approval is `carry`'s decision.
4. `judge` reads `{"pr": <positive int>, "head": <40 lowercase hex or null>, "issues":
   [{"number": <positive int>, "body": <string or null>, "comments": [<REST issue comment>, ...]}]}`
   from stdin and prints `verdict` `admit` (exit 0) with `marked` (the numbers of the marked issues
   it admitted, ascending, possibly none), or `refuse` (exit 1) with `issue` (the first marked
   issue lacking an approval) and `covers`, or `error` (exit 2) with `error` `usage` (not
   JSON, wrong types, a bool number, a missing key) or `payload_invalid` (a trusted comment
   `forge_markers.parse` rejects) and `detail`. It starts no subprocess, reads no environment and
   makes no network call: the merge guard runs it through its wrapper (see 8 for `carry`).
5. Trust (ADR-verification-004): only comments whose `author_association` is OWNER or MEMBER are
   read, in `post` and `status` as in `judge`.
6. Usage errors are found before any `gh` call: `repo` is `<owner>/<name>` of `[A-Za-z0-9_.-]`,
   numbers are positive decimals, `head`, `answer` and `message` are those of
   `look_marker.approval_fields` (`status` and `tick` check `head` only; `marked` takes `repo` and `issue` alone); output `verdict` `error`, `error`
   `usage`, `detail`, exit 2. A forge error in `post`, `status` or `marked` prints `verdict` `error`, `error`
   (the `ForgeError` code), `detail` and `repo`, `issue`, exit 1; nothing is retried.
7. `tick` ticks the box of the look marker once the owner's approved head has merged (issue 1186).
   It reads the issue body, and decides `verdict` in this order, each after the reads it needs:
   `unmarked` (exit 0: the body has no look marker; nothing else is read), `needed` (exit 1: the
   latest trusted live `look` marker naming this issue, pull request and head is not `approved`),
   `not_merged` (exit 1: `look_marker.merged_head` of `repos/<repo>/pulls/<pr>` is not `head`),
   `already` (exit 0: no unticked look-marker line remains) or `ticked` (exit 0: one PATCH of the
   issue body, `look_marker.tick_markers` of it, is written). A look-marker line inside a fence and
   every other criterion keep their boxes. That PATCH is the only write, made only for `ticked`.
   Output keys: `repo`, `issue`, `pr`, `head`, `verdict`, `covers` (the criteria text), `ticked`
   (the boxes this call ticked, 0 unless `ticked`) and `kept_from`. `head` is checked as in
   `status` before any `gh` call.
   When no marker names the head and there is no `look_marker.carry_candidate`, the verdict is
   `needed` with no pull read. With a candidate, the pull is read: `not_merged` when its merged
   head is not `head`; otherwise `look_marker.merged_under_look` decides, with the base B the merge
   commit's first parent, never the base branch after the merge. True goes on to `already` or
   `ticked` as an exact approval does, with `kept_from` the candidate's head; False is `needed`
   with no write. A failed read, or `look_marker.Unreadable` (`payload_invalid`), is a forge error
   (exit 1) with no write. `kept_from` is null when the verdict does not rest on a kept approval.
   `--merge-commit <sha>` is read as `status` reads it.
8. `judge` takes an optional key `carry: {"base": <40 lowercase hex>, "reads": {<path>: <JSON>}}`:
   any other shape (not an object, a missing or extra key, a base that is not 40 lowercase hex,
   `reads` not an object, a `reads` key for which `look_marker.read_path_ok(key, base)` is false)
   is `usage` (exit 2). The reads are the guard's: `judge` never reads the network or the
   environment. A refusal (exit 1) adds, after `covers` and each only when non-empty, `candidates`
   (`[{"issue", "head", "answer"}, ...]`, the carry candidates of the failing issues) and then
   `need` (the paths a further carry run must read). An admit is unchanged. A read path may also be
   `pulls/<n>` or `commits/<sha>` (`look_marker.read_path_ok`).
8a. `judge` takes an optional key `integration`, a non-empty string (any other value is `usage`): the
   branch the pull request being judged promotes into the default branch. An issue with no approval of
   that pull request then also passes by `look_marker.released_under_look`: one of its other pull requests
   merged into `integration` under an approval and the judged head holds the merge commit. The refusal
   names the `need` of that rule, with or without a `carry`, starting with `pulls/<n>`; the reads are the guard's.
9. `carry` records the carry line that lets the owner's approval of `--from` stand
   at `--head` when only merges of the integration branch came in. `--from` and `--head` are 40
   lowercase hex and different. Each `--before`, `--after` and `--picture` (a picture with no role)
   is a file read whole and every picture flag is optional (the ids are `look_marker.picture_id`, the
   digest `look_marker.picture_digest` over each id with its role, so a card whose before and after
   pictures swapped is another card); an unreadable file is a usage error (exit 2) before any `gh`
   call. The approval names the rule, `look_marker.carry_rule`: `pictures` when it carries a valid
   `pictures` field and pictures are given (the re-rendered pictures must be unchanged), `look-files` when it
   carries none, or carries one and none are given (issue 2800; the pull request's change to the look files must
   be unchanged, read from the look file set at the base). A `pictures` field that is not a digest names no rule.
   Output keys, in order: `command`, `action`, `repo`, `issue`, `pr`, `head`, `verdict`, `from` (the
   head of the latest approval, or null), `reason` (null unless `needed`), `rule` (`pictures`,
   `look-files` or null; null for `unmarked`, `approved`, `no-approval`, `source-differs` and
   `pictures-unreadable`), `pictures` (the digest of the given files, null when none were given)
   and `comment_id` (or null). `verdict`, decided in this order after the reads each needs:
   `unmarked` (exit 0: nothing else read), `approved` (0: a trusted live exact `approved` marker
   names `--head`; nothing posted), `needed` (0) with `reason` `no-approval` (no candidate or one
   that is not an `approved` answer), `source-differs` (the candidate's head is not `--from`: the
   command records only the interval the caller checked), `pictures-unreadable` (its `pictures`
   field is malformed; no pull request or compare is read), under the pictures rule
   `pictures-differ` (pictures were given and its digest is not theirs; no pull request or compare is
   read), then after one read of the pull request and of the compares, `not-merges`, then under the
   look-files rule `no-look-files` (the look file
   set is absent at the base) or `look-files-differ` (the change to the look files differs, or a
   merge brought a look file in, even one a later merge took out again), which for a pictured approval no
   picture was given for (issue 2800) is `pictures-missing` with `rule` `pictures`: only pictures can settle it; `moved` (exit 1: the pull request is not open or its head is
   not `--head`, decided right after the pictures checks); then `carried` (0) with the comment id of
   the carry line, an existing one posting nothing. A look file set `look_marker.read_look_files`
   rejects and a listing `look_marker.compare_files` rejects are `look_marker.Unreadable`. Each
   compare and the set file is read at most once per call. Otherwise one line is written with
   `forge_markers.write` (one post, at most one delete of its own comment) and read back through
   the trusted authors: the own comment present is `carried`, absent is `untrusted` (exit 1). The
   write contends only with lines `look_marker.carry_matches` admits for the rule, so a line naming
   both rules never wins it and the writer names the line the status reader accepts; a lost write
   names the smallest such trusted live line, and no such line is `untrusted`. A forge error is the
   `status` forge error, `look_marker.Unreadable` being `payload_invalid`. `carry` never posts a
   `look` marker.
   The command is a wrapper: `carry_result(repo, issue, pr, head, from_head, paths, digest)` is
   the in-process form, which returns the object `carry` prints (`carry` emits it and exits 1 for `moved` and
   `untrusted`, else 0), with `from_head` None meaning the head of `look_marker.carry_candidate`'s approval.
   A forge failure is raised as `forge_api.ForgeError`.
   No name rule carries an approval (issue 2673): there is no own-files or page-files carry, so a merge of
   the integration branch carries a pictured approval only through the pictures, by this verb with the pictures
   given (the digest line) or by `rematch` (the picture-match line), and each line names exact from and to
   heads. A pictured approval given no picture is carried by the look-files rule (issue 2800): `rule` is
   `look-files`, `moved` and `not-merges` are answered first, then (when the files differ) `pictures-missing` with
   `rule` `pictures`, else a
   look-files line is written or the existing one for these heads is reused (never the candidate's digest line,
   which only the pictures rule reuses; found by `look_marker.carry_line`, so a repeat posts nothing). The files
   judge it as `look_marker.kept` does, `look_files_unchanged` with `pictured`: no `PICTURE_TOOL_FILES` change and
   every merge clean over every file. With pictures given nothing changes (`pictures-differ`, the digest line).
   A `--own-files` flag is a usage error. An old own-files line already on an issue counts for nothing here
   and for no reader of an open head (`look_marker.kept`); only `look_marker.merged_under_look` still reads one
   of a merged pull request.
10. `keep` is the look procedure's step before a shoot (issue 2546): it takes no picture and writes nothing
   (issue 2673). It is one `status` read. Output keys, in order: `command`, `action`, `repo`, `issue`, `pr`, `head`,
   `verdict`, `reason`, `rule`, `comment_id`, `states` (issue 2707: `look_marker.read_look(body).states` of the
   body that `status` read, comma-joined in issue order, or "" when the issue has no look states line; present on
   every verdict). `verdict` is `approved` (status reads approved: the approval is exact, kept by a digest line,
   kept by the look-files rule across clean merges with no line and no picture (issue 2800), or kept across test-only
   commits (issue 2882); `comment_id` its marker), `needed` (`reason` `a shoot and rematch decide`; `rule` and
   `comment_id` null) or `unmarked`. Exit 0; a forge failure is the `status` forge error. A `needed` keep leads
   the procedure to shoot and rematch by digest; a host that cannot shoot gets `failed` or `none` from look-shoot,
   which leads to awaiting-look: it asks the owner.
11. `rematch` is the look procedure's step after a shoot (issue 2546). `--run-dir` is the run's directory, where
   `look-shoot` keeps `<run-dir>/look/<head>/`; its pictures are read through `look_shoot.shot_pictures(run_dir, head)`, and
   none, one empty or unreadable, or one that no longer hashes to the id `shoot` recorded (issue 2707), is a usage error before any `gh` call. Output keys, in order: those of `carry`
   (`command`, `action`, `repo`, `issue`, `pr`, `head`, `verdict`, `from`, `reason`, `rule`, `pictures`, `comment_id`;
   `pictures` the digest of the shot pictures, each with its role: `before` and `after` by kind, a `picture` with none),
   then `look` for `asked` and `needed`. `verdict`, decided in this order: `unmarked` (exit 0), `approved` (an exact
   approved marker names `--head`; nothing written), `asked` with `look` {`head`, `pictures`: [{`kind`, `path`, `id`}], and `before_ran` (`look_shoot.before_ran`)} (issue 2707) when there
   is no approval to match (no candidate, or one that is not `approved` or has no digest), `moved` (exit 1) and `needed`
   with `reason` `not-merges` (and `look`) as `carry` decides them, then `carried` (the digest is the approval's: a
   picture-match line from the approved head to `--head` is written or reused, `rule` `picture-match`, nothing
   posted for an existing one) or `asked` with `look.repeat` {`from` (the approved head), `why`, `changed`}, which
   writes nothing. `changed` is the first file of `A...H` that is in a look file set at the base or in
   `look_marker.PICTURE_TOOL_FILES` (`look_marker.picture_input_changed`), or null; `why` names it. Each picture of `look.pictures` whose bytes equal the same
   kind and position in `<run-dir>/look/<from>/` carries `unchanged: true`, but only when that folder's digest is
   the approval's; otherwise none carries it and `why` says the approved pictures are not kept to compare.
"""
import argparse
import json
import re
import sys
from collections.abc import Callable
from typing import Any, NoReturn

from agent_tools.claims import forge_markers
from agent_tools.delivery import look_marker as lm, look_shoot
from agent_tools.system import forge_api

COMMAND = "look-approval"
VERBS = ("post", "status", "tick", "marked", "carry", "latest", "judge", "keep", "rematch")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
NUMBER = re.compile(r"[0-9]+")
USAGE = 2


class UsageError(Exception):
    """The arguments or the stdin payload break the contract; carries the detail."""


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise UsageError(message)


def _repo(value: str) -> str:
    if not REPO.fullmatch(value):
        raise argparse.ArgumentTypeError(f"{value!r} is not <owner>/<name>")
    return value


def _number(value: str) -> int:
    if not (NUMBER.fullmatch(value) and value.isascii() and int(value) > 0):
        raise argparse.ArgumentTypeError(f"{value!r} is not a positive decimal number")
    return int(value)


def build_parser() -> argparse.ArgumentParser:
    parser = Parser(prog=COMMAND, description=__doc__)
    verbs = parser.add_subparsers(dest="action", required=True)
    for name in ("post", "status", "tick"):
        sub = verbs.add_parser(name)
        sub.add_argument("--repo", required=True, type=_repo)
        sub.add_argument("--issue", required=True, type=_number)
        sub.add_argument("--pr", required=True, type=_number)
        sub.add_argument("--head", required=True)
        if name != "post":
            sub.add_argument("--merge-commit", default=None)
        if name == "post":
            sub.add_argument("--answer", required=True)
            sub.add_argument("--message", required=True)
            sub.add_argument("--words-file", default=None)
    sub = verbs.add_parser("marked")
    sub.add_argument("--repo", required=True, type=_repo)
    sub.add_argument("--issue", required=True, type=_number)
    sub = verbs.add_parser("latest")
    sub.add_argument("--repo", required=True, type=_repo)
    sub.add_argument("--issue", required=True, type=_number)
    sub.add_argument("--pr", required=True, type=_number)
    sub = verbs.add_parser("carry")
    sub.add_argument("--repo", required=True, type=_repo)
    sub.add_argument("--issue", required=True, type=_number)
    sub.add_argument("--pr", required=True, type=_number)
    sub.add_argument("--head", required=True)
    sub.add_argument("--from", dest="from_head", required=True)
    for flag in ("--before", "--after", "--picture"):
        sub.add_argument(flag, action="append", default=[])
    sub = verbs.add_parser("keep")
    sub.add_argument("--repo", required=True, type=_repo)
    sub.add_argument("--issue", required=True, type=_number)
    sub.add_argument("--pr", required=True, type=_number)
    sub.add_argument("--head", required=True)
    sub = verbs.add_parser("rematch")
    sub.add_argument("--repo", required=True, type=_repo)
    sub.add_argument("--issue", required=True, type=_number)
    sub.add_argument("--pr", required=True, type=_number)
    sub.add_argument("--head", required=True)
    sub.add_argument("--run-dir", "--root-dir", dest="run_dir", required=True)  # `--root-dir`: the engine's `run.root_dir` input
    verbs.add_parser("judge")
    return parser


def emit(out: dict[str, Any]) -> None:
    print(json.dumps(out, sort_keys=False, separators=(",", ":")))


def usage_out(action: str | None, detail: str) -> int:
    emit({"command": COMMAND, "action": action, "verdict": "error", "error": "usage", "detail": detail})
    return USAGE


def forge_out(args: argparse.Namespace, error: forge_api.ForgeError) -> int:
    emit({"command": COMMAND, "action": args.action, "repo": args.repo, "issue": args.issue,
          "verdict": "error", "error": error.code, "detail": error.detail})
    return 1


def _words(args: argparse.Namespace) -> str | None:
    """The owner's words of `--words-file` (`-` is stdin); None without the option."""
    if args.words_file is None:
        return None
    if args.answer not in ("fix", "changes"):
        raise UsageError("--words-file goes with the answers fix and changes and no other")
    try:
        if args.words_file == "-":
            return sys.stdin.read()
        with open(args.words_file, encoding="utf-8") as handle:
            return handle.read()
    except (OSError, ValueError) as error:
        raise UsageError(f"the words file {args.words_file!r} is unreadable: {error}") from None


def post(args: argparse.Namespace) -> int:
    body = lm.approval_body(args.issue, args.pr, args.head, args.answer, args.message, args.words)
    comment_id = forge_markers.post(args.repo, args.issue, body)
    seen = forge_markers.list_markers(args.repo, args.issue, lm.TRUSTED)
    trusted = any(m.comment_id == comment_id for m in seen)
    emit({"command": COMMAND, "action": "post", "repo": args.repo, "issue": args.issue, "pr": args.pr,
          "head": args.head, "answer": args.answer, "message": args.message,
          "verdict": "posted" if trusted else "untrusted", "comment_id": comment_id})
    return 0 if trusted else 1


def _issue_body(args: argparse.Namespace) -> str | None:
    issue = forge_api.gh_json(["api", f"repos/{args.repo}/issues/{args.issue}"])
    if not isinstance(issue, dict) or "body" not in issue or not (
            issue["body"] is None or isinstance(issue["body"], str)):
        raise forge_api.ForgeError("payload_invalid", "issue body is missing or not a string or null")
    return issue["body"]


def marked(args: argparse.Namespace) -> int:
    body = _issue_body(args)
    look = lm.read_look(body)
    emit({"command": COMMAND, "action": "marked", "repo": args.repo, "issue": args.issue,
          "verdict": "marked" if look.marked else "unmarked", "covers": list(look.covers),
          "acs": lm.look_acs(body)})
    return 0


def latest(args: argparse.Namespace) -> int:
    """Name the approval a resume may carry from: the newest trusted live look marker, if approved."""
    body = _issue_body(args)
    out: dict[str, Any] = {"command": COMMAND, "action": "latest", "repo": args.repo, "issue": args.issue,
                           "pr": args.pr}
    if not lm.read_look(body).marked:
        emit({**out, "verdict": "unmarked"})
        return 0
    found = lm.latest_approval(forge_markers.list_comments(args.repo, args.issue), args.issue, args.pr)
    if found is None:
        emit({**out, "verdict": "none"})
    elif not lm.head_is_full(found):
        emit({**out, "verdict": "error", "error": "malformed",
              "detail": f"the newest recorded approval (comment {found.comment_id}) names a head that is not a full sha"})
        return 1
    else:
        emit({**out, "verdict": "approved", "head": found.fields["head"], "comment_id": found.comment_id})
    return 0


def _reader(repo: str) -> Callable[[str], Any]:
    """A carry read of `repos/<repo>/<path>`: the parsed JSON, None for a 404."""
    return lambda path: forge_api.gh_json(["api", f"repos/{repo}/{path}"], allow=(404,))


def _base_tip(args: argparse.Namespace, pull: Any) -> str:
    """The tip of the given pull request's base branch: the pinned base B of `status` for a pull not merged at the head."""
    base = pull.get("base") if isinstance(pull, dict) else None
    ref = base.get("ref") if isinstance(base, dict) else None
    if not isinstance(ref, str) or not ref:
        raise forge_api.ForgeError("payload_invalid", "the pull request has no base.ref")
    branch = forge_api.gh_json(["api", f"repos/{args.repo}/branches/{ref}"])
    commit = branch.get("commit") if isinstance(branch, dict) else None
    sha = commit.get("sha") if isinstance(commit, dict) else None
    if not (isinstance(sha, str) and lm.HEAD_PATTERN.fullmatch(sha)):
        raise forge_api.ForgeError("payload_invalid", "the base branch has no 40-hex commit.sha")
    return sha


def status(args: argparse.Namespace) -> int:
    emit(read_status(args.repo, args.issue, args.pr, args.head, args.merge_commit))
    return 0


def read_status(repo: str, issue: int, pr: int, head: str, merge_commit: str | None = None) -> dict[str, Any]:
    """The object `status` prints, computed and not printed; a forge failure is a `forge_api.ForgeError`."""
    return _read_status_and_look(repo, issue, pr, head, merge_commit)[0]


def _read_status_and_look(repo: str, issue: int, pr: int, head: str,
                          merge_commit: str | None = None) -> tuple[dict[str, Any], lm.Look]:
    """`read_status` with the `lm.Look` of the one issue body it read."""
    args = argparse.Namespace(repo=repo, issue=issue, pr=pr, head=head, merge_commit=merge_commit)
    body = _issue_body(args)
    comments = forge_markers.list_comments(args.repo, args.issue)
    look = lm.read_look(body)
    marker = lm.look_answer(comments, args.issue, args.pr, args.head)
    answer = marker.fields.get("answer") if marker else None
    words = lm.answer_words(marker) if look.marked else None
    comment_id = marker.comment_id if marker else None
    kept_from = None
    verdict = "unmarked" if not look.marked else "approved" if answer == "approved" else "needed"
    candidate = lm.carry_candidate(comments, args.issue, args.pr, args.head) if look.marked and marker is None else None
    if candidate is not None:
        pull = forge_api.gh_json(["api", f"repos/{args.repo}/pulls/{args.pr}"])
        try:
            if lm.merged_head(pull) == args.head:
                holds = lm.merged_under_look(comments, args.issue, args.pr, pull, _reader(args.repo), args.merge_commit)
            else:
                holds = lm.settle(candidate, args.head, _base_tip(args, pull), _reader(args.repo))
        except lm.Unreadable as error:
            raise forge_api.ForgeError("payload_invalid", str(error)) from None
        if holds:
            verdict, answer, comment_id, kept_from = "approved", candidate.answer, candidate.comment_id, candidate.head
    return {"command": COMMAND, "action": "status", "repo": args.repo, "issue": args.issue, "pr": args.pr,
            "head": args.head, "verdict": verdict, "covers": list(look.covers), "answer": answer,
            "words": words, "comment_id": comment_id, "kept_from": kept_from}, look


def tick(args: argparse.Namespace) -> int:
    body = _issue_body(args)
    look = lm.read_look(body)
    base = {"command": COMMAND, "action": "tick", "repo": args.repo, "issue": args.issue, "pr": args.pr,
            "head": args.head}
    covers = list(look.covers)

    kept_from: str | None = None

    def finish(verdict: str, code: int, ticked: int = 0) -> int:
        emit({**base, "verdict": verdict, "covers": covers, "ticked": ticked, "kept_from": kept_from})
        return code

    if not look.marked:
        return finish("unmarked", 0)
    comments = forge_markers.list_comments(args.repo, args.issue)
    marker = lm.look_answer(comments, args.issue, args.pr, args.head)
    if marker is not None:
        if marker.fields.get("answer") != "approved":
            return finish("needed", 1)
        pull = forge_api.gh_json(["api", f"repos/{args.repo}/pulls/{args.pr}"])
        if lm.merged_head(pull) != args.head:
            return finish("not_merged", 1)
    else:
        candidate = lm.carry_candidate(comments, args.issue, args.pr, args.head)
        if candidate is None:
            return finish("needed", 1)
        pull = forge_api.gh_json(["api", f"repos/{args.repo}/pulls/{args.pr}"])
        if lm.merged_head(pull) != args.head:
            return finish("not_merged", 1)
        try:
            holds = lm.merged_under_look(comments, args.issue, args.pr, pull, _reader(args.repo), args.merge_commit)
        except lm.Unreadable as error:
            raise forge_api.ForgeError("payload_invalid", str(error)) from None
        if not holds:
            return finish("needed", 1)
        kept_from = candidate.head
    new_body, changed = lm.tick_markers(body)
    if not changed:
        return finish("already", 0)
    forge_api.run_gh(["api", "-X", "PATCH", f"repos/{args.repo}/issues/{args.issue}", "-f", "body=" + new_body])
    return finish("ticked", 0, changed)


def _memo(read: Callable[[str], Any]) -> Callable[[str], Any]:
    """`read` that asks each path once and returns the first answer to every later ask."""
    seen: dict[str, Any] = {}

    def memoised(path: str) -> Any:
        if path not in seen:
            seen[path] = read(path)
        return seen[path]

    return memoised


def _seen(args: argparse.Namespace, base: str, read: Callable[[str], Any], contents: bool = False) -> lm.Carry:
    """The reads a carry already made, as `look_marker` takes them; `read` is memoised, so this reads nothing new."""
    paths = (lm.compare_path(base, args.from_head), lm.compare_path(args.from_head, args.head),
             lm.compare_path(base, args.head)) + ((lm.contents_path(base),) if contents else ())
    return lm.Carry(base, {p: read(p) for p in paths})


def carry(args: argparse.Namespace) -> int:
    """The `carry` command: emit what `carry_result` returns; `moved` and `untrusted` exit 1, every other verdict 0."""
    out = carry_result(args.repo, args.issue, args.pr, args.head, args.from_head, args.paths, args.digest)
    emit(out)
    return 1 if out["verdict"] in ("moved", "untrusted") else 0


def carry_result(repo: str, issue: int, pr: int, head: str, from_head: str | None,
                 paths: list[tuple[str | None, str]], digest: str | None = None) -> dict[str, Any]:
    """Record the carry line of `from_head`'s approval at `head` once only merges came in (issues 1566, 1597).

    Returns the object `carry` prints. `from_head` None is the head of `look_marker.carry_candidate`'s approval.
    `digest` is the digest of `paths` when they were read before any `gh` call (`_carry_usage`). A forge failure
    is a `forge_api.ForgeError`."""
    args = argparse.Namespace(repo=repo, issue=issue, pr=pr, head=head, from_head=from_head, paths=paths,
                              digest=digest)
    body = _issue_body(args)
    state: dict[str, Any] = {"from": None, "reason": None, "rule": None, "comment_id": None}

    def finish(verdict: str, **found: Any) -> dict[str, Any]:
        state.update(found)
        return {"command": COMMAND, "action": "carry", "repo": args.repo, "issue": args.issue, "pr": args.pr,
                "head": args.head, "verdict": verdict, "from": state["from"], "reason": state["reason"],
                "rule": state["rule"], "pictures": args.digest, "comment_id": state["comment_id"]}

    def needed(reason: str) -> dict[str, Any]:
        return finish("needed", reason=reason)

    if not lm.read_look(body).marked:
        return finish("unmarked")
    comments = forge_markers.list_comments(args.repo, args.issue)
    exact = lm.look_answer(comments, args.issue, args.pr, args.head)
    if exact is not None and exact.fields.get("answer") == "approved":
        return finish("approved")
    candidate = lm.carry_candidate(comments, args.issue, args.pr, args.head)
    if candidate is None or candidate.answer != "approved":
        return needed("no-approval")
    state["from"] = candidate.head
    if args.from_head is None:
        args.from_head = candidate.head
    if candidate.head != args.from_head:
        return needed("source-differs")
    rule = lm.carry_rule(comments, candidate)
    if rule is None:
        return needed("pictures-unreadable")
    if rule == lm.PICTURES_RULE and args.digest is None:
        # Issue 2800: a pictured approval given no pictures is carried by the look-files rule, as a pictureless one is.
        rule = lm.LOOK_FILES_RULE
    state["rule"] = rule
    if rule == lm.PICTURES_RULE and candidate.pictures != args.digest:
        return needed("pictures-differ")
    pull = forge_api.gh_json(["api", f"repos/{args.repo}/pulls/{args.pr}"])
    if not _open_at(pull, args.head):
        return finish("moved")
    read = _memo(_reader(args.repo))
    try:
        base = _base_tip(args, pull)
        if not lm.settle_merges(args.from_head, args.head, base, read):
            return needed("not-merges")
        if rule == lm.LOOK_FILES_RULE:
            pictured = candidate.pictures is not None
            if read(lm.contents_path(base)) is None:
                refused = "no-look-files"
            elif not lm.settle_look_files(args.from_head, args.head, base, read, pictured=pictured):
                refused = "look-files-differ"
            else:
                refused = None
            if refused is not None and pictured:
                # The files cannot keep a pictured approval no picture was given for: only pictures can settle it.
                return finish("needed", reason="pictures-missing", rule=lm.PICTURES_RULE)
            if refused is not None:
                return needed(refused)
    except lm.Unreadable as error:
        raise forge_api.ForgeError("payload_invalid", str(error)) from None
    # A pictured approval's own line is a digest or picture-match line, which only the pictures rule reuses; its
    # look-files line is found by its fields (issue 2800), so a repeat posts nothing.
    pictured_files = rule == lm.LOOK_FILES_RULE and candidate.pictures is not None
    existing = lm.carry_line(comments, args.issue, args.pr, args.from_head, args.head, None) if pictured_files \
        else candidate.line
    if existing is not None:
        return finish("carried", comment_id=existing)
    pictures = args.digest if rule == lm.PICTURES_RULE else None
    verdict, written = _record(args, pictures, None, lm.carry_sentence(args.pr, args.from_head, args.head, rule))
    return finish(verdict, comment_id=written)


def _record(args: argparse.Namespace, pictures: str | None, named: str | None, sentence: str) -> tuple[str, int | None]:
    """Write one carry line, or find the one that won; ("carried", its comment id) or ("untrusted", None)."""
    fields = lm.carry_fields(args.issue, args.pr, args.from_head, args.head, pictures, named)
    result = forge_markers.write(args.repo, args.issue, lm.CARRY_KIND, fields, sentence, match=fields,
                                 associations=lm.TRUSTED,
                                 accept=lambda m: lm.carry_matches(m.fields, args.issue, args.pr, args.from_head,
                                                                   args.head, pictures, named))
    if result.won:
        trusted = any(m.comment_id == result.own_id
                      for m in forge_markers.list_markers(args.repo, args.issue, lm.TRUSTED))
        return ("carried", result.own_id) if trusted else ("untrusted", None)
    if result.winner is None:
        return "untrusted", None
    return "carried", result.winner.comment_id


def keep(args: argparse.Namespace) -> int:
    """The `keep` command: emit what `keep_result` returns; always exit 0."""
    emit(keep_result(args.repo, args.issue, args.pr, args.head))
    return 0


def keep_result(repo: str, issue: int, pr: int, head: str) -> dict[str, Any]:
    """Whether the owner's approval stands at `head` as `status` reads it; nothing is written (issue 2673).

    `verdict` is `approved` (status reads approved: the approval is exact, a pictured one kept by a digest or
    picture-match line or, with no line, by the issue 1597 look-files rule over clean merges only (issue 2800), a
    pictureless one kept by the issue 1211 and 1597 file rules, or any one across test-only commits (issue 2882)),
    `needed` (`reason` says a shoot and rematch decide) or `unmarked`. `states` is the issue's look states,
    comma-joined, or "". A forge failure is a `forge_api.ForgeError`.
    """
    out: dict[str, Any] = {"command": COMMAND, "action": "keep", "repo": repo, "issue": issue, "pr": pr,
                           "head": head, "verdict": None, "reason": None, "rule": None, "comment_id": None,
                           "states": ""}
    read, look = _read_status_and_look(repo, issue, pr, head)
    out["states"] = ",".join(look.states)
    if read["verdict"] != "needed":
        return {**out, "verdict": read["verdict"], "comment_id": read["comment_id"]}
    return {**out, "verdict": "needed", "reason": "a shoot and rematch decide"}


def rematch(args: argparse.Namespace) -> int:
    """The `rematch` command: emit what `rematch_result` returns; `moved` exits 1, every other verdict 0."""
    out = rematch_result(args.repo, args.issue, args.pr, args.head, args.run_dir)
    emit(out)
    return 1 if out["verdict"] in ("moved", "untrusted") else 0


def _shot_digest(shot: list[dict]) -> str:
    """The digest of a listing's pictures from the ids `shot_pictures` verified: `before` and `after` keep their role."""
    return lm.picture_digest([(item["kind"] if item["kind"] != "picture" else None, item["id"]) for item in shot])


def rematch_result(repo: str, issue: int, pr: int, head: str, run_dir: str) -> dict[str, Any]:
    """Match the pictures `look-shoot` left for `head` against the owner's approval (issue 2546).

    Returns the object `rematch` prints. The pictures are the `look_shoot.shot_pictures(run_dir, head)` listing;
    none, or one that cannot be read, is a `UsageError` before any `gh` call. A forge failure is a `forge_api.ForgeError`.
    """
    try:
        shot = look_shoot.shot_pictures(run_dir, head)
    except look_shoot.Replaced as error:
        raise UsageError(f"a shot picture is not the one the shoot took: {error}") from None
    if not shot:
        raise UsageError(f"{run_dir!r} holds no shot pictures of {head}")
    if lm.picture_id(b"") in {item["id"] for item in shot}:
        raise UsageError("a shot picture is empty")
    digest = _shot_digest(shot)  # the ids `shot_pictures` verified: the files are not read a second time
    args = argparse.Namespace(repo=repo, issue=issue, pr=pr, head=head, from_head=None)
    body = _issue_body(args)
    state: dict[str, Any] = {"from": None, "reason": None, "rule": None, "comment_id": None, "look": None}

    def finish(verdict: str, **found: Any) -> dict[str, Any]:
        state.update(found)
        out = {"command": COMMAND, "action": "rematch", "repo": repo, "issue": issue, "pr": pr, "head": head,
               "verdict": verdict, "from": state["from"], "reason": state["reason"], "rule": state["rule"],
               "pictures": digest, "comment_id": state["comment_id"]}
        return out if state["look"] is None else {**out, "look": state["look"]}

    if not lm.read_look(body).marked:
        return finish("unmarked")
    comments = forge_markers.list_comments(repo, issue)
    exact = lm.look_answer(comments, issue, pr, head)
    if exact is not None and exact.fields.get("answer") == "approved":
        return finish("approved")
    look: dict[str, Any] = {"head": head, "pictures": shot, **look_shoot.before_ran(shot)}
    candidate = lm.carry_candidate(comments, issue, pr, head)
    if candidate is None or candidate.answer != "approved" or candidate.pictures is None:
        return finish("asked", look=look)
    args.from_head = state["from"] = candidate.head
    pull = forge_api.gh_json(["api", f"repos/{repo}/pulls/{pr}"])
    if not _open_at(pull, head):
        return finish("moved")
    read = _memo(_reader(repo))
    try:
        base = _base_tip(args, pull)
        if not lm.settle_merges(args.from_head, head, base, read):
            return finish("needed", reason="not-merges", look=look)
        if digest != candidate.pictures:
            contents = read(lm.contents_path(base))
            changed = lm.picture_input_changed(args.from_head, head, _seen(args, base, read, True)) \
                if contents is not None else None
            return finish("asked", look={**look, "repeat": _repeat(candidate, shot, changed, run_dir)})
    except lm.Unreadable as error:
        raise forge_api.ForgeError("payload_invalid", str(error)) from None
    state["rule"] = lm.PICTURE_MATCH_RULE
    existing = lm.carry_line(comments, issue, pr, args.from_head, head, digest, lm.PICTURE_MATCH_RULE)
    if existing is not None:
        return finish("carried", comment_id=existing)
    verdict, written = _record(args, digest, lm.PICTURE_MATCH_RULE,
                               lm.carry_sentence(pr, args.from_head, head, lm.PICTURE_MATCH_RULE))
    return finish(verdict, comment_id=written)


def _repeat(candidate: lm.Candidate, shot: list[dict], changed: str | None, run_dir: str) -> dict[str, Any]:
    """The `repeat` member of a look asked again: the approved head, why, and the file that changed.

    Marks `unchanged` each picture of `shot` whose id equals the same kind and position in the approved
    head's shot folder, when that folder's digest is the approval's; otherwise none is marked and `why` says so.
    """
    try:
        approved = look_shoot.shot_pictures(run_dir, candidate.head)
    except look_shoot.Replaced:
        approved = []
    kept = bool(approved) and _shot_digest(approved) == candidate.pictures
    why = (f"{changed} changed and the pictures re-shot at the new head differ" if changed
           else "the pictures re-shot at the new head differ")
    if kept:
        for index, item in enumerate(shot):
            if index < len(approved) and approved[index]["kind"] == item["kind"] and approved[index]["id"] == item["id"]:
                item["unchanged"] = True
    else:
        why += "; the approved pictures are not kept to compare, so every picture is shown"
    return {"from": candidate.head, "why": why, "changed": changed}


def _open_at(pull: Any, head: str) -> bool:
    """Whether a REST pull request read is open with its head at `head`."""
    tip = pull.get("head") if isinstance(pull, dict) else None
    return isinstance(pull, dict) and pull.get("state") == "open" and isinstance(tip, dict) and tip.get("sha") == head


def _int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _carry(value: Any) -> lm.Carry:
    if not isinstance(value, dict) or set(value) != {"base", "reads"}:
        raise UsageError("carry needs exactly the keys base and reads")
    base, served = value["base"], value["reads"]
    if not (isinstance(base, str) and lm.HEAD_PATTERN.fullmatch(base)):
        raise UsageError("carry base is not 40 lowercase hex")
    if not isinstance(served, dict):
        raise UsageError("carry reads is not an object")
    for path in served:
        if not lm.read_path_ok(path, base):
            raise UsageError(f"carry reads names a path outside the grammar: {path!r}")
    return lm.Carry(base, served)


def read_payload(text: str) -> tuple[int, str | None, list[lm.IssueFacts], lm.Carry | None, str | None]:
    try:
        data = json.loads(text)
    except ValueError:
        raise UsageError("stdin is not JSON") from None
    if not isinstance(data, dict) or not {"pr", "head", "issues"} <= set(data):
        raise UsageError("stdin needs the keys pr, head and issues")
    carry = _carry(data["carry"]) if "carry" in data else None
    integration = data.get("integration")
    if "integration" in data and not (isinstance(integration, str) and integration):
        raise UsageError("integration is not a non-empty string")
    pr, head, issues = data["pr"], data["head"], data["issues"]
    if not _int(pr):
        raise UsageError("pr is not a positive integer")
    if head is not None and not (isinstance(head, str) and lm.HEAD_PATTERN.fullmatch(head)):
        raise UsageError("head is not 40 lowercase hex or null")
    if not isinstance(issues, list):
        raise UsageError("issues is not an array")
    facts = []
    for item in issues:
        if (not isinstance(item, dict) or not {"number", "body", "comments"} <= set(item)
                or not _int(item["number"])
                or not (item["body"] is None or isinstance(item["body"], str))
                or not isinstance(item["comments"], list)
                or not all(isinstance(c, dict) for c in item["comments"])):
            raise UsageError("an issue needs a positive number, a string or null body and an array of comments")
        facts.append(lm.IssueFacts(item["number"], item["body"], tuple(item["comments"])))
    return pr, head, facts, carry, integration


def judge(stdin: str) -> int:
    base = {"command": COMMAND, "action": "judge"}
    try:
        pr, head, facts, carry, integration = read_payload(stdin)
    except UsageError as error:
        emit({**base, "verdict": "error", "error": "usage", "detail": str(error)})
        return USAGE
    try:
        verdict = lm.judge(pr, head, facts, carry, integration)
    except forge_api.ForgeError as error:
        emit({**base, "verdict": "error", "error": error.code, "detail": error.detail})
        return USAGE
    if verdict.admit:
        emit({**base, "verdict": "admit", "marked": list(verdict.marked)})
        return 0
    out: dict[str, Any] = {**base, "verdict": "refuse", "issue": verdict.issue, "covers": list(verdict.covers)}
    if verdict.candidates:
        out["candidates"] = [{"issue": c.issue, "head": c.head, "answer": c.answer} for c in verdict.candidates]
    if verdict.need:
        out["need"] = list(verdict.need)
    emit(out)
    return 1


def _carry_usage(args: argparse.Namespace) -> None:
    """The `carry` usage checks, before any `gh` call; stores the pictures' digest on `args`."""
    for name, value in (("head", args.head), ("from", args.from_head)):
        if not (isinstance(value, str) and lm.HEAD_PATTERN.fullmatch(value)):
            raise UsageError(f"{name} {value!r} is not 40 lowercase hex")
    if args.from_head == args.head:
        raise UsageError("from and head are the same sha")
    args.paths = [(role, path) for role, paths in (("before", args.before), ("after", args.after),
                                                    (None, args.picture)) for path in paths]
    ids: list[tuple[str | None, str]] = []
    for role, path in args.paths:
        try:
            with open(path, "rb") as handle:
                ids.append((role, lm.picture_id(handle.read())))
        except OSError as error:
            raise UsageError(f"the picture {path!r} is unreadable: {error}") from None
    args.digest = lm.picture_digest(ids) if ids else None


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        args = build_parser().parse_args(argv)
        if args.action == "judge":
            return judge(sys.stdin.read())
        if args.action == "post":
            args.words = _words(args)
            lm.approval_body(args.issue, args.pr, args.head, args.answer, args.message, args.words)
        elif args.action == "carry":
            _carry_usage(args)
        elif args.action in ("status", "tick", "keep", "rematch"):
            if not (isinstance(args.head, str) and lm.HEAD_PATTERN.fullmatch(args.head)):
                raise UsageError(f"head {args.head!r} is not 40 lowercase hex")
            if getattr(args, "merge_commit", None) is not None and not lm.HEAD_PATTERN.fullmatch(args.merge_commit):
                raise UsageError(f"merge commit {args.merge_commit!r} is not 40 lowercase hex")
    except (UsageError, ValueError) as error:
        return usage_out(argv[0] if argv and argv[0] in VERBS else None, str(error))
    try:
        return {"post": post, "status": status, "tick": tick, "marked": marked, "carry": carry,
                "latest": latest, "keep": keep, "rematch": rematch}[args.action](args)
    except UsageError as error:
        return usage_out(args.action, str(error))
    except forge_api.ForgeError as error:
        return forge_out(args, error)


if __name__ == "__main__":
    sys.exit(main())
