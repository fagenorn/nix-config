"""The look marker, the look approval and the merge judgment over them (issue 1138).

A look marker is an acceptance criterion written exactly as one line of an issue body:

    - [ ] [human] before merge: <what the owner looks at> — measured: <who judges, where>

The dash before `measured:` is U+2014 EM DASH with one space each side. The box may be
ticked (`[x]`, `[X]`); a ticked box stays marked. Each body line is stripped of trailing
spaces, tabs and `\\r`, then must match the form in full: a misspelt form, a leading space,
an ordinary `[human]` criterion or a hold in prose is not a marker.

Look states (issue 2707): a marker may carry one indented line directly under it, `  look states: <state>,
<state>`, naming the one or two page states the project's screenshot command shoots. A state is `[a-z0-9][a-z0-9-]*`,
so it is one safe argv word and one file-name part; the names are comma-separated (spaces around a comma are
allowed) and kept in issue order as `Look.states`. A body carries at most one such line. A line that is malformed gives
no states, and `states_refusals` names each bad line outside fences: a second states line, one not directly under a
marker line, one with no indent, an empty list, more than two states (a shoot takes at most 8 pictures: 2 states x 2
widths x before and after), a state named twice or a bad name. The line is neither a marker nor criterion-shaped, so `marker_lines`,
`near_misses` and `tick_markers` do not see it.

Fences: a line of at most three spaces then three or more backticks or tildes opens a fence
when none is open; while open, a line of at most three spaces, the same character at least as
many times as the opening run, and only spaces or tabs after it closes it. Lines inside a fence
and the fence lines never match; an unclosed fence runs to the end of the body.

The look approval is an issue comment whose first line is
`<!-- agent:look v1 issue=<issue> pr=<pr> head=<head> answer=<answer> message=<message> -->`
with `answer` one of `approved`, `changes` or `fix`, `head` the 40-hex head commit and `message` the
console message it came from (a `forge_markers.VALUE`). Line 2 is `The owner approved head
<head[:7]> of pull request <pr> after a look.`, or for `changes` `The owner asked for changes to
head <head[:7]> of pull request <pr>.` For `fix` line 2 is `The owner approved head <head[:7]> of
pull request <pr> with one fix.` and line 3 is `The fix: <the owner's words>`. A `changes` approval may
carry the owner's words the same way, as line 3 `The changes: <the owner's words>`; `answer_words` reads the
words of a `fix` or `changes` marker and nothing else, and an `approved` approval never carries words.

Trust and latest-wins: `look_answer` reads only comments whose `author_association` is in
`TRUSTED` (OWNER or MEMBER), filtered before parsing so an untrusted `end` marker ends nothing.
Among the live `look` markers naming the issue, the pull request and the head, the one with the
largest comment id is the answer, whatever fields it holds; a marker with no `answer` field is
a candidate that approves nothing.

`judge` walks the issues in ascending number. The first marked issue with no answer, whose
answer is not `approved`, or for which the head is unknown, yields `Verdict(False, number,
covers)`; otherwise `Verdict(True, marked=...)`, `marked` the numbers of the marked issues it
admitted, ascending. An unmarked issue needs nothing.

Near misses: a body line outside fences that is not a marker and, once its inline code spans
(backtick runs) are removed, is criterion-shaped is a near miss, a marker its author meant and
misspelt. Criterion-shaped is an optional list bullet (`-`, `*`, `+`) then one or more bracket
groups (`[ ]`, `[human]`, `[code]`); the line is a near miss when it matches `before[\\s_-]*merg`
(any case) and a bracket group is `[human]` (any case), or when the bracket groups are
immediately followed by `before[\\s_-]*merg`. Prose, a bullet that only talks about the
marker and text inside inline code are never near misses. `near_misses` returns them in body order with their 1-based
line numbers; `look-lint` prints them, and a body with any is refused even beside a valid marker.

The console reads a look-marker line with `marker_line`, and the lines `read_look` and `tick_markers` recognize with `marker_lines`. It names the pull requests an issue's
approvals mention with `look_prs` and asks `merged_under_look` whether a merged pull request's
head was merged under an approval, exact or kept; `merged_under_look` reads the head commit of
the merged REST pull request with `merged_head`. `tick_markers` returns a body with the box of every unticked
look-marker line outside fences changed from `- [ ]` to `- [x]` and the number it changed; every
other byte of the body, the rest of a changed line (trailing spaces, `\\r`) included, is kept, and
lines are split and joined on `\\n` alone.

Kept approvals (issue 1211). An approval of an earlier head A stays valid for the current head H of
the same pull request while no commit after A changes a look file. `.github/look-files.json`
(`{"version": 1, "sets": {<name>: [<glob>, ...]}}`, nothing else) names the look file sets, read at
the pinned base commit B. A set is covered when one of its globs matches a file name (or previous
name) of the compare `B...A`, the pull request's own change at the approved head; the look files
are the covered sets' globs. `glob_match` splits on `/`: `**` is zero or more whole segments, `*`
and `?` stay inside a segment, anything else is literal.
D3, the candidate: `carry_candidate` is the latest trusted live look marker of the issue and pull
request, whatever its head, only when no trusted live look marker names H and its answer is
`approved` or `fix` with a 40-hex head. A later `changes` withdraws the carry.
D4, `kept(candidate, head, carry)` judges from reads it is given (`Carry(base, reads)`) and names
the reads it lacks in `Kept.need`: round one is the set file at B and the compares `B...A`,
`A...H` and `B...H`; round two is one compare per commit the pull request added after A. A readable
refusal (a 404 read passed as None, `A...H` not `ahead`, no covered set) is `Kept(False)`; a
successful answer the rule cannot read raises `Unreadable`. There is no final-diff shortcut except one
(issue 2882): an `approved` candidate is kept, before any other rule and with no read beyond round one, when
`A...H` is `ahead` and lists only test files (the contract's declared test paths, `TEST_FILE_GLOBS`, none in `PICTURE_TOOL_FILES`)
and so does every commit after A: one commit that changed another file and a later one that reverted it keeps nothing here
(the compares of the one-parent commits are one more round of reads). A merge in the chain, or a read that says otherwise,
decides nothing here and the rules below judge. A `fix` answer never is kept by it. The
commits after A are walked first-parent from H to A and must be exactly the commits `B...H` has
and `B...A` lacks, at most `CHAIN_LIMIT`, and no second parent may be a pull request commit. A
one-parent commit is a look commit when its compare lists a look file. A merge is clean when, for
every look file f its four compares list, a renamed, copied or patchless f lists the same blob in `P1...c` as in
`P1...P2` and in `P2...c` as in `P2...P1`, and any other f has each side's added and removed lines equal the other side's change
(`P1...c` equals `P1...P2`, `P2...c` equals `P2...P1`; context lines and hunk bounds are ignored, since an independent edit moves them),
with no added line that both parents added and the merge adds again. An
`approved` candidate is kept at zero look commits, a `fix` at exactly one.
`settle` drives `kept` for at most `CARRY_RUNS` runs and `READ_LIMIT` reads through a `read`
callable (the parsed JSON, None for a 404, an exception for anything else), and
`merged_under_look` applies it to a merged pull request at its merge commit's first parent.
`judge` takes an optional `Carry`; a refusal lists the `candidates` and the `need` of undecided
issues, and an `Unreadable` read fails its issue with no need.

Carried approvals (issue 1566). An `approved` approval may carry a `pictures=<digest>` field, the
sha256 of the sorted, newline-joined console picture ids (`picture_id` is the sha256 of the
picture bytes, `picture_digest` folds the ids with their roles, `before` or `after`, so swapped
pictures are another card), and a trusted live `look-carry` line, written by
`look-approval carry`, may name it:
`<!-- agent:look-carry v1 issue=<issue> pr=<pr> from=<approved head> to=<head> pictures=<digest> -->`
then `Carried the owner's look approval of head <from[:7]> of pull request <pr> to head <to[:7]>:
only merges of the integration branch came in and the re-rendered pictures are unchanged.`
When overlapping writers leave several lines, `carry_line` names the smallest comment id, the one
`forge_markers.write` keeps. `carry_candidate` fills `pictures` only for an `approved` latest marker whose field is a 64-hex
digest, and `line` only when `carry_line` finds a trusted live line naming exactly the issue,
the pull request, the candidate head, the asked head and that digest. For such a candidate `kept`
asks `merges_only` first: it reads only `B...A`, `A...H` and `B...H` (never the set file), and keeps
the approval when `A...H` is `ahead` and every commit after A, walked first-parent from H, is a
merge with exactly two parents whose second parent is no pull request commit, at most
`CHAIN_LIMIT` of them. When it decides false and the set file was not yet read, `kept` names the
set file and the per-commit compares the issue 1211 rule wants in one batch, so the fallback
decides on the third run; `settle_merges` drives `merges_only` alone. A `fix` answer or an approval
without pictures is judged by the issue 1211 rule exactly as before. An approval with pictures and
no line is kept by the issue 1597 rule below, `look_files_unchanged`, and by nothing else but the test-only rule above
(issue 2800): not by the issue 1211 rule, so a non-merge commit after it keeps nothing unless it lists only test files, and not by a missing line, so
it needs no digest line and no picture. A clean merge of the integration branch that changes no look
file keeps it, and the pull request's own look-file diff must be the same at A and at H. Nothing shot
settles it, so it is judged more strictly than a pictureless one (`look_files_unchanged` with `pictured`):
`A...H` lists no file of `PICTURE_TOOL_FILES`, which a shoot's pictures are rendered by, and every merge is a
clean merge over every file (`_clean_merge` on the four compares of the merge), never a hand-resolved one.

Carried look files (issue 1597). An `approved` approval with no `pictures` field at all is carried by
a trusted live `look-carry` line that names the look-files rule instead of a digest:
`<!-- agent:look-carry v1 issue=<issue> pr=<pr> from=<approved head> to=<head> rule=look-files -->`
then `Carried the owner's look approval of head <from[:7]> of pull request <pr> to head <to[:7]>:
only merges of the integration branch came in and the pull request's change to the look files is
unchanged.` `carry_matches` is the one predicate that tells the two lines apart: a digest line holds
no `rule` field and a look-files line no `pictures` field, so a line naming both carries nothing.
A malformed `pictures` field is not an absent one and takes no look-files line. `look_files_unchanged`
reads the set file at B and the compares `B...A`, `A...H` and `B...H`, and keeps the approval when
`merges_only` holds, `A...H` lists no look file (the globs of every set, so a merge that brought one in
from the integration branch is refused, and so is a look file that one merge brought in and a later
merge took out again, because each merge is compared with its first parent), and the look-file diff
of `B...A` equals that of `B...H` (a renamed or copied look file compares by its previous name and
blob sha, and a look-file listing with no patch is not comparable). A set file or a
listing it cannot read raises `Unreadable`. When it decides false the issue 1211 rule runs as for a
pictures line; `settle_look_files` drives it alone. `carry_rule` names the rule a candidate's line
must carry, or None.

Own-files lines (issue 1566 onward) are history only. A `look-carry` line that names the own-files rule
(`rule=own-files`, no `pictures` field) once carried an approval across a merge that changed none of the
pull request's own files, and the page-files rule (issue 2546) did the same across a merge that changed no
page file. Nothing writes either line any more (issue 2673), and neither carries an approval of a pull request
that is not merged: `kept` ignores both, so `judge` (the guard's carry runs) and `settle` (`status`) refuse an
open head whose approval only such a line carries, including a line already written on an open pull request,
and the run shoots and rematches by digest instead. The only carry lines written are the picture-match line
(`rematch`) and the issue 1566 and 1597 lines (`carry`), each naming exact from and to heads.
`carry_candidate` still fills `Candidate.own_line` with the smallest trusted live own-files line naming exactly
the issue, the pull request, the candidate head and the asked head, for an `approved` latest marker with no
`pictures` field or a digest (never a `fix` answer or a malformed digest), and reads no page-files line.
Two readers keep an old own-files line, so history is not rewritten: `merged_under_look` (`status
--merge-commit`, `tick`) asks `own_files_untouched` of a merged pull request before `kept`, and
`released_under_look` reads the same rule for the merged pull requests it names. `own_files_untouched` keeps
the approval when `merges_only` holds, no name `A...H` lists (a renamed file counts both names) is a name
`B...A` lists, and every name `B...H` lists is a name `B...A` lists (a merge that itself edits a file neither
side touched adds it to the pull request's own change); it reads only the three compares `merges_only` reads,
and a listing it cannot read, a truncated one included, keeps nothing. `settle_own_files` drives it alone.

Carried picture-match. An `approved` approval with a `pictures` digest is also carried by a trusted live
line `<!-- agent:look-carry v1 issue=<issue> pr=<pr> from=<approved head> to=<head> pictures=<digest>
rule=picture-match -->` (fields in that order) whose digest is the approval's: the owner approved those
pictures and they re-rendered byte-identical. Readers keep it wherever they keep a digest line, so
`judge`, `settle` and `merged_under_look` need no further change; a line naming another rule with a
digest, or `rule=picture-match` with no digest or another one, carries nothing. The writer matches only
this named form (`carry_matches` with `PICTURE_MATCH_RULE`), and `look-approval rematch` writes it when the
shot pictures equal the approval's. `picture_input_changed` names the first file of `A...H` in a look file set
at the base or in `PICTURE_TOOL_FILES`, the inputs the pictures are rendered from, for the `changed` field of
a `rematch` that asks again.

Released approvals. A release pull request promotes the integration branch into the default branch, so
an issue it settles was approved on its own pull request, not on the release. `judge` given the
`integration` branch also passes a marked issue when `released_under_look` holds: one of the issue's other
pull requests (`look_prs`) merged into `integration` under an approval, as `merged_under_look` reads it at the
merge commit's first parent, and the judged head holds the merge commit (`compare/<merge commit>...<head>`
is `ahead` or `identical`). It reads through the carry's `reads`, naming what it lacks in `Kept.need`:
the pull request, then the merge commit with the containment compare, then the carry's compares. A pull
request merged indirectly (no `merge_commit_sha`), a `fix` answer and the look files rule (which reads the set
file at the merge commit's parent, a path the guard does not allow) hold nothing. A pull request merged under a
pictured approval carried by a digest or picture-match line holds when `merges_only` holds at the merge commit's
first parent (issue 2673: the carry the program writes now); an own-files line already on the issue keeps
`own_files_untouched`, so history is not rewritten.

This module reads no network of its own, runs no subprocess and reads no clock; `settle` and
`merged_under_look` read only through the `read` callable they are given.
"""
import base64
import binascii
import hashlib
import json
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from agent_tools.claims import forge_markers, issue_body
from agent_tools.delivery.rule_reader import FENCE_OPEN
from agent_tools.project_contract import resolve_project

KIND = "look"
CARRY_KIND = "look-carry"
PICTURES_RULE = "pictures"
LOOK_FILES_RULE = "look-files"
OWN_FILES_RULE = "own-files"
PICTURE_MATCH_RULE = "picture-match"
# Only the owner's own association counts as the owner: ADR-verification-004.
TRUSTED: tuple[str, ...] = ("OWNER", "MEMBER")
ANSWERS: tuple[str, ...] = ("approved", "changes", "fix")
CARRIED: tuple[str, ...] = ("approved", "fix")
ROLES: tuple[str, ...] = ("before", "after")
LOOK_FILES_PATH = ".github/look-files.json"
# The contract's `bindings.workflow.tests.paths` (`.agents/project.json`), which a test pins; a name matches as `resolve_project.any_path_matches` reads it.
TEST_FILE_GLOBS = ("tests/test_*.py", "home/common/agent-skills/tests/test_*.py",
                   "home/common/agent-skills/evals/tests/test-*.sh")
PICTURE_TOOL_FILES = ("tests/console_screenshots.py", "tests/console_screenshot_clock.py",
                      "tests/console_screenshot_actions.py", "tests/console_screenshot_coming_up.py",
                      "tests/console_screenshot_desk_rows.py",
                      "tests/console_land_queue.py", "tests/console_screenshot_controls.py",
                      "tests/console_screenshot_held_check.py", "tests/console_screenshot_card_parts.py",
                      "tests/console_screenshot_console_faults.py", "tests/console_screenshot_host_alerts.py",
                      "tests/console_screenshot_permissions.py", "tests/console_screenshot_repeat_look.py",
                      "tests/console_screenshot_run_lines.py", "tests/console_screenshot_stand_ins.py", "tests/console_test_support.py",
                      # Home's pictures (issue 2801) are drawn from `console_home_fixtures`, which builds its views from the page and view tests' own items:
                      "tests/accounts_sandbox.py", "tests/console_browser.py",
                      "tests/console_home_fixtures.py", "tests/forge_world.py", "tests/test_console_answer.py",
                      "tests/test_console_approve.py", "tests/test_console_briefs.py",
                      "tests/test_console_engine_runs.py",
                      "tests/test_console_inbox.py", "tests/test_console_messages.py",
                      "tests/test_console_page.py",
                      "tests/test_console_questions.py", "tests/test_console_register.py", "tests/test_console_reports.py",
                      "tests/test_console_sprint_engine.py",
                      "tests/test_console_sprints.py", "tests/test_console_stream.py", "tests/test_console_tracker.py",
                      "tests/test_console_view.py",
                      "tests/test_console_view_turns.py", "tests/test_console_work_sentence.py",
                      "tests/test_console_writes.py", "tests/test_forge_owner_action.py")
COMPARE_FILE_LIMIT = 300
CHAIN_LIMIT = 10
CARRY_RUNS = 3
READ_LIMIT = 48
FILE_STATUSES: tuple[str, ...] = ("added", "removed", "modified", "renamed", "copied", "changed", "unchanged")
FIX_WORDS_LIMIT = 2000
WORDS_PREFIX = {"fix": "The fix: ", "changes": "The changes: "}

LINE = re.compile(r"- \[[ xX]\] \[human\] before merge: (?P<what>\S.*?) — measured: (?P<measured>\S.*)")
HEAD_PATTERN = re.compile(r"[0-9a-f]{40}")
PICTURES_PATTERN = re.compile(r"[0-9a-f]{64}")
NEAR = re.compile(r"before[\s_-]*merg", re.IGNORECASE)
STATES_LINE = re.compile(r"(?P<indent>[ \t]*)look states:(?P<names>.*)")
STATE_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
STATES_LIMIT = 2
CODE_SPAN = re.compile(r"(`+).*?\1")
SHAPED = re.compile(r"\s*(?:[-*+]\s*)?(?P<groups>(?:\[[^\]]*\]\s*)+)")


@dataclass(frozen=True)
class LookCriterion:
    what: str
    measured: str


@dataclass(frozen=True)
class Look:
    criteria: tuple[LookCriterion, ...]
    states: tuple[str, ...] = ()

    @property
    def marked(self) -> bool:
        return bool(self.criteria)

    @property
    def covers(self) -> tuple[str, ...]:
        return tuple(criterion.what for criterion in self.criteria)


@dataclass(frozen=True)
class IssueFacts:
    number: int
    body: str | None
    comments: tuple[Mapping[str, Any], ...]


@dataclass(frozen=True)
class Verdict:
    admit: bool
    issue: int | None = None
    covers: tuple[str, ...] = ()
    marked: tuple[int, ...] = ()
    candidates: tuple["Candidate", ...] = ()
    need: tuple[str, ...] = ()


@dataclass(frozen=True)
class Candidate:
    issue: int
    head: str
    answer: str
    comment_id: int
    pictures: str | None = None
    line: int | None = None
    own_line: int | None = None
    matched: bool = False  # `line` is a picture-match line only: it holds only where `merges_only` does


@dataclass(frozen=True)
class Carry:
    base: str
    reads: Mapping[str, Any]


@dataclass(frozen=True)
class Kept:
    kept: bool
    need: tuple[str, ...] = ()


class Unreadable(Exception):
    """A successful forge answer the kept-approval rule cannot read."""


def body_lines(body: str | None) -> Iterator[tuple[int, str]]:
    """Each `(n, line)` of a body outside code fences, `n` 1-based, `line` with its end stripped."""
    fence: tuple[str, int] | None = None
    for n, raw in enumerate((body or "").split("\n"), 1):
        line = raw.rstrip()
        if fence is None:
            opened = FENCE_OPEN.match(line)
            if opened:
                fence = (opened.group(1)[0], len(opened.group(1)))
                continue
        else:
            char, size = fence
            if re.fullmatch(rf" {{0,3}}{re.escape(char)}{{{size},}}[ \t]*", line):
                fence = None
            continue
        yield n, line


def _states_lines(body: str | None) -> Iterator[tuple[int, str, str | None, tuple[str, ...]]]:
    """Each states line outside fences as `(n, line, problem, states)`: `problem` None and `states` set when it is good."""
    marker = -1
    seen = False
    for n, line in body_lines(body):
        matched = STATES_LINE.fullmatch(line)
        if matched is None:
            if LINE.fullmatch(line):
                marker = n
            continue
        names = [name.strip() for name in matched["names"].split(",")]
        problem: str | None = None
        if seen:
            problem = "a second look states line; a body carries one"
        elif marker != n - 1:
            problem = "the look states line is not directly under a before merge marker"
        elif not matched["indent"]:
            problem = "the look states line is not indented"
        elif names == [""]:
            problem = "the look states line has no names"
        elif not all(STATE_NAME.fullmatch(name) for name in names):
            problem = "a state name is not of the form [a-z0-9][a-z0-9-]* (comma-separated)"
        elif len(set(names)) != len(names):
            problem = "a state is named twice; a look names each state once"
        elif len(names) > STATES_LIMIT:
            problem = (f"{len(names)} states; a look names at most {STATES_LIMIT}, "
                       f"for a shoot takes at most 8 pictures (2 states x 2 widths x before and after)")
        seen = True
        yield n, line, problem, () if problem else tuple(names)


def read_look(body: str | None) -> Look:
    """The look criteria an issue body carries outside code fences, in body order, and its look states."""
    found: list[LookCriterion] = []
    for _, line in body_lines(body):
        matched = LINE.fullmatch(line)
        if matched:
            found.append(LookCriterion(matched["what"], matched["measured"]))
    states = next((names for _, _, _, names in _states_lines(body)), ())
    return Look(tuple(found), states)


@dataclass(frozen=True)
class StatesRefusal:
    line: int
    text: str
    detail: str


def states_refusals(body: str | None) -> tuple[StatesRefusal, ...]:
    """Each look states line outside fences that `read_look` does not read, with the reason, in body order."""
    return tuple(StatesRefusal(n, line, problem) for n, line, problem, _ in _states_lines(body) if problem)


@dataclass(frozen=True)
class NearMiss:
    line: int
    text: str


def _near(line: str) -> bool:
    text = CODE_SPAN.sub("", line)
    shaped = SHAPED.match(text)
    if shaped is None:
        return False
    return bool(NEAR.match(text, shaped.end())
                or (NEAR.search(text) and "[human]" in shaped["groups"].lower()))


def near_misses(body: str | None) -> tuple[NearMiss, ...]:
    """The criterion-shaped lines outside fences that read like a look marker but are not one."""
    return tuple(NearMiss(n, line) for n, line in body_lines(body)
                 if not LINE.fullmatch(line) and _near(line))


def _positive(name: str, value: Any) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} {value!r} is not a positive integer")


def picture_id(data: bytes) -> str:
    """The console's id of one picture: the sha256 of its bytes."""
    return hashlib.sha256(data).hexdigest()


def picture_digest(pictures: Iterable[str | tuple[str | None, str]]) -> str:
    """The digest of a card's pictures: sha256 of the sorted entries joined by newlines.

    An entry is a picture id, or a `(role, id)` pair with `role` `before`, `after` or None; the role is
    part of the entry (`before:<id>`), so two pictures that swap roles are another card. An entry
    with no role is the bare id.
    """
    entries = []
    for item in pictures:
        role, ident = (None, item) if isinstance(item, str) else item
        if not isinstance(ident, str) or not PICTURES_PATTERN.fullmatch(ident) or role not in (None, *ROLES):
            raise ValueError("a picture digest needs 64-hex picture ids, each with no role, before or after")
        entries.append(ident if role is None else f"{role}:{ident}")
    if not entries:
        raise ValueError("a picture digest needs one or more picture ids")
    return hashlib.sha256("\n".join(sorted(entries)).encode("ascii")).hexdigest()


def _digest(value: Any) -> str:
    if not isinstance(value, str) or not PICTURES_PATTERN.fullmatch(value):
        raise ValueError(f"pictures {value!r} is not 64 lowercase hex")
    return value


def approval_fields(issue: int, pr: int, head: str, answer: str, message: str,
                    pictures: str | None = None) -> dict[str, str]:
    """The marker fields of a look approval, in marker order; ValueError outside the grammar."""
    _positive("issue", issue)
    _positive("pr", pr)
    if not isinstance(head, str) or not HEAD_PATTERN.fullmatch(head):
        raise ValueError(f"head {head!r} is not 40 lowercase hex")
    if answer not in ANSWERS:
        raise ValueError(f"answer {answer!r} is not one of {ANSWERS}")
    if not isinstance(message, str) or not re.fullmatch(forge_markers.VALUE, message):
        raise ValueError(f"message {message!r} is outside the marker value grammar")
    fields = {"issue": str(issue), "pr": str(pr), "head": head, "answer": answer, "message": message}
    if pictures is not None:
        if answer != "approved":
            raise ValueError("pictures go with the answer approved and no other")
        fields["pictures"] = _digest(pictures)
    return fields


def approval_body(issue: int, pr: int, head: str, answer: str, message: str,
                  words: str | None = None, pictures: str | None = None) -> str:
    """The comment body of a look approval; `words` is the owner's: required with `fix`, optional with `changes`."""
    fields = approval_fields(issue, pr, head, answer, message, pictures)
    if words is not None and answer == "approved":
        raise ValueError("words go with the answers fix and changes")
    if answer == "fix" and words is None:
        raise ValueError("words go with the answer fix and no other")
    extra = ""
    if words is not None:
        stripped = words.strip()
        if not stripped or len(stripped) > FIX_WORDS_LIMIT:
            raise ValueError(f"the words are empty or longer than {FIX_WORDS_LIMIT} characters")
        extra = f"{WORDS_PREFIX[answer]}{stripped}"
    if answer == "fix":
        sentence = f"The owner approved head {head[:7]} of pull request {pr} with one fix."
    elif answer == "approved":
        sentence = f"The owner approved head {head[:7]} of pull request {pr} after a look."
    else:
        sentence = f"The owner asked for changes to head {head[:7]} of pull request {pr}."
    return forge_markers.render(KIND, fields, sentence, extra)


def answer_words(marker: forge_markers.Marker | None) -> str | None:
    """The owner's words of a `fix` or `changes` marker: line 3 on, after its prefix, stripped; else None."""
    prefix = WORDS_PREFIX.get(marker.fields.get("answer", "")) if marker is not None else None
    if marker is None or prefix is None:
        return None
    lines = marker.body.split("\n", 2)
    if len(lines) < 3 or not lines[2].startswith(prefix):
        return None
    return lines[2][len(prefix):].strip() or None


def look_answer(comments: Iterable[Mapping[str, Any]], issue: int, pr: int,
                head: str) -> forge_markers.Marker | None:
    """The latest live look marker of this issue, pull request and head by a trusted author."""
    parsed = [forge_markers.parse(c) for c in comments if c.get("author_association") in TRUSTED]
    markers = [m for m in parsed if m is not None]
    wanted = {"issue": str(issue), "pr": str(pr), "head": head}
    matching = [m for m in markers
                if m.kind == KIND and forge_markers.is_live(m, markers)
                and all(m.fields.get(key) == value for key, value in wanted.items())]
    return max(matching, key=lambda m: m.comment_id, default=None)


def carry_fields(issue: int, pr: int, approved_head: str, head: str, pictures: str | None,
                 rule: str | None = None) -> dict[str, str]:
    """The fields of a look-carry line, in marker order; ValueError outside the grammar.

    A digest names the pictures rule, None the look-files rule; `rule` of `OWN_FILES_RULE` takes no
    digest and `PICTURE_MATCH_RULE` requires one, the line naming both.
    """
    _positive("issue", issue)
    _positive("pr", pr)
    for name, value in (("approved head", approved_head), ("head", head)):
        if not isinstance(value, str) or not HEAD_PATTERN.fullmatch(value):
            raise ValueError(f"{name} {value!r} is not 40 lowercase hex")
    if approved_head == head:
        raise ValueError("a carry names two different heads")
    fields = {"issue": str(issue), "pr": str(pr), "from": approved_head, "to": head}
    if rule == OWN_FILES_RULE:
        if pictures is not None:
            raise ValueError("the own-files rule carries no pictures")
        return {**fields, "rule": OWN_FILES_RULE}
    if rule == PICTURE_MATCH_RULE:
        return {**fields, "pictures": _digest(pictures), "rule": PICTURE_MATCH_RULE}
    if pictures is None:
        return {**fields, "rule": LOOK_FILES_RULE}
    return {**fields, "pictures": _digest(pictures)}


def carry_sentence(pr: int, approved_head: str, head: str, rule: str = PICTURES_RULE) -> str:
    """The sentence of a look-carry line."""
    rules = (PICTURES_RULE, LOOK_FILES_RULE, OWN_FILES_RULE, PICTURE_MATCH_RULE)
    if rule not in rules:
        raise ValueError(f"rule {rule!r} is not one of {rules}")
    what = {PICTURES_RULE: "the re-rendered pictures are unchanged",
            LOOK_FILES_RULE: "the pull request's change to the look files is unchanged",
            OWN_FILES_RULE: "they changed none of the pull request's own files",
            PICTURE_MATCH_RULE: "every picture the owner approved re-rendered byte-identical (the picture-match rule)"}[rule]
    return (f"Carried the owner's look approval of head {approved_head[:7]} of pull request {pr} "
            f"to head {head[:7]}: only merges of the integration branch came in and {what}.")


def carry_body(issue: int, pr: int, approved_head: str, head: str, pictures: str | None,
               rule: str | None = None) -> str:
    """The comment body of a look-carry line."""
    fields = carry_fields(issue, pr, approved_head, head, pictures, rule)
    if rule not in (OWN_FILES_RULE, PICTURE_MATCH_RULE):
        rule = PICTURES_RULE if pictures is not None else LOOK_FILES_RULE
    return forge_markers.render(CARRY_KIND, fields, carry_sentence(pr, approved_head, head, rule))


def carry_matches(fields: Mapping[str, str], issue: int, pr: int, approved_head: str, head: str,
                  pictures: str | None, rule: str | None = None) -> bool:
    """Whether a carry line's fields name exactly these and exactly one rule.

    A digest names the pictures rule and the line holds no `rule` field, or `rule=picture-match`
    when `rule` is None (the reader); None names the look-files rule and the line holds no `pictures`
    field; `rule` of `OWN_FILES_RULE` names the own-files rule, a line with `rule=own-files` and no
    `pictures` field (a line already on an issue, read as history); `rule` of `PICTURE_MATCH_RULE` names the strict picture-match form, a line
    holding this digest and `rule=picture-match` (the writer's contention); `PICTURES_RULE` names
    the strict digest-only form. The reader and the writer's contention share it.
    """
    wanted = {"issue": str(issue), "pr": str(pr), "from": approved_head, "to": head}
    if any(fields.get(key) != value for key, value in wanted.items()):
        return False
    if rule == OWN_FILES_RULE:
        return fields.get("rule") == OWN_FILES_RULE and "pictures" not in fields
    if rule == PICTURES_RULE:
        return fields.get("pictures") == pictures and "rule" not in fields
    if rule == PICTURE_MATCH_RULE:
        return fields.get("pictures") == pictures and fields.get("rule") == PICTURE_MATCH_RULE
    if pictures is not None:
        return fields.get("pictures") == pictures and fields.get("rule") in (None, PICTURE_MATCH_RULE)
    return fields.get("rule") == LOOK_FILES_RULE and "pictures" not in fields


def carry_line(comments: Iterable[Mapping[str, Any]], issue: int, pr: int, approved_head: str,
               head: str, pictures: str | None, rule: str | None = None) -> int | None:
    """The comment id of the smallest trusted live carry line naming exactly these, else None.

    The smallest id is the winner `forge_markers.write` elects among overlapping writers, so a read
    and a write name the same line.
    """
    parsed = [forge_markers.parse(c) for c in comments if c.get("author_association") in TRUSTED]
    markers = [m for m in parsed if m is not None]
    matching = [m.comment_id for m in markers
                if m.kind == CARRY_KIND and forge_markers.is_live(m, markers)
                and carry_matches(m.fields, issue, pr, approved_head, head, pictures, rule)]
    return min(matching, default=None)


def marker_line(line: str) -> bool:
    """Whether one body line, end-stripped as `body_lines` strips it, is a look marker."""
    return LINE.fullmatch(line.rstrip()) is not None


def marker_lines(body: str | None) -> frozenset[int]:
    """The 1-based numbers of the look-marker lines `read_look` and `tick_markers` recognize, outside fences."""
    return frozenset(n for n, line in body_lines(body) if LINE.fullmatch(line))


def look_acs(body: str | None) -> list[str]:
    """The AC ids of the acceptance criteria whose body line is a look marker `tick_markers` ticks, in body order; none for a null body."""
    recognized = marker_lines(body)
    return [issue_body.ac_id(item) for item in issue_body.acceptance_criteria(body or "") if item.line + 1 in recognized]


def merged_head(pull: Any) -> str | None:
    """The head commit of a REST pull request read that is merged, else None."""
    if not isinstance(pull, dict) or pull.get("merged") is not True:
        return None
    head = pull.get("head")
    sha = head.get("sha") if isinstance(head, dict) else None
    return sha if isinstance(sha, str) and HEAD_PATTERN.fullmatch(sha) else None


def tick_markers(body: str | None) -> tuple[str, int]:
    """The body with every unticked look-marker line outside fences ticked, and how many changed."""
    lines = (body or "").split("\n")
    changed = 0
    for n, line in body_lines(body):
        if LINE.fullmatch(line) and line.startswith("- [ ] "):
            lines[n - 1] = "- [x] " + lines[n - 1][6:]
            changed += 1
    return "\n".join(lines), changed


def contents_path(base: str) -> str:
    return f"contents/{LOOK_FILES_PATH}?ref={base}"


def compare_path(a: str, b: str) -> str:
    return f"compare/{a}...{b}"


def pull_path(number: int) -> str:
    return f"pulls/{number}"


def commit_path(sha: str) -> str:
    return f"commits/{sha}"


COMPARE_PATH = re.compile(r"compare/[0-9a-f]{40}\.\.\.[0-9a-f]{40}")
PULL_PATH = re.compile(r"pulls/[1-9][0-9]*")
COMMIT_PATH = re.compile(r"commits/[0-9a-f]{40}")
READ_PATHS = (COMPARE_PATH, PULL_PATH, COMMIT_PATH)


def read_path_ok(path: str, base: str) -> bool:
    """Whether `path` is the set file at `base`, a compare of two full commit shas, a pull request or a commit."""
    return path == contents_path(base) or any(grammar.fullmatch(path) for grammar in READ_PATHS)


def _segment(pattern: str, name: str) -> bool:
    regex = "".join("[^/]*" if c == "*" else "[^/]" if c == "?" else re.escape(c) for c in pattern)
    return re.fullmatch(regex, name) is not None


def _glob(pattern: tuple[str, ...], path: tuple[str, ...]) -> bool:
    if not pattern:
        return not path
    if pattern[0] == "**":
        return any(_glob(pattern[1:], path[n:]) for n in range(len(path) + 1))
    return bool(path) and _segment(pattern[0], path[0]) and _glob(pattern[1:], path[1:])


def glob_match(pattern: str, path: str) -> bool:
    """Whether the glob matches the path: `**` is whole segments, `*` and `?` stay in a segment."""
    return _glob(tuple(pattern.split("/")), tuple(path.split("/")))


SET_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")


def _good_glob(glob: Any) -> bool:
    if not isinstance(glob, str) or not glob:
        return False
    return all(part not in ("", ".", "..") for part in glob.split("/"))


def read_look_files(contents: Any) -> dict[str, tuple[str, ...]] | None:
    """The look file sets a contents read of `LOOK_FILES_PATH` declares, or None when unreadable."""
    if not isinstance(contents, dict) or contents.get("type") != "file" \
            or contents.get("encoding") != "base64" or not isinstance(contents.get("content"), str):
        return None
    try:
        raw = base64.b64decode(contents["content"].replace("\n", ""), validate=True)
        parsed = json.loads(raw.decode("utf-8"))
    except (binascii.Error, ValueError):
        return None
    if not isinstance(parsed, dict) or set(parsed) != {"version", "sets"}:
        return None
    version, sets = parsed["version"], parsed["sets"]
    if isinstance(version, bool) or version != 1 or not isinstance(sets, dict) or not sets:
        return None
    found: dict[str, tuple[str, ...]] = {}
    for name, globs in sets.items():
        if SET_NAME.fullmatch(name) is None or not isinstance(globs, list) or not globs \
                or not all(_good_glob(g) for g in globs):
            return None
        found[name] = tuple(globs)
    return found


def patch_hunks(patch: str) -> tuple[tuple[str, ...], ...] | None:
    """The hunks of a file patch, each the tuple of its lines after the `@@` line; None when unreadable."""
    lines = patch.split("\n")
    if lines[-1] == "":
        lines.pop()
    hunks: list[list[str]] = []
    for line in lines:
        if line.startswith("@@ "):
            hunks.append([])
        elif not hunks or line[:1] not in (" ", "+", "-", "\\"):
            return None
        else:
            hunks[-1].append(line)
    return tuple(tuple(hunk) for hunk in hunks)


def _entries(compare: Any) -> list[dict[str, Any]] | None:
    """The file entries of a compare read, or None when it is not readable."""
    if not isinstance(compare, dict):
        return None
    files = compare.get("files")
    if not isinstance(files, list) or len(files) >= COMPARE_FILE_LIMIT:
        return None
    for entry in files:
        if not isinstance(entry, dict) or not isinstance(entry.get("filename"), str) \
                or entry.get("status") not in FILE_STATUSES:
            return None
        if "previous_filename" in entry and not isinstance(entry["previous_filename"], str):
            return None
        if "patch" in entry and (not isinstance(entry["patch"], str) or patch_hunks(entry["patch"]) is None):
            return None
    return files


def compare_files(compare: Any) -> tuple[str, ...] | None:
    """Every file name and previous name a compare read lists, in order; None when unreadable."""
    files = _entries(compare)
    if files is None:
        return None
    names: list[str] = []
    for entry in files:
        names.append(entry["filename"])
        if "previous_filename" in entry:
            names.append(entry["previous_filename"])
    return tuple(names)


def _sha(value: Any) -> bool:
    return isinstance(value, str) and HEAD_PATTERN.fullmatch(value) is not None


def compare_commits(compare: Any) -> dict[str, tuple[str, ...]] | None:
    """Each commit sha of a compare read mapped to its parent shas; None unless the list is complete."""
    if not isinstance(compare, dict) or not isinstance(compare.get("commits"), list):
        return None
    total = compare.get("total_commits")
    if isinstance(total, bool) or not isinstance(total, int) or total != len(compare["commits"]):
        return None
    found: dict[str, tuple[str, ...]] = {}
    for commit in compare["commits"]:
        parents = commit.get("parents") if isinstance(commit, dict) else None
        if not _sha(commit.get("sha") if isinstance(commit, dict) else None) or not isinstance(parents, list) \
                or not all(isinstance(p, dict) and _sha(p.get("sha")) for p in parents):
            return None
        found[commit["sha"]] = tuple(p["sha"] for p in parents)
    return found


def _look_markers(comments: Iterable[Mapping[str, Any]], issue: int, pr: int) -> list[forge_markers.Marker]:
    """The trusted live look markers naming this issue and pull request, whatever their head."""
    parsed = [forge_markers.parse(c) for c in comments if c.get("author_association") in TRUSTED]
    markers = [m for m in parsed if m is not None]
    return [m for m in markers
            if m.kind == KIND and forge_markers.is_live(m, markers)
            and m.fields.get("issue") == str(issue) and m.fields.get("pr") == str(pr)]


def latest_approval(comments: Iterable[Mapping[str, Any]], issue: int, pr: int) -> forge_markers.Marker | None:
    """The newest trusted live look marker of this issue and pull request when it is an approval, else None.

    Its head is whatever the record holds: the caller checks `head_is_full` and names a malformed record."""
    named = _look_markers(comments, issue, pr)
    latest = max(named, key=lambda m: m.comment_id, default=None)
    return latest if latest is not None and latest.fields.get("answer") == "approved" else None


def head_is_full(marker: forge_markers.Marker) -> bool:
    """Whether the marker's head is a full 40-hex sha."""
    return _sha(marker.fields.get("head"))


def carry_candidate(comments: Iterable[Mapping[str, Any]], issue: int, pr: int, head: str) -> Candidate | None:
    """The earlier approval that may carry to `head`, or None."""
    comments = list(comments)
    named = _look_markers(comments, issue, pr)
    if not named or any(m.fields.get("head") == head for m in named):
        return None
    latest = max(named, key=lambda m: m.comment_id)
    if latest.fields.get("answer") not in CARRIED or not _sha(latest.fields.get("head")):
        return None
    pictures = latest.fields.get("pictures")
    if latest.fields["answer"] == "approved" and "pictures" not in latest.fields:
        line = carry_line(comments, issue, pr, latest.fields["head"], head, None)
        own = carry_line(comments, issue, pr, latest.fields["head"], head, None, OWN_FILES_RULE)
        return Candidate(issue, latest.fields["head"], "approved", latest.comment_id, None, line, own)
    if latest.fields["answer"] != "approved" or not isinstance(pictures, str) \
            or not PICTURES_PATTERN.fullmatch(pictures):
        return Candidate(issue, latest.fields["head"], latest.fields["answer"], latest.comment_id)
    line = carry_line(comments, issue, pr, latest.fields["head"], head, pictures)
    own = carry_line(comments, issue, pr, latest.fields["head"], head, None, OWN_FILES_RULE)
    matched = line is not None and carry_line(comments, issue, pr, latest.fields["head"], head, pictures,
                                              PICTURES_RULE) is None
    return Candidate(issue, latest.fields["head"], latest.fields["answer"], latest.comment_id, pictures, line, own,
                     matched)


def carry_rule(comments: Iterable[Mapping[str, Any]], candidate: Candidate) -> str | None:
    """The rule a carry line for this candidate would name, or None when no rule can carry it."""
    if candidate.pictures is not None:
        return PICTURES_RULE
    if candidate.answer != "approved":
        return None
    parsed = [forge_markers.parse(c) for c in comments if c.get("author_association") in TRUSTED]
    for m in parsed:
        if m is not None and m.comment_id == candidate.comment_id and m.kind == KIND \
                and "pictures" not in m.fields:
            return LOOK_FILES_RULE
    return None


def look_prs(comments: Iterable[Mapping[str, Any]], issue: int) -> tuple[int, ...]:
    """The ascending pull request numbers a trusted live look approval of this issue names."""
    comments = list(comments)
    parsed = [forge_markers.parse(c) for c in comments if c.get("author_association") in TRUSTED]
    markers = [m for m in parsed if m is not None]
    found = set()
    for m in markers:
        pr = m.fields.get("pr")
        if m.kind == KIND and m.fields.get("issue") == str(issue) and forge_markers.is_live(m, markers) \
                and isinstance(pr, str) and re.fullmatch(r"[1-9][0-9]*", pr) \
                and _sha(m.fields.get("head")) and m.fields.get("answer") in CARRIED:
            found.add(int(pr))
    return tuple(sorted(found))


def _entry_of(compare: Any, name: str) -> dict[str, Any] | None:
    return next((e for e in compare["files"] if e["filename"] == name), None)


def _changes(compare: Any, name: str) -> tuple[str, ...]:
    """The added and removed lines of a file's patch, in order, without context or hunk bounds.

    Context lines (and a no-newline marker that follows one) are left out: an independent edit
    elsewhere in the file changes another patch's context and its hunk grouping, not its edit.
    """
    entry = _entry_of(compare, name)
    if entry is None or "patch" not in entry:
        return ()
    changed: list[str] = []
    after_change = False
    for hunk in patch_hunks(entry["patch"]) or ():
        for line in hunk:
            if line[:1] in ("+", "-"):
                changed.append(line)
                after_change = True
            elif line[:1] == "\\" and after_change:
                changed.append(line)
            else:
                after_change = False
    return tuple(changed)


def _blob_signature(compare: Any, name: str) -> set[tuple[Any, ...]] | None:
    """What a compare says of a name that a patch cannot: each listing's status, names and blob sha, with its changes.

    None when a listing has no blob sha, so the file's content cannot be compared.
    """
    found: set[tuple[Any, ...]] = set()
    for entry in compare["files"]:
        if name not in (entry["filename"], entry.get("previous_filename")):
            continue
        sha = entry.get("sha")
        if not isinstance(sha, str) or not sha:
            return None
        found.add((entry["status"], entry["filename"], entry.get("previous_filename"), sha,
                   _changes(compare, entry["filename"])))
    return found


def _clean_merge(parents: tuple[str, ...], commit: str, reads: Mapping[str, Any],
                 look: Callable[[Any], set[str]]) -> bool:
    """Whether the merge of two parents takes from each side exactly what that side changed, for the names `look` picks.

    A text file is compared by its changed lines. A renamed, copied or patchless (binary) file is compared by its
    blob: the merge must list the same blob the other parent's side lists. A line both sides changed the same way
    that the merge changes again is a hand edit, because a clean merge takes it once.
    """
    p1, p2 = parents
    c1, c2, d12, d21 = (reads[compare_path(a, b)] for a, b in ((p1, commit), (p2, commit), (p1, p2), (p2, p1)))
    for name in look(c1) | look(c2) | look(d12) | look(d21):
        listings = [e for compare in (c1, c2, d12, d21) for e in compare["files"]
                    if name in (e["filename"], e.get("previous_filename"))]
        renamed = any(e["status"] in ("renamed", "copied") for e in listings)
        if not renamed and name not in compare_files(c1) and name not in compare_files(c2):
            continue
        if renamed or any("patch" not in e for e in listings):
            if any(_blob_signature(c, name) is None or _blob_signature(c, name) != _blob_signature(d, name)
                   for c, d in ((c1, d12), (c2, d21))):
                return False
            continue
        if _changes(c1, name) != _changes(d12, name) or _changes(c2, name) != _changes(d21, name):
            return False
        added = [{line for line in _changes(c, name) if line[:1] == "+"} for c in (c1, d21, c2, d12)]
        if added[0] & added[1] or added[2] & added[3]:
            return False
    return True


def _walk(approved_head: str, head: str, own_h: dict[str, tuple[str, ...]],
          own_a: dict[str, tuple[str, ...]]) -> list[str] | None:
    """The commits after the approved head, ascending, or None when the chain is not the 1211 shape."""
    added = set(own_h) - set(own_a) - {approved_head}
    if len(added) > CHAIN_LIMIT:
        return None
    chain: list[str] = []
    current = head
    while current != approved_head:
        parents = own_h.get(current, ())
        if current not in added or current in chain or not 1 <= len(parents) <= 2 \
                or (len(parents) == 2 and parents[1] in own_h):
            return None
        chain.append(current)
        current = parents[0]
    if set(chain) != added:
        return None
    chain.reverse()
    return chain


def _wanted(chain: list[str], own_h: dict[str, tuple[str, ...]]) -> list[str]:
    """The per-commit compares the issue 1211 rule reads for the chain, without repeats."""
    wanted: list[str] = []
    for commit in chain:
        parents = own_h[commit]
        if len(parents) == 1:
            paths = [compare_path(parents[0], commit)]
        else:
            p1, p2 = parents
            paths = [compare_path(p1, p2), compare_path(p2, p1), compare_path(p1, commit), compare_path(p2, commit)]
        wanted.extend(p for p in paths if p not in wanted)
    return wanted


def _chain_reads(approved_head: str, head: str, base: str, reads: Mapping[str, Any]) -> tuple[str, ...] | None:
    """The per-commit compares the issue 1211 rule wants for the chain from `head` to the approved head.

    None when a round-one compare is absent or unreadable or the chain walk refuses.
    """
    own_h = compare_commits(reads.get(compare_path(base, head)))
    own_a = compare_commits(reads.get(compare_path(base, approved_head)))
    if own_h is None or own_a is None:
        return None
    chain = _walk(approved_head, head, own_h, own_a)
    return None if chain is None else tuple(_wanted(chain, own_h))


def merges_only(approved_head: str, head: str, carry: Carry) -> Kept:
    """Whether only merges of the integration branch came in after the approved head (issue 1566)."""
    base, reads = carry.base, carry.reads
    if not (_sha(base) and _sha(approved_head) and _sha(head)) or approved_head == head:
        return Kept(False)
    base_a, a_head, base_h = (compare_path(base, approved_head), compare_path(approved_head, head),
                              compare_path(base, head))
    three = (base_a, a_head, base_h)
    missing = tuple(p for p in three if p not in reads)
    if missing:
        return Kept(False, missing)
    if any(reads[p] is None for p in three):
        return Kept(False)
    ahead = reads[a_head]
    if not isinstance(ahead, dict) or not isinstance(ahead.get("status"), str):
        raise Unreadable(a_head)
    if ahead["status"] != "ahead":
        return Kept(False)
    own_h, own_a = compare_commits(reads[base_h]), compare_commits(reads[base_a])
    if own_h is None or own_a is None:
        raise Unreadable(base_h)
    added = set(own_h) - set(own_a) - {approved_head}
    if len(added) > CHAIN_LIMIT:
        return Kept(False)
    walked: set[str] = set()
    current = head
    while current != approved_head:
        parents = own_h.get(current, ())
        if current not in added or current in walked or len(parents) != 2 or parents[1] in own_h:
            return Kept(False)
        walked.add(current)
        current = parents[0]
    return Kept(walked == added)


def own_files_untouched(approved_head: str, head: str, carry: Carry) -> Kept:
    """Whether only merges came in and none changed a file the pull request itself changed.

    Reads only `B...A`, `A...H` and `B...H`. The pull request's own files are the names `B...A` lists;
    no merge may have changed one (`A...H`), and `B...H` may list no name `B...A` does not, so a merge
    that itself edits a file nobody touched is refused. A listing that cannot be read, a truncated one
    included, keeps nothing; a renamed file counts under both of its names.
    """
    found = merges_only(approved_head, head, carry)
    if not found.kept:
        return found
    own = compare_files(carry.reads[compare_path(carry.base, approved_head)])
    merged = compare_files(carry.reads[compare_path(approved_head, head)])
    whole = compare_files(carry.reads[compare_path(carry.base, head)])
    if own is None or merged is None or whole is None:
        return Kept(False)
    return Kept(not set(own) & set(merged) and set(whole) <= set(own))


def picture_input_changed(approved_head: str, head: str, carry: Carry) -> str | None:
    """The first name `A...H` lists that a picture was rendered from, else None.

    The inputs are the files of every look file set at the base and `PICTURE_TOOL_FILES`, whoever took
    the pictures. An unreadable set file or listing raises `Unreadable`.
    """
    contents = contents_path(carry.base)
    sets = read_look_files(carry.reads.get(contents))
    if sets is None:
        raise Unreadable(contents)
    names = compare_files(carry.reads.get(compare_path(approved_head, head)))
    if names is None:
        raise Unreadable(compare_path(approved_head, head))
    globs = tuple(g for group in sets.values() for g in group)
    for name in names:
        if name in PICTURE_TOOL_FILES or any(glob_match(g, name) for g in globs):
            return name
    return None


def _look_diff(compare: Any, globs: tuple[str, ...]) -> dict[str, tuple[Any, ...]] | None:
    """Each look file a compare lists mapped to what the pull request did to it; None when not comparable.

    A modified, added or removed file maps to its status and changed lines, and needs its patch. A
    renamed or copied one maps to its status, previous name, blob sha and changed lines, and needs a
    previous name and a sha (a pure rename has no patch).
    """
    found: dict[str, tuple[Any, ...]] = {}
    for entry in _entries(compare) or ():
        names = (entry["filename"], entry.get("previous_filename"))
        if not any(isinstance(n, str) and glob_match(g, n) for g in globs for n in names):
            continue
        name = entry["filename"]
        if entry["status"] in ("renamed", "copied"):
            previous, sha = entry.get("previous_filename"), entry.get("sha")
            if not isinstance(previous, str) or not isinstance(sha, str) or not sha:
                return None
            found[name] = (entry["status"], previous, sha, _changes(compare, name))
        elif "patch" not in entry:
            return None
        else:
            found[name] = (entry["status"], None, None, _changes(compare, name))
    return found


def _every_name(compare: Any) -> set[str]:
    """Every name a compare lists: `_clean_merge` then judges a merge over every file, not only the look files."""
    return set(compare_files(compare) or ())


def look_files_unchanged(approved_head: str, head: str, carry: Carry, pictured: bool = False) -> Kept:
    """Whether only merges came in and the pull request's change to the look files is the same (issue 1597).

    The look files are every set's globs. A merge that brought a look file in from the integration
    branch is refused, because `A...H` then lists it.

    `pictured` (issue 2800) is the stricter reading for an approval of pictures that no line vouches for,
    which no shoot has compared: no file the pictures are rendered from may change (`A...H` lists no name of
    `PICTURE_TOOL_FILES`), and every merge must be a clean merge of its parents over every file, read from the
    four compares of the merge, so a hand-resolved merge or one that edits a file by itself is refused.
    """
    base, reads = carry.base, carry.reads
    if not (_sha(base) and _sha(approved_head) and _sha(head)) or approved_head == head:
        return Kept(False)
    contents = contents_path(base)
    base_a, a_head, base_h = (compare_path(base, approved_head), compare_path(approved_head, head),
                              compare_path(base, head))
    four = (contents, base_a, a_head, base_h)
    missing = tuple(p for p in four if p not in reads)
    if missing:
        return Kept(False, missing)
    if any(reads[p] is None for p in four):
        return Kept(False)
    if not merges_only(approved_head, head, carry).kept:
        return Kept(False)
    sets = read_look_files(reads[contents])
    if sets is None:
        raise Unreadable(contents)
    globs = tuple(g for group in sets.values() for g in group)
    for path in (a_head, base_a, base_h):
        if compare_files(reads[path]) is None:
            raise Unreadable(path)
    if any(glob_match(g, n) for g in globs for n in compare_files(reads[a_head]) or ()):
        return Kept(False)
    if pictured and any(n in PICTURE_TOOL_FILES for n in compare_files(reads[a_head]) or ()):
        return Kept(False)
    side_a, side_h = _look_diff(reads[base_a], globs), _look_diff(reads[base_h], globs)
    if side_a is None or side_a != side_h:
        return Kept(False)
    # A merge that brought a look file in and a later one that took it out leaves A...H clean: compare each merge with its first parent.
    own_h = compare_commits(reads[base_h])
    chain = _walk(approved_head, head, own_h, compare_commits(reads[base_a])) if own_h is not None else None
    if chain is None:
        return Kept(False)
    steps = tuple(dict.fromkeys(compare_path(own_h[commit][0], commit) for commit in chain))
    wanted = tuple(dict.fromkeys(steps + tuple(_wanted(chain, own_h)))) if pictured else steps
    missing = tuple(p for p in wanted if p not in reads)
    if missing:
        return Kept(False, missing)
    if any(reads[p] is None for p in wanted):
        return Kept(False)
    for path in wanted:
        names = compare_files(reads[path])
        if names is None:
            raise Unreadable(path)
        if path in steps and any(glob_match(g, n) for g in globs for n in names):
            return Kept(False)
        if pictured and path in steps and any(n in PICTURE_TOOL_FILES for n in names):
            return Kept(False)  # a merge that changed a screenshot tool and a later one that changed it back
    if pictured:
        if not all(_clean_merge(own_h[commit], commit, reads, _every_name) for commit in chain):
            return Kept(False)
    return Kept(True)


def _test_only(compare: Any) -> bool:
    """Whether a compare read is `ahead` and lists only declared test files, none a picture tool."""
    names = compare_files(compare) if isinstance(compare, dict) else None
    return bool(names) and compare.get("status") == "ahead" and all(
        n not in PICTURE_TOOL_FILES and resolve_project.any_path_matches([n], list(TEST_FILE_GLOBS)) for n in names)


def _kept_across_tests(candidate: Candidate, head: str, carry: Carry) -> Kept | None:
    """Issue 2882: kept when `A...H` and every commit after A list only test files; None when it decides nothing.

    The per-commit reads are the compares the issue 1211 rule reads for a one-parent commit, so a refusal here
    costs the fallback nothing. A merge in the chain lists files nobody looked at and decides nothing.
    """
    if candidate.answer != "approved" or not _test_only(carry.reads.get(compare_path(candidate.head, head))):
        return None
    base_a, base_h = compare_path(carry.base, candidate.head), compare_path(carry.base, head)
    missing = tuple(p for p in (base_a, base_h) if p not in carry.reads)
    if missing:
        return Kept(False, missing)
    own_h, own_a = compare_commits(carry.reads[base_h]), compare_commits(carry.reads[base_a])
    chain = _walk(candidate.head, head, own_h, own_a) if own_h is not None and own_a is not None else None
    if chain is None or any(len(own_h[commit]) != 1 for commit in chain):
        return None
    steps = tuple(dict.fromkeys(compare_path(own_h[commit][0], commit) for commit in chain))
    missing = tuple(p for p in steps if p not in carry.reads)
    if missing:
        return Kept(False, missing)
    return Kept(True) if all(_test_only(carry.reads[p]) for p in steps) else None


def kept(candidate: Candidate, head: str, carry: Carry) -> Kept:
    """Whether the candidate's approval still holds at `head`, or the reads still needed to say."""
    across = _kept_across_tests(candidate, head, carry)
    if across is not None:
        return across
    if candidate.answer == "approved" and candidate.pictures is not None:
        if candidate.line is None:
            return look_files_unchanged(candidate.head, head, carry, pictured=True)
        found = merges_only(candidate.head, head, carry)
        if found.kept or found.need or candidate.matched:
            return found
        base, reads = carry.base, carry.reads
        contents = contents_path(base)
        if contents not in reads and _sha(base) and _sha(candidate.head) and _sha(head):
            batch = _chain_reads(candidate.head, head, base, reads) or ()
            return Kept(False, (contents,) + tuple(p for p in batch if p not in reads))
    if candidate.answer == "approved" and candidate.pictures is None and candidate.line is not None:
        found = look_files_unchanged(candidate.head, head, carry)
        if found.kept or found.need:
            return found
    return _kept_by_files(candidate, head, carry)


def _kept_by_files(candidate: Candidate, head: str, carry: Carry) -> Kept:
    """The issue 1211 rule: whether no commit after the approved head changed a look file."""
    base, approved_head, reads = carry.base, candidate.head, carry.reads
    if not (_sha(base) and _sha(approved_head) and _sha(head)):
        return Kept(False)
    contents = contents_path(base)
    base_a, a_head, base_h = (compare_path(base, approved_head), compare_path(approved_head, head),
                              compare_path(base, head))
    round_one = (contents, base_a, a_head, base_h)
    missing = tuple(p for p in round_one if p not in reads)
    if missing:
        return Kept(False, missing)
    if any(reads[p] is None for p in round_one):
        return Kept(False)
    sets = read_look_files(reads[contents])
    if sets is None:
        raise Unreadable(contents)
    own_names = compare_files(reads[base_a])
    if own_names is None:
        raise Unreadable(base_a)
    covered = [globs for globs in sets.values() if any(glob_match(g, n) for g in globs for n in own_names)]
    if not covered:
        return Kept(False)
    globs = tuple(g for group in covered for g in group)

    def look(compare: Any) -> set[str]:
        return {n for n in compare_files(compare) or () if any(glob_match(g, n) for g in globs)}

    ahead = reads[a_head]
    if not isinstance(ahead, dict) or not isinstance(ahead.get("status"), str) or compare_files(ahead) is None:
        raise Unreadable(a_head)
    if ahead["status"] != "ahead":
        return Kept(False)
    own_h, own_a = compare_commits(reads[base_h]), compare_commits(reads[base_a])
    if own_h is None or own_a is None:
        raise Unreadable(base_h)
    chain = _walk(approved_head, head, own_h, own_a)
    if chain is None:
        return Kept(False)
    wanted = _wanted(chain, own_h)
    missing = tuple(p for p in wanted if p not in reads)
    if missing:
        return Kept(False, missing)
    if any(reads[p] is None for p in wanted):
        return Kept(False)
    for path in wanted:
        answer = reads[path]
        if not isinstance(answer, dict) or not isinstance(answer.get("status"), str) \
                or compare_files(answer) is None:
            raise Unreadable(path)
    looks = 0
    merged = False
    for commit in chain:
        parents = own_h[commit]
        for p in parents:
            if reads[compare_path(p, commit)]["status"] != "ahead":
                return Kept(False)
        if len(parents) == 1:
            looks += bool(look(reads[compare_path(parents[0], commit)]))
        elif not _clean_merge(parents, commit, reads, look):
            return Kept(False)
        else:
            merged = True
    if candidate.answer == "approved":
        return Kept(looks == 0)
    if candidate.answer == "fix":
        # The fix commit is what the owner asked for; a merge of the integration branch brings in files nobody
        # looked at (a page import outside the globs), so a `fix` answer is not kept across one (issue 2673).
        return Kept(looks == 1 and not merged)
    return Kept(False)


def _drive(decide: Callable[[Carry], Kept], base: str, read: Callable[[str], Any]) -> bool:
    """Run `decide` to a decision, reading what it names through `read`, within the carry bounds."""
    reads: dict[str, Any] = {}
    for run in range(1, CARRY_RUNS + 1):
        found = decide(Carry(base, reads))
        if not found.need:
            return found.kept
        if run == CARRY_RUNS or len(reads) + len(found.need) > READ_LIMIT:
            return False
        for path in found.need:
            reads[path] = read(path)
    return False


def settle(candidate: Candidate, head: str, base: str, read: Callable[[str], Any]) -> bool:
    """Run `kept` to a decision, reading what it names through `read`, within the carry bounds."""
    return _drive(lambda carry: kept(candidate, head, carry), base, read)


def settle_look_files(approved_head: str, head: str, base: str, read: Callable[[str], Any],
                      pictured: bool = False) -> bool:
    """Run `look_files_unchanged` to a decision through `read`, within the same bounds as `settle`."""
    return _drive(lambda carry: look_files_unchanged(approved_head, head, carry, pictured), base, read)


def settle_merges(approved_head: str, head: str, base: str, read: Callable[[str], Any]) -> bool:
    """Run `merges_only` to a decision through `read`, within the same bounds as `settle`."""
    return _drive(lambda carry: merges_only(approved_head, head, carry), base, read)


def settle_own_files(approved_head: str, head: str, base: str, read: Callable[[str], Any]) -> bool:
    """Run `own_files_untouched` to a decision through `read`, within the same bounds as `settle`."""
    return _drive(lambda carry: own_files_untouched(approved_head, head, carry), base, read)


def merged_under_look(comments: Iterable[Mapping[str, Any]], issue: int, pr: int, pull: Any,
                      read: Callable[[str], Any], merge_commit: str | None = None) -> bool:
    """Whether a merged pull request's head was merged under an approval, exact or kept.

    `merge_commit` names the landing commit when the caller resolved it (a pull request merged
    indirectly has a null `merge_commit_sha`); without it the pull's own is read.
    """
    comments = list(comments)
    head = merged_head(pull)
    if head is None:
        return False
    answer = look_answer(comments, issue, pr, head)
    if answer is not None:
        return answer.fields.get("answer") == "approved"
    found = carry_candidate(comments, issue, pr, head)
    if found is None:
        return False
    sha = merge_commit if merge_commit is not None else pull.get("merge_commit_sha")
    if not _sha(sha):
        raise Unreadable("merge_commit_sha")
    commit = read(f"commits/{sha}")
    parents = commit.get("parents") if isinstance(commit, dict) else None
    first = parents[0] if isinstance(parents, list) and parents else None
    if not isinstance(first, dict) or not _sha(first.get("sha")):
        raise Unreadable("merge commit parents")
    # An own-files line written before the rule was retired still holds a merged pull request: history is not rewritten.
    if found.answer == "approved" and found.own_line is not None \
            and settle_own_files(found.head, head, first["sha"], read):
        return True
    return settle(found, head, first["sha"], read)


def _merge_commit_parent(commit: Any) -> str | None:
    parents = commit.get("parents") if isinstance(commit, dict) else None
    first = parents[0] if isinstance(parents, list) and parents else None
    sha = first.get("sha") if isinstance(first, dict) else None
    return sha if _sha(sha) else None


def _pictured_carry(candidate: Candidate) -> bool:
    """Whether the approval is pictured and a digest or picture-match line names its carry to the head."""
    return candidate.pictures is not None and candidate.line is not None


def _released_pull(comments: list[Mapping[str, Any]], issue: int, number: int, integration: str, head: str,
                   reads: Mapping[str, Any]) -> Kept:
    """Whether the issue's pull request `number` merged into `integration` under an approval and `head` holds it."""
    path = pull_path(number)
    if path not in reads:
        return Kept(False, (path,))
    pull = reads[path]
    merged = merged_head(pull)
    base = pull.get("base") if merged is not None else None
    sha = pull.get("merge_commit_sha") if merged is not None else None
    if not (isinstance(base, dict) and base.get("ref") == integration and _sha(sha)):
        return Kept(False)
    marker = look_answer(comments, issue, number, merged)
    candidate = None
    if marker is not None:
        if marker.fields.get("answer") != "approved":
            return Kept(False)
    else:
        candidate = carry_candidate(comments, issue, number, merged)
        # Only an approval kept by a pictured carry line (a digest or a picture-match line, issue 2673) or by an
        # own-files line already on the issue holds: any other candidate (a fix, the look files rule) is
        # ineligible, and naming its reads would block an eligible pull request's.
        if candidate is None or candidate.answer != "approved" or not _pictured_carry(candidate) \
                and candidate.own_line is None:
            return Kept(False)
    contained = compare_path(sha, head)
    wanted = (contained,) if candidate is None else (contained, commit_path(sha))
    missing = tuple(p for p in wanted if p not in reads)
    if missing:
        return Kept(False, missing)
    compare = reads[contained]
    if not isinstance(compare, dict) or compare.get("status") not in ("ahead", "identical"):
        return Kept(False)
    if candidate is None:
        return Kept(True)
    parent = _merge_commit_parent(reads[commit_path(sha)])
    if parent is None:
        return Kept(False)
    if _pictured_carry(candidate):
        return merges_only(candidate.head, merged, Carry(parent, reads))
    return own_files_untouched(candidate.head, merged, Carry(parent, reads))


def released_under_look(comments: Iterable[Mapping[str, Any]], issue: int, pr: int, integration: str,
                        head: str, reads: Mapping[str, Any]) -> Kept:
    """Whether the release pull request `pr`, whose head `head` promotes `integration`, holds an approval of the issue.

    It does when one of the issue's other pull requests merged into `integration` under an approval
    (`merged_under_look`: exact, or kept by a carry line at the merge commit's first parent) and `head`
    holds that merge commit. Nothing is read of its own: `reads` holds what earlier runs were told to read.
    """
    comments = list(comments)
    need: list[str] = []
    for number in look_prs(comments, issue):
        if number == pr:
            continue
        try:
            found = _released_pull(comments, issue, number, integration, head, reads)
        except Unreadable:
            continue
        if found.kept:
            return found
        need.extend(p for p in found.need if p not in need)
    return Kept(False, tuple(need))


def judge(pr: int, head: str | None, issues: Iterable[IssueFacts], carry: Carry | None = None,
          integration: str | None = None) -> Verdict:
    """Admit the merge, or name the first marked issue (by number) that lacks an approval.

    An admit names the marked issues it admitted in `marked`, ascending. A refusal lists the
    candidates of its failing issues when each has one, and their `need` while each is undecided.
    `integration` names the branch a release pull request promotes: an issue with no approval of
    this pull request then also passes by `released_under_look`.
    """
    marked = []
    refusal: tuple[int, tuple[str, ...]] | None = None
    candidates: list[Candidate | None] = []
    needs: list[tuple[str, ...] | None] = []
    for facts in sorted(issues, key=lambda f: f.number):
        look = read_look(facts.body)
        if not look.marked:
            continue
        marked.append(facts.number)
        marker = None
        if head is None:
            found = None
        else:
            marker = look_answer(facts.comments, facts.number, pr, head)
            if marker is not None and marker.fields.get("answer") == "approved":
                continue
            found = carry_candidate(facts.comments, facts.number, pr, head)
        need: tuple[str, ...] | None = None
        if found is not None and carry is not None:
            try:
                decided = kept(found, head, carry)
            except Unreadable:
                decided = Kept(False)
            if decided.kept:
                continue
            need = decided.need or None
        # The owner's answer on this very head (changes, fix) stands: no historical approval overrides it.
        if integration is not None and head is not None and marker is None:
            released = released_under_look(
                facts.comments, facts.number, pr, integration, head, carry.reads if carry else {})
            if released.kept:
                continue
            need = tuple(sorted({*(need or ()), *released.need})) or None
        if refusal is None:
            refusal = (facts.number, look.covers)
        candidates.append(found)
        needs.append(need)
    if refusal is None:
        return Verdict(True, marked=tuple(marked))
    # Each failing issue keeps the route it has and the guard goes on only while every failing issue has one:
    # the candidates are listed when each issue has a candidate or a read to make, the reads when each issue
    # has one or a candidate not yet run (a release may mix the two routes in one run).
    listed = tuple(c for c in candidates if c is not None) \
        if all(c is not None or n for c, n in zip(candidates, needs)) else ()
    undecided = tuple(sorted({p for n in needs if n for p in n})) \
        if all(n or (c is not None and carry is None) for c, n in zip(candidates, needs)) else ()
    return Verdict(False, refusal[0], refusal[1], candidates=listed, need=undecided)
