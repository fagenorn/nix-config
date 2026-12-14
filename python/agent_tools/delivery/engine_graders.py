"""Graders: the pure functions a `decide` step names (procedure format F10).

A grader declares the outcomes it can produce and grades a mapping of the step's input paths to their values. It reads
only its argument, and any value may be `None` (a group member that sent no reply reads as `None`, D6).

- `direct-implemented`: the implement reply -> ineligible, task, lite or full.
- `outline-implemented`: `direct-implemented`, except that an empty acceptance list is not `task`: an outline of an issue with no acceptance criteria builds with none (the list must still be a list).
- `direct-lite-tally`: the lite review and the independent one -> no-review, unusable, escalate, codex-unavailable, findings or clean.
- `direct-escalated-tally`: the same without `no-review` and `escalate` (`escalated` is no group member: its no reply never reaches it).
- `direct-full-tally`: the full review and its independent one, no `escalate`.
- `direct-fixed`: a fix reply -> done when its status is done (the brief check names a blank head or commit).
- `slice-built`: a slice's build reply -> done when it is a done one with a non-blank start head, commit and `holds` (the commit holding the slice's change, the start head when the change already existed), else not-done.
- `direct-settled`: a re-review reply -> unusable, findings or clean (keys on the suffixes).
- `direct-round-settled`: a re-review reply of a review round -> unusable (an absent reply is unusable too), restated, findings or clean. `restated` is a blocking, kept finding whose `restates` names a known
  earlier finding: one that is not of the graded re-review itself and that `_earlier` resolves. `names` lists each, as `<re-review step>:<place>` with the first known ref it restates, its file and its summary.
- `plan-settled`: a plan review's reply, as `direct-settled` grades it, except that a `findings` verdict with no finding at all is unusable.
- The drop rule: a finding of kind `other` (a missing kind reads as `other`) naming at least one criterion of
  `implement.acceptance` (its id in `restates` or `summary`, with no ASCII letter, digit or underscore beside it) and
  only criteria whose kind is in `NON_CODE_KINDS` is dropped, whatever its severity. A finding of any other kind
  (security included) is a defect in code and is kept. A finding whose `restates` names earlier findings (`<step>:<n>`)
  is dropped only when every one of them is in the results and is itself dropped by that rule (a settled step reads the
  earlier reviews' findings for this; a `round-<k>` ref resolves through `run.rounds`, and `direct-round-settled` decides
  `restated` after the drops); otherwise it is kept. An id declared with two kinds has no kind, so its findings are
  kept. The four review graders above (the tallies and `direct-settled`) grade as if a dropped finding were absent, and
  their `drops` lists, for the steps whose `.verdict` they read, each one as `<step>:<place>`.
- `verify-fixed`: a verify fix reply -> unrelated (a test and its evidence), not-done or done.
- `verify-narrowing`: the fix review (read by the suffix `.findings`, so a second ask of the review is graded the same) and the round -> unusable (a finding that is not minor and names neither a file nor a failing input), findings, rerun-failed-only or rerun-all. A reviewed fix with no blocking finding is rerun-failed-only when the round is clean, every row is pass, fail or skipped with no no_slot, and at least one row fails; the fix need not be whitespace-only and needs no attestation. Any other round is rerun-all.
- `lane-rule`: the issue step's body, marker and lane paths -> direct or standard, by `lane_rule.choose`, with an unknown marker read as marked.
- `plan-review-gate` (issue 2487): `run.trials`, `issue.lane_paths` and the `outline-read` members `text`, `questions`, `risks` and `files` -> skip only when `plan-review` is exactly true in the run's recorded trials, the outline lists no non-blank question and no non-blank risk, and no slice file and no path `lane_rule.planning_paths` finds in the rendered text (line references dropped) falls under a lane path set (`lane_rule.under`; lane paths None, none declared, match nothing); else review. An absent or malformed value, and lane paths that are not a non-empty mapping of lists of str (`{}` is a declaration the reader refused), are review. It reads no word of the outline: any non-blank entry counts.
- `look-marked`: the issue's marker -> unmarked only when it is exactly `False`, else marked.
- `look-answer`: answer first when `run.answered` is in `LOOK_ROUTE_STOPS` and `answer-placed.read` is not true, else the re-read answer and its words -> changes or fix (non-blank words), wordless or unanswered.
- `look-reviewed`: an owner-fix or answer-fix review (read by the suffixes `.verdict` and `.findings`) -> clear only for a `pass` verdict with a list of findings none of which is blocking, else findings.
- `outline-mapped`: an outline's slices, criteria and the issue text (read by the suffixes `.slices`, `.criteria`
  and `.issue_text`, so every planner step shares it) -> mapped when the slice numbers are exactly 1..n in list
  order, every criterion names a non-blank string id and the number of a slice in range, and the upper-cased ids are
  distinct and hold every one of the issue's own acceptance criteria (`AC<index>`, `issue_body.
  acceptance_criteria` of the text after its first line, the title, so only the body is read); an id beside them
  that is not of the `AC<n>` shape is a criterion of the plan's own and is allowed, while an `AC<n>` id the issue
  does not have is not; else unmapped.
- `prove-gate` (issue 2139): the stop the run was continued from (`run.stopped`) -> answer when it is `test-passes` or
  `prove-unresolved`, the stops of the fail proof, else stop. A continued run walks its steps again from the start, so
  this is what sends a proof that still passes to the `prove-answer` step, once the owner has been told, and not to the
  stop again. `names` lists, for `stop`, the restated findings of the proof (`prove.named`), so the stop `test-passes` names
  each test that still passes. Issue 2318: from `task` it also answers an `error` verdict or a standing answer to `task`.
  Issue 2339: an `error` with `prove.named` (the proof's sync conflict) is resolve where it would be stop, named the same.
  Issue 2745: a re-prove that still passes (`<route>-reprove`) reaches its own `<route>-reprove-gate`, which reads that re-prove's `.named`, so the stop names the test the fix just edited and not the empty list of the first proof.
- `verify-answered` (issues 2331, 2362): a stored `.read` (a suffix) decides alone, so a carried child's replay grades as it first did; else `run.answered` and `run.rounds` -> answer for a verify stop with no round visible, and for a build-route stop (`BUILD_ROUTE_STOPS`) only when `run.stopped` is that stop (`spent-gate` never reads `run.stopped`, so its grading is unchanged, and the build children's `answer-pending` shares the grader), else stop. `names` lists, for `stop`, the restated findings of the spent round (`round.named`).
- `prove-accepted` (issue 2318): `prove-fix`'s `accepted` -> accepted with `run.answered`, `notes` and `commit` equal to `start_head`, else refused.
- `outline-proven`: an outline's slices (read by the suffix `.slices`) -> proven when the list is non-empty and every slice carries a non-blank test and a non-blank assertion; else unproven.
- `outline-tested`: an outline's slices (read by the suffix `.slices`) -> untested when a slice lacks a non-blank `decided_in`, a non-blank `extends` or a string `expensive_reason`; else tested.
- `plan-tested`: a blueprint's tasks (read by the suffix `.tasks`), graded the same way over each task, and untested too when its `task_numbers` (the suffix `.task_numbers`, which pick the task files the review reads) are not the `n` of those tasks in order."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Mapping

from agent_tools.claims import issue_body
from agent_tools.delivery import lane_rule


NON_CODE_KINDS: tuple[str, ...] = ("evidence", "human", "note")


def _no_drops(results: Mapping[str, object]) -> tuple[dict, ...]:
    return ()


@dataclass(frozen=True)
class Grader:
    outcomes: tuple[str, ...]
    grade: Callable[[Mapping[str, object]], str]
    drops: Callable[[Mapping[str, object]], tuple[dict, ...]] = _no_drops
    names: Callable[[Mapping[str, object]], tuple[dict, ...]] = _no_drops


def _names(text: str, cid: str) -> bool:
    """Whether `cid` occurs in `text` with no ASCII letter, digit or underscore right before or after it."""
    start = text.find(cid)
    while start >= 0:
        end = start + len(cid)
        around = [text[start - 1] if start else "", text[end] if end < len(text) else ""]
        if not any(ch.isascii() and (ch.isalnum() or ch == "_") for ch in around):
            return True
        start = text.find(cid, start + 1)
    return False


def _refs(text: str) -> list[tuple[str, int]]:
    """Each finding name `<step>:<n>` in `text`: a step name with a lowercase letter, and a place of 1 or more.

    A place too long to be one reads as 0."""
    refs = []
    for place, ch in enumerate(text):
        if ch != ":" or text[place + 1:place + 2] not in tuple("123456789"):
            continue
        start, end = place, place + 1
        while start and (text[start - 1] in "-0123456789" or "a" <= text[start - 1] <= "z"):
            start -= 1
        while text[end:end + 1] != "" and text[end] in "0123456789":
            end += 1
        if any("a" <= c <= "z" for c in text[start:place]):
            refs.append((text[start:place], int(text[place + 1:end]) if end - place <= 10 else 0))
    return refs


def _restates_a_finding(text: str) -> bool:
    return bool(_refs(text))


def _kinds(acceptance: object) -> dict[str, object]:
    """Each criterion id and its kind; an id declared with two kinds has none, so its findings are kept."""
    if not isinstance(acceptance, list):
        return {}
    kinds: dict[str, object] = {}
    for c in acceptance:
        if isinstance(c, Mapping) and isinstance(c.get("id"), str) and c["id"].strip():
            kinds[c["id"]] = c.get("kind") if kinds.setdefault(c["id"], c.get("kind")) == c.get("kind") else None
    return kinds


def _named(finding: Mapping[str, object], kinds: Mapping[str, object]) -> list[str]:
    texts = [finding[m] for m in ("restates", "summary") if isinstance(finding.get(m), str)]
    return [cid for cid in kinds if any(_names(text, cid) for text in texts)]


def _own(finding: Mapping[str, object], kinds: Mapping[str, object]) -> list[str]:
    """The criteria a finding of kind `other`, restating none, names in `restates` or `summary`.

    Empty unless every one named is a non-code criterion."""
    restates = finding.get("restates")
    if finding.get("kind", "other") != "other" or (isinstance(restates, str) and _restates_a_finding(restates)):
        return []
    named = _named(finding, kinds)
    return named if all(kinds[cid] in NON_CODE_KINDS for cid in named) else []


def visible_rounds(rounds: object, continues: int) -> object:
    """The `run.rounds` a decision sees once `continues` `continued` events have been walked: the entries with a
    `from` (the ordinal of the continue that recorded the round) at or below `continues` and no `until` (the ordinal
    of the continue that rewound past it) at or below it, as `{"round", "findings"}`. An entry with neither member
    is always visible; anything but a list is returned as it is."""
    if not isinstance(rounds, list):
        return rounds
    seen = [r for r in rounds if not isinstance(r, Mapping) or (
        r.get("from", 0) <= continues and (r.get("until") is None or continues < r["until"]))]
    return [{"round": r["round"], "findings": r["findings"]} if isinstance(r, Mapping) and "from" in r else r
            for r in seen]


def _earlier(results: Mapping[str, object], step: str, place: int) -> object:
    """The finding `<step>:<place>` names, `None` when no recorded one: `round-<k>` is the `run.rounds` entry
    numbered `k`, any other step reads `<step>.findings`; a round number too long to be one is not known."""
    rounds = results.get("run.rounds")
    if step.startswith("round-") and step[6:].isdecimal() and isinstance(rounds, list):
        if len(step) > 16:
            return None
        k = int(step[6:])
        entry = rounds[k - 1] if 1 <= k <= len(rounds) else None
        earlier = entry.get("findings") if isinstance(entry, Mapping) and entry.get("round") == k else None
    else:
        earlier = results.get(f"{step}.findings")
    return earlier[place - 1] if isinstance(earlier, list) and 1 <= place <= len(earlier) else None


def _about(finding: Mapping[str, object], results: Mapping[str, object], kinds: Mapping[str, object]) -> list[str]:
    """The criteria a finding is dropped for, none when it is kept: its own (`_own`), or, when it restates findings
    (kind `other` only, naming no code criterion itself), those of each finding it restates that `results` holds
    and `_own` drops."""
    restates = finding.get("restates")
    refs = _refs(restates) if isinstance(restates, str) else []
    if not refs:
        return _own(finding, kinds)
    if any(kinds[cid] not in NON_CODE_KINDS for cid in _named(finding, kinds)):
        return []
    found: list[str] = []
    for step, place in refs:
        original = _earlier(results, step, place)
        about = _own(original, kinds) if isinstance(original, Mapping) else []
        if finding.get("kind", "other") != "other" or not about:
            return []
        found += [cid for cid in about if cid not in found]
    return found


def dropped(results: Mapping[str, object]) -> tuple[dict, ...]:
    """Each finding of a step with a `.verdict` in `results` that is dropped, as `<step>:<place>` and its criteria;
    the findings of a step without one (a settled step reads the earlier reviews that way) only resolve `restates`."""
    kinds = _kinds(results.get("implement.acceptance"))
    found = []
    for path, value in results.items():
        step = path[:-len(".findings")]
        if not path.endswith(".findings") or not isinstance(value, list) or f"{step}.verdict" not in results:
            continue
        for place, finding in enumerate(value, 1):
            about = _about(finding, results, kinds) if isinstance(finding, Mapping) else []
            if about:
                found.append({"finding": f"{step}:{place}", "criteria": about})
    return tuple(found)


def _kept(results: Mapping[str, object]) -> dict[str, object]:
    """A copy of `results` whose `.findings` lists omit the findings `dropped` lists."""
    kinds = _kinds(results.get("implement.acceptance"))
    return {path: [f for f in value if not (isinstance(f, Mapping) and _about(f, results, kinds))]
            if path.endswith(".findings") and isinstance(value, list) else value
            for path, value in results.items()}


def _own_findings(results: Mapping[str, object]) -> object:
    """The findings of the step whose `.verdict` the results hold (the first), `None` when none."""
    path = next((p for p in results if p.endswith(".verdict")), None)
    return None if path is None else results.get(f"{path[:-len('.verdict')]}.findings")


def restated(results: Mapping[str, object]) -> tuple[dict, ...]:
    """Each kept, blocking finding of the graded re-review (the step of the first `.verdict`) that restates a known
    earlier finding, as `{"finding": "<step>:<place>", "restates": <ref>, "file", "summary"}`; places number the
    stored list, and a ref is known when `_earlier` resolves it and its step is not the re-review itself."""
    path = next((p for p in results if p.endswith(".verdict")), None)
    step = "" if path is None else path[:-len(".verdict")]
    findings = results.get(f"{step}.findings")
    kinds = _kinds(results.get("implement.acceptance"))
    found = []
    for place, finding in enumerate(findings if isinstance(findings, list) else [], 1):
        if not isinstance(finding, Mapping) or _about(finding, results, kinds) or not _blocking([finding]):
            continue
        text = finding.get("restates")
        known = [f"{s}:{n}" for s, n in (_refs(text) if isinstance(text, str) else [])
                 if s != step and isinstance(_earlier(results, s, n), Mapping)]
        if known:
            found.append({"finding": f"{step}:{place}", "restates": known[0],
                          "file": finding.get("file") or "", "summary": finding.get("summary") or ""})
    return tuple(found)


def _toy_tally(results: Mapping[str, object]) -> str:
    return "accept" if all(value == "approve" for value in results.values()) else "revise"


def _review_capability(results: Mapping[str, object]) -> str:
    capabilities = results.get("contract.capabilities")
    if not isinstance(capabilities, Mapping):
        return "clear"
    for name in ("review.code", "review.plan"):
        entry = capabilities.get(name)
        if isinstance(entry, Mapping) and entry.get("state") == "blocked":
            return "blocked"
    return "clear"


def _blank(value: object) -> bool:
    return not isinstance(value, str) or not value.strip()


def _suffixed(results: Mapping[str, object], suffix: str) -> object:
    return next((value for path, value in results.items() if path.endswith(suffix)), None)


def _blocking(findings: object) -> list[Mapping[str, object]]:
    if not isinstance(findings, list):
        return []
    return [f for f in findings if isinstance(f, Mapping) and f.get("severity") != "minor"]


def _absent(verdict: object, findings: object) -> bool:
    return verdict not in ("pass", "findings") or not isinstance(findings, list)


def _unusable(findings: object) -> bool:
    return any(_blank(f.get("file")) and _blank(f.get("failing_input")) for f in _blocking(findings))


def _ungraded(criteria: object, graded: object) -> list[object]:
    entries = [g for g in graded if isinstance(g, Mapping)] if isinstance(graded, list) else []
    missing = []
    for criterion in criteria if isinstance(criteria, list) else []:
        if not isinstance(criterion, Mapping) or criterion.get("kind") != "code":
            continue
        met = any(g.get("id") == criterion.get("id") and g.get("met") is True
                  and not _blank(g.get("evidence")) for g in entries)
        if not met:
            missing.append(criterion.get("id"))
    return missing


def _tally(results: Mapping[str, object], review: str, independent: str, *,
           absent: str, escalates: bool) -> str:
    results = _kept(results)
    verdict, findings = results.get(f"{review}.verdict"), results.get(f"{review}.findings")
    if _absent(verdict, findings):
        return absent
    if _unusable(findings):
        return "unusable"
    if escalates and results.get(f"{review}.escalate") is True:
        return "escalate"
    if results.get(f"{independent}.verdict") not in ("pass", "findings", "none"):
        return "codex-unavailable"
    ungraded = _ungraded(results.get("implement.acceptance"), results.get(f"{review}.acceptance"))
    if _blocking(findings) or ungraded or _blocking(results.get(f"{independent}.findings")):
        return "findings"
    return "clean"


def _implemented(results: Mapping[str, object], *, criteria_free: bool) -> str:
    if results.get("implement.ineligible") is True:
        return "ineligible"
    if (results.get("implement.status") != "done" or _blank(results.get("implement.start_head"))
            or _blank(results.get("implement.commit"))):
        return "task"
    acceptance = results.get("implement.acceptance")
    if not isinstance(acceptance, list) or not (acceptance or criteria_free):
        return "task"
    return "full" if results.get("implement.sensitive") is True else "lite"


def _direct_implemented(results: Mapping[str, object]) -> str:
    return _implemented(results, criteria_free=False)


def _outline_implemented(results: Mapping[str, object]) -> str:
    return _implemented(results, criteria_free=True)


def _direct_lite_tally(results: Mapping[str, object]) -> str:
    return _tally(results, "lite-review", "lite-independent", absent="no-review", escalates=True)


def _direct_escalated_tally(results: Mapping[str, object]) -> str:
    return _tally(results, "escalated", "lite-independent", absent="unusable", escalates=False)


def _direct_full_tally(results: Mapping[str, object]) -> str:
    return _tally(results, "full-review", "full-independent", absent="no-review", escalates=False)


def _direct_fixed(results: Mapping[str, object]) -> str:
    return "done" if _suffixed(results, ".status") == "done" else "not-done"


def _slice_built(results: Mapping[str, object]) -> str:
    """`done` when the build is a done one with a start head and a commit (equal when the change already existed)
    and names the commit that `holds` the change."""
    done = slice_done(_suffixed(results, ".status"), _suffixed(results, ".start_head"), _suffixed(results, ".commit"),
                      _suffixed(results, ".holds"))
    return "done" if done else "not-done"


def slice_done(status: object, start_head: object, commit: object, holds: object) -> bool:
    """Whether a slice's build entry is a done one: the one test of `slice-built` and of the one-builder record."""
    return status == "done" and not any(_blank(member) for member in (start_head, commit, holds))


def _direct_settled(results: Mapping[str, object]) -> str:
    results = _kept(results)
    verdict, findings = _suffixed(results, ".verdict"), _own_findings(results)
    if _absent(verdict, findings):
        return "findings"
    if _unusable(findings):
        return "unusable"
    return "findings" if _blocking(findings) else "clean"


def _round_settled(results: Mapping[str, object]) -> str:
    """`direct-settled`, except that an absent reply is `unusable` and a blocking finding that `restated` names
    (decided after the drops) is `restated`, before `findings`."""
    kept = _kept(results)
    verdict, findings = _suffixed(kept, ".verdict"), _own_findings(kept)
    if _absent(verdict, findings) or _unusable(findings):
        return "unusable"
    if restated(results):
        return "restated"
    return "findings" if _blocking(findings) else "clean"


def _plan_settled(results: Mapping[str, object]) -> str:
    """`direct-settled`, except that a `findings` verdict naming no finding at all is `unusable`, never `clean`."""
    if _suffixed(results, ".verdict") == "findings" and _own_findings(results) == []:
        return "unusable"
    return _direct_settled(results)


def _verify_fixed(results: Mapping[str, object]) -> str:
    unrelated = results.get("fix.unrelated")
    if isinstance(unrelated, Mapping) and not _blank(unrelated.get("test")) and not _blank(unrelated.get("evidence")):
        return "unrelated"
    return _direct_fixed(results)


def _failed_only(results: Mapping[str, object]) -> bool:
    """True when the verified-tree run can narrow to the failed checks after a reviewed fix.

    That holds when the round is clean, every row is `pass`, `fail` or `skipped` with no `no_slot`,
    and at least one row fails. The fix need not be whitespace-only and carries no attestation:
    `verified_tree` decides what to run from the stored results and the pre-fix head (issue 2062)."""
    rows = results.get("round.results")
    if results.get("round.clean") is not True or not isinstance(rows, list):
        return False
    if not all(isinstance(r, Mapping) and r.get("status") in ("pass", "fail", "skipped")
               and r.get("no_slot") is not True for r in rows):
        return False
    return any(r.get("status") == "fail" for r in rows)


def _verify_narrowing(results: Mapping[str, object]) -> str:
    findings = _suffixed(results, ".findings")
    if not isinstance(findings, list) or any(
            not isinstance(f, Mapping) or f.get("severity") != "minor" for f in findings):
        return "unusable" if _unusable(findings) else "findings"
    return "rerun-failed-only" if _failed_only(results) else "rerun-all"


def _lane_rule(results: Mapping[str, object]) -> str:
    return lane_rule.choose(results.get("issue.body"), marked=results.get("issue.marked") is not False,
                            lane_paths=results.get("issue.lane_paths")).lane


def _blank_list(value: object) -> bool:
    """Whether `value` is a list of strings that are all blank (an empty list too)."""
    return isinstance(value, list) and all(isinstance(item, str) and not item.strip() for item in value)


def _unprefixed(name: str) -> str:
    """`name` without leading `./` segments."""
    while name.startswith("./"):
        name = name[2:]
    return name


def _plan_review_gate(results: Mapping[str, object]) -> str:
    """`skip` only for a run that recorded `plan-review` as exactly true, an outline with no non-blank question or risk,
    and no slice file or path of the rendered text (line references dropped) under a lane path set; anything else, an
    absent or malformed value included, is `review`. Lane paths are None when the project declares none (they match
    nothing); any other value that is not a non-empty mapping of lists of str (`{}`, a declaration the reader refused)
    reads as a review."""
    trials, files, text = results.get("run.trials"), results.get("outline-read.files"), results.get("outline-read.text")
    lane_paths = results.get("issue.lane_paths")
    if not (isinstance(trials, Mapping) and trials.get("plan-review") is True):
        return "review"
    if not (_blank_list(results.get("outline-read.questions")) and _blank_list(results.get("outline-read.risks"))):
        return "review"
    if not (isinstance(files, list) and all(isinstance(name, str) for name in files) and isinstance(text, str)):
        return "review"
    if lane_paths is None:
        return "skip"
    if not (isinstance(lane_paths, Mapping) and lane_paths and all(
            isinstance(v, (list, tuple)) and all(isinstance(e, str) for e in v) for v in lane_paths.values())):
        return "review"
    named = (_unprefixed(name) for name in files)
    return "review" if any(
        lane_rule.under(path, lane_paths) is not None for path in (*named, *lane_rule.planning_paths(text))) else "skip"


def _look_marked(results: Mapping[str, object]) -> str:
    return "unmarked" if results.get("issue.marked") is False else "marked"


LOOK_ROUTE_STOPS = ("look", "look-approve", "look-fix", "look-fix-review", "look-checks", "look-checks-fix", "look-checks-fix-review", "checks",
                    "checks-fix", "checks-fix-review", "sync", "sync-fix", "sync-review", "verify", "verify-unrelated", "verify-fix", "verify-fix-review")


def _look_answer(results: Mapping[str, object]) -> str:
    if results.get("run.answered") in LOOK_ROUTE_STOPS and not results.get("answer-placed.read"):
        return "answer"
    answer = results.get("reread.answer")
    if answer not in ("changes", "fix"):
        return "unanswered"
    return "wordless" if _blank(results.get("reread.words")) else str(answer)


def _look_reviewed(results: Mapping[str, object]) -> str:
    findings = _suffixed(results, ".findings")
    return "clear" if _suffixed(results, ".verdict") == "pass" and isinstance(findings, list) and not _blocking(findings) else "findings"


def _integer(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _outline_mapped(results: Mapping[str, object]) -> str:
    slices, criteria = _suffixed(results, ".slices"), _suffixed(results, ".criteria")
    text = _suffixed(results, ".issue_text")
    if not isinstance(slices, list) or not isinstance(criteria, list) or not isinstance(text, str):
        return "unmapped"
    text = text.partition("\n")[2]  # the first line is the issue's title: only the body holds its criteria
    if not all(isinstance(s, Mapping) and _integer(s.get("n")) for s in slices):
        return "unmapped"
    if [s["n"] for s in slices] != list(range(1, len(slices) + 1)):
        return "unmapped"
    if not all(isinstance(c, Mapping) and not _blank(c.get("id")) and _integer(c.get("slice"))
               and 1 <= c["slice"] <= len(slices) for c in criteria):
        return "unmapped"
    ids = [c["id"].upper() for c in criteria]
    wanted = {issue_body.ac_id(c) for c in issue_body.acceptance_criteria(text)}
    # An id of the issue's own `AC<n>` shape must be one of its criteria; any other id is the plan's own.
    issue_shaped = {i for i in ids if issue_body.is_issue_id(i)}
    return "mapped" if len(set(ids)) == len(ids) and issue_shaped == wanted else "unmapped"


def _outline_proven(results: Mapping[str, object]) -> str:
    slices = _suffixed(results, ".slices")
    if not isinstance(slices, list) or not slices:
        return "unproven"
    return "proven" if all(isinstance(s, Mapping) and not _blank(s.get("test")) and not _blank(s.get("assertion"))
                           for s in slices) else "unproven"


def part_problems(parts: object, label: str = "part") -> list[str]:
    """What keeps `parts` (an outline's slices or a plan's tasks) from being tested: one phrase for each part that lacks
    a non-blank `decided_in` or `extends` or a string `expensive_reason` (an empty one counts), or the one phrase that
    `parts` is no list."""
    if not isinstance(parts, list):
        return ["the parts are no list"]
    problems = []
    for index, part in enumerate(parts, 1):
        name = f"{label} {part.get('n', index)}" if isinstance(part, Mapping) else f"{label} {index}"
        if not isinstance(part, Mapping):
            problems.append(f"{name} is no record")
            continue
        problems += [f"{name} lacks {field}" for field in ("decided_in", "extends") if _blank(part.get(field))]
        if not isinstance(part.get("expensive_reason"), str):
            problems.append(f"{name} lacks expensive_reason")
    return problems


def plan_problems(tasks: object, numbers: object) -> list[str]:
    """`part_problems` of a plan's `tasks`, and one phrase when `numbers` (the `task_numbers` that pick the task files
    the review reads) are not the `n` of those tasks, in order: the fields are graded on the files that are reviewed."""
    problems = part_problems(tasks, "task")
    if isinstance(tasks, list) and numbers != [task.get("n") if isinstance(task, Mapping) else None for task in tasks]:
        problems.append("task_numbers are not the n of the tasks, in order")
    return problems


def _outline_tested(results: Mapping[str, object]) -> str:
    return "untested" if part_problems(_suffixed(results, ".slices")) else "tested"


def _plan_tested(results: Mapping[str, object]) -> str:
    problems = plan_problems(_suffixed(results, ".tasks"), _suffixed(results, ".task_numbers"))
    return "untested" if problems else "tested"


PROVE_STOPS = ("test-passes", "prove-unresolved")
BUILD_ROUTE_STOPS = ("task", "test-passes", "prove-unresolved", "direct-review", "direct-fix", "split-slice")


def _prove_gate(results: Mapping[str, object]) -> str:
    stopped, verdict = results.get("run.stopped"), results.get("prove.verdict")
    answer = stopped in PROVE_STOPS or results.get("run.answered") == "task" or (stopped == "task" and verdict == "error")
    return "answer" if answer else "resolve" if verdict == "error" and results.get("prove.named") else "stop"


def _verify_answered(results: Mapping[str, object]) -> str:
    read, answered = _suffixed(results, ".read"), results.get("run.answered")
    if isinstance(read, bool):
        return "stop" if read else "answer"
    verify = answered in ("verify", "verify-unrelated", "verify-fix", "verify-fix-review") and not results.get("run.rounds")
    return "answer" if verify or (answered in BUILD_ROUTE_STOPS and answered == results.get("run.stopped")) else "stop"


def _prove_accepted(results: Mapping[str, object]) -> str:
    head = _suffixed(results, ".commit")
    held = results.get("run.answered") and not _blank(head) and head == _suffixed(results, ".start_head")
    return "accepted" if held and not _blank(_suffixed(results, ".notes")) else "refused"


def _stop_names(grade: Callable[[Mapping[str, object]], str]) -> Callable[[Mapping[str, object]], tuple[dict, ...]]:
    """`names` of a gate whose one `.named` input (`prove.named`, `round.named`) holds restated findings, named for `stop` and `resolve`."""
    def names(results: Mapping[str, object]) -> tuple[dict, ...]:
        named = next((v for k, v in results.items() if k.endswith(".named")), None)
        return tuple(o for o in named if isinstance(o, dict) and set(o) == {"finding", "restates"}) if grade(results) in ("stop", "resolve") and isinstance(named, list) else ()
    return names


GRADERS: Mapping[str, Grader] = {
    "toy-tally": Grader(("accept", "revise"), _toy_tally),
    "review-capability": Grader(("clear", "blocked"), _review_capability),
    "direct-implemented": Grader(("ineligible", "task", "lite", "full"), _direct_implemented),
    "outline-implemented": Grader(("ineligible", "task", "lite", "full"), _outline_implemented),
    "direct-lite-tally": Grader(("no-review", "unusable", "escalate", "codex-unavailable", "findings", "clean"),
                                _direct_lite_tally, drops=dropped),
    "direct-escalated-tally": Grader(("unusable", "codex-unavailable", "findings", "clean"), _direct_escalated_tally, drops=dropped),
    "direct-full-tally": Grader(("no-review", "unusable", "codex-unavailable", "findings", "clean"), _direct_full_tally, drops=dropped),
    "direct-fixed": Grader(("done", "not-done"), _direct_fixed),
    "slice-built": Grader(("done", "not-done"), _slice_built),
    "direct-settled": Grader(("unusable", "findings", "clean"), _direct_settled, drops=dropped),
    "direct-round-settled": Grader(("unusable", "restated", "findings", "clean"), _round_settled, drops=dropped, names=restated),
    "plan-settled": Grader(("unusable", "findings", "clean"), _plan_settled),
    "verify-fixed": Grader(("unrelated", "not-done", "done"), _verify_fixed),
    "verify-narrowing": Grader(("unusable", "findings", "rerun-failed-only", "rerun-all"), _verify_narrowing),
    "lane-rule": Grader(("direct", "standard"), _lane_rule),
    "plan-review-gate": Grader(("review", "skip"), _plan_review_gate),
    "look-marked": Grader(("marked", "unmarked"), _look_marked),
    "look-answer": Grader(("changes", "fix", "wordless", "unanswered", "answer"), _look_answer),
    "look-reviewed": Grader(("clear", "findings"), _look_reviewed),
    "prove-gate": Grader(("stop", "answer", "resolve"), _prove_gate, names=_stop_names(_prove_gate)),
    "verify-answered": Grader(("stop", "answer"), _verify_answered, names=_stop_names(_verify_answered)),
    "prove-accepted": Grader(("accepted", "refused"), _prove_accepted),
    "outline-mapped": Grader(("mapped", "unmapped"), _outline_mapped),
    "outline-proven": Grader(("proven", "unproven"), _outline_proven),
    "outline-tested": Grader(("tested", "untested"), _outline_tested),
    "plan-tested": Grader(("tested", "untested"), _plan_tested),
}
