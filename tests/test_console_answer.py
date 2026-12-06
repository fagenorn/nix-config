"""The console answers a decision prompt on the tracker and marks the item answered at once (#862).

Run: just agent-workflow-tests
"""
import json
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.claims import forge_markers as fm
from agent_tools.console import answer, inbox, service, view
from agent_tools.system import forge_api
from agent_tools.system.forge_api import ForgeError
from agent_tools.verification import verify_answer

from . import console_test_support as support
from .forge_world import NETWORK_DOWN as DIAL_FAILURE, ForgeWorld
from .test_console_inbox import ac_body, act, approve, ask, held_issue
from .test_console_tracker import Scripted
from .test_forge_owner_action import ISSUE, QUESTIONS, SLUG, box_body, comment
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

C = 6803141410
QS = [{"question": q["question"], "options": q["options"]} for q in QUESTIONS]
STATE = ["api", f"repos/{SLUG}/issues/{ISSUE}"]
COMMENTS = ["api", "--paginate", "--slurp", f"repos/{SLUG}/issues/{ISSUE}/comments?per_page=100"]


def patches(world):
    return [argv for argv in world.argvs("gh") if "-X" in argv]


class TickOnTrackerTest(unittest.TestCase):
    def setUp(self):
        self.world = ForgeWorld(self)
        self.world.respond_json("gh", STATE, {"number": ISSUE, "state": "open"})

    def test_a_tick_edits_exactly_the_chosen_boxes_as_the_owner(self):
        self.world.comment_store(SLUG, ISSUE, [comment(C, box_body())])
        answer.tick_on_tracker(SLUG, ISSUE, C, QS, [1, 0])
        ticked = box_body(ticks={(0, 1), (1, 0)})
        self.assertEqual(self.world.stored()[0]["body"], ticked)
        self.assertEqual(self.world.argvs("gh"), [
            STATE, COMMENTS,
            ["api", "-X", "PATCH", f"repos/{SLUG}/issues/comments/{C}", "-f", "body=" + ticked]])
        self.assertTrue(all(call["token_visible"] is False for call in self.world.calls()))

    def test_a_closed_parent_is_refused_and_never_edited(self):
        self.world.comment_store(SLUG, ISSUE, [comment(C, box_body())])
        self.world.respond_json("gh", STATE, {"number": ISSUE, "state": "closed"})
        with self.assertRaises(answer.Refused) as caught:
            answer.tick_on_tracker(SLUG, ISSUE, C, QS, [1, 0])
        self.assertEqual(str(caught.exception), answer.CLOSED)
        self.assertEqual(self.world.argvs("gh"), [STATE])
        self.assertEqual(self.world.stored()[0]["body"], box_body())

    def test_an_unreadable_parent_is_a_payload_error(self):
        self.world.comment_store(SLUG, ISSUE, [comment(C, box_body())])
        for value in ([], {"number": ISSUE}, {"state": 1}):
            with self.subTest(value=value):
                self.world.respond_json("gh", STATE, value)
                with self.assertRaises(ForgeError) as caught:
                    answer.tick_on_tracker(SLUG, ISSUE, C, QS, [1, 0])
                self.assertEqual(caught.exception.code, "payload_invalid")
        self.assertEqual(patches(self.world), [])

    def test_an_ended_untrusted_or_missing_prompt_is_refused_and_never_edited(self):
        table = {
            "ended": [comment(C, box_body()), comment(C + 1, fm.end_body(C, "resolved"))],
            "untrusted": [comment(C, box_body(), association="NONE")],
            "missing": [comment(C + 5, box_body())],
            "another kind": [comment(C, fm.render(
                "claim", {"issue": str(ISSUE), "reason": "decision", "holder": "h1/b1"}, "Claimed."))],
        }
        for name, comments in table.items():
            with self.subTest(name):
                self.world.comment_store(SLUG, ISSUE, comments)
                with self.assertRaises(answer.Refused) as caught:
                    answer.tick_on_tracker(SLUG, ISSUE, C, QS, [1, 0])
                self.assertEqual(str(caught.exception), answer.GONE)
                self.assertEqual(patches(self.world), [])

    def test_a_changed_prompt_is_refused(self):
        self.world.comment_store(SLUG, ISSUE, [comment(C, box_body())])
        changed = [dict(QS[0], options=[QS[0]["options"][0], "Run it on host three."]), QS[1]]
        with self.assertRaises(answer.Refused) as caught:
            answer.tick_on_tracker(SLUG, ISSUE, C, changed, [1, 0])
        self.assertEqual(str(caught.exception), answer.CHANGED)
        self.assertEqual(patches(self.world), [])

    def test_an_answered_prompt_is_refused(self):
        self.world.comment_store(SLUG, ISSUE, [comment(C, box_body(ticks={(0, 0), (1, 0)}))])
        with self.assertRaises(answer.Refused) as caught:
            answer.tick_on_tracker(SLUG, ISSUE, C, QS, [1, 0])
        self.assertEqual(str(caught.exception), answer.ALREADY)
        self.assertEqual(patches(self.world), [])

    def test_a_prompt_already_ticked_with_the_same_choices_is_left_alone(self):
        ticked = box_body(ticks={(0, 1), (1, 0)})
        self.world.comment_store(SLUG, ISSUE, [comment(C, ticked)])
        self.assertIs(answer.tick_on_tracker(SLUG, ISSUE, C, QS, [1, 0]), False)
        self.assertEqual(patches(self.world), [])
        self.assertEqual(self.world.stored()[0]["body"], ticked)

    def test_a_refused_edit_raises_the_forge_error_and_changes_nothing(self):
        self.world.comment_store(SLUG, ISSUE, [comment(C, box_body())], fail_once=["edit"])
        with self.assertRaises(ForgeError) as caught:
            answer.tick_on_tracker(SLUG, ISSUE, C, QS, [1, 0])
        self.assertEqual(caught.exception.code, "gh_failed")
        self.assertEqual(self.world.stored()[0]["body"], box_body())


def node(number, comment_id, body):
    return {"__typename": "Issue", "number": number, "issueDependenciesSummary": {"blocking": 0},
            "blocking": {"totalCount": 0, "nodes": []}, "blockedBy": {"totalCount": 0, "nodes": []},
            "comments": {"totalCount": 1, "nodes": [{
                "fullDatabaseId": str(comment_id), "body": body, "authorAssociation": "OWNER",
                "updatedAt": "2026-11-10T09:00:00Z"}]}}


def items(number, comment_id, body):
    return inbox.items_from_node("owner/p00", SLUG, node(number, comment_id, body))


ITEM = items(ISSUE, C, box_body())[0]
TICKED = items(ISSUE, C, box_body(ticks={(0, 1), (1, 0)}))[0]
ANSWERED = items(ISSUE, C + 1, box_body(ticks={(0, 0), (1, 0)}))[0]
CONFLICT = items(8, C + 2, fm.render(
    "owner-action", {"issue": "8", "reason": "conflict", "holder": "h1/b1"},
    "This pull request conflicts with its base.", "- Merge conflict in flake.lock"))[0]


def view_of(svc):
    return json.loads(svc.view_bytes)


class FakeClock:
    """A clock the tests move: `sleep` adds to `now` and records the wait."""

    def __init__(self):
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def dropped():
    return ForgeError("gh_failed", DIAL_FAILURE, transient=True)


class RetryTest(unittest.TestCase):
    def setUp(self):
        self.clk = FakeClock()
        self.retries = []

    def run_retries(self, write, sleep=None):
        return answer.with_retries(write, clock=self.clk, sleep=sleep or self.clk.sleep,
                                   on_retry=lambda attempt, error: self.retries.append((attempt, error)))

    def failing(self, advance=0.0, until=None):
        raised, calls = [], []

        def write():
            calls.append(1)
            self.clk.now += advance
            if until is not None and self.clk.now >= until:
                return
            raised.append(dropped())
            raise raised[-1]
        return write, raised, calls

    def test_a_network_failure_is_retried_on_the_backoff_and_then_succeeds(self):
        raised, calls = [], []

        def write():
            calls.append(1)
            if len(calls) < 3:
                raised.append(dropped())
                raise raised[-1]
        self.assertIsNone(self.run_retries(write))
        self.assertEqual(len(calls), 3)
        self.assertEqual(self.clk.slept, [1.0, 2.0])
        self.assertEqual([attempt for attempt, _ in self.retries], [1, 2])
        for (_, error), expected in zip(self.retries, raised):
            self.assertIs(error, expected)

    def test_a_lasting_network_failure_ends_within_the_budget_with_the_last_error(self):
        write, raised, calls = self.failing()
        with self.assertRaises(ForgeError) as caught:
            self.run_retries(write)
        self.assertIs(caught.exception, raised[5])
        self.assertEqual(len(calls), 6)
        self.assertEqual(self.clk.slept, [1.0, 2.0, 4.0, 8.0, 10.0])
        self.assertLessEqual(self.clk.now - 1000.0, answer.RETRY_BUDGET_SECONDS)

    def test_the_budget_counts_the_time_each_attempt_takes(self):
        write, _, calls = self.failing(advance=10.0)
        with self.assertRaises(ForgeError):
            self.run_retries(write)
        self.assertEqual(len(calls), 3)
        self.assertEqual(self.clk.slept, [1.0, 2.0])

    def test_the_last_wait_is_cut_to_leave_time_for_the_last_try(self):
        write, _, calls = self.failing(advance=0.25)
        with self.assertRaises(ForgeError):
            self.run_retries(write)
        self.assertEqual(len(calls), 6)
        self.assertEqual(self.clk.slept, [1.0, 2.0, 4.0, 8.0, 8.75])
        self.assertEqual(self.clk.now, 1025.25)

    def test_a_network_back_after_twenty_seconds_is_caught_by_the_last_try(self):
        write, _, calls = self.failing(advance=0.25, until=1020.0)
        self.assertIsNone(self.run_retries(write))
        self.assertEqual(len(calls), 6)
        self.assertEqual(self.clk.slept, [1.0, 2.0, 4.0, 8.0, 8.75])

    def test_a_slow_attempt_spends_the_budget_and_runs_no_call_past_it(self):
        timeouts, runs = [], []

        def run(argv, *, timeout, **kwargs):
            timeouts.append(timeout)
            runs.append(1)
            if len(runs) <= 2:
                self.clk.now += 12.0
                return subprocess.CompletedProcess(argv, 0, "{}", "")
            self.clk.now += timeout
            raise subprocess.TimeoutExpired(argv, timeout)
        writes = []

        def write():
            writes.append(1)
            forge_api.run_gh(["api", "a"])
            forge_api.run_gh(["api", "b"])
            forge_api.run_gh(["api", "-X", "PATCH", "c"])
        with mock.patch.object(forge_api.subprocess, "run", run):
            with self.assertRaises(ForgeError) as caught:
                self.run_retries(write)
        self.assertEqual(caught.exception.code, "gh_timeout")
        self.assertEqual(timeouts, [30.0, 18.0, 6.0])
        self.assertEqual(self.clk.now, 1030.0)
        self.assertEqual(len(writes), 1)
        self.assertEqual(self.clk.slept, [])

    def test_a_failure_that_is_not_transient_is_raised_at_once(self):
        for error in (ForgeError("gh_failed", "gh: Not Found (HTTP 404)"),
                      ForgeError("gh_missing", "No such file"), answer.Refused(answer.CHANGED),
                      RuntimeError("boom")):
            with self.subTest(error=repr(error)):
                self.clk = FakeClock()
                self.retries = []
                calls = []

                def write():
                    calls.append(1)
                    raise error
                with self.assertRaises(type(error)) as caught:
                    self.run_retries(write)
                self.assertIs(caught.exception, error)
                self.assertEqual(len(calls), 1)
                self.assertEqual(self.clk.slept, [])
                self.assertEqual(self.retries, [])

    def test_a_sleep_that_reports_a_stop_ends_the_retries(self):
        write, _, calls = self.failing()
        slept = []

        def stop(seconds):
            slept.append(seconds)
            return True
        with self.assertRaises(ForgeError):
            self.run_retries(write, sleep=stop)
        self.assertEqual(len(calls), 1)
        self.assertEqual(slept, [1.0])


class WordsTest(unittest.TestCase):
    def test_each_failure_reads_as_a_plain_sentence(self):
        table = [
            (ForgeError("gh_failed", DIAL_FAILURE, transient=True), answer.NETWORK_DOWN),
            (ForgeError("gh_timeout", "api repos/o/r/issues/1"), answer.NETWORK_DOWN),
            (ForgeError("gh_timeout", "deadline passed: api x"), answer.NETWORK_DOWN),
            (ForgeError("gh_failed", "gh: Server Error (HTTP 502)", transient=True), answer.FORGE_DOWN),
            (ForgeError("gh_failed", "gh: Server Error (HTTP 503)"), answer.FORGE_DOWN),
            (ForgeError("gh_failed", "gh: Forbidden (HTTP 403)"), answer.NOT_SIGNED_IN),
            (ForgeError("gh_failed", "gh: Bad credentials (HTTP 401)"), answer.NOT_SIGNED_IN),
            (ForgeError("gh_failed", "gh: Not Found (HTTP 404)"), answer.NOT_FOUND),
            (ForgeError("gh_missing", "[Errno 2] No such file or directory: 'gh'"), answer.GH_MISSING),
            (ForgeError("payload_invalid", "issue 12 has no readable state"), answer.NOT_TAKEN),
            (ForgeError("gh_failed", "gh: Validation Failed (HTTP 422)"), answer.NOT_TAKEN),
            (RuntimeError("boom"), answer.UNEXPECTED_FAILURE),
        ]
        for error, sentence in table:
            with self.subTest(error=str(error)):
                self.assertEqual(answer.tracker_words(error), sentence)

    def test_no_sentence_carries_raw_tracker_text(self):
        for name in ("NETWORK_DOWN", "FORGE_DOWN", "NOT_SIGNED_IN", "NOT_FOUND", "GH_MISSING",
                     "NOT_TAKEN", "UNEXPECTED_FAILURE"):
            for needle in ("gh_", "dial", "tcp", "socket", "HTTP", "Errno"):
                with self.subTest(name=name, needle=needle):
                    self.assertNotIn(needle, getattr(answer, name))


class AnswerServiceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Path(tmp.name) / "console" / "events.sqlite3"
        self.registry = Path(tmp.name) / "fleet" / "registry.json"
        self.ticks = []
        self.raise_ = None
        self.inside = None

    def recorder(self, *args):
        self.ticks.append(args)
        if self.inside is not None:
            self.inside()
        if self.raise_ is not None:
            raise self.raise_

    def open(self, tracker, **kwargs):
        support.write_registry(self.registry, support.entries(1))
        svc = service.ConsoleService(
            self.store, self.registry, port=0, tracker=tracker, tick=self.recorder,
            slug_of=lambda root: SLUG, activity=lambda root: time.time(), session_dirs=lambda: [],
            repo_of=lambda cwd: cwd, **kwargs)
        self.addCleanup(svc.close)
        return svc

    def keys(self, svc, section):
        return [c["key"] for i in view_of(svc)["inbox"][section] for c in i.get("checks", [i])]

    def test_an_answer_leaves_the_count_at_once_and_the_list_when_consumed(self):
        tracker = Scripted([ITEM], [TICKED], [])
        svc = self.open(tracker)
        svc.poll_tracker()
        self.assertEqual(view_of(svc)["statement"]["inbox_items"], 1)
        svc.answer("owner/p00", ITEM["key"], [1, 0])
        self.assertEqual(len(tracker.calls), 1)
        self.assertEqual(view_of(svc)["statement"]["inbox_items"], 0)
        self.assertEqual(self.keys(svc, "open"), [])
        self.assertEqual(self.keys(svc, "answered"), [ITEM["key"]])
        self.assertEqual(self.ticks, [(SLUG, ISSUE, C, ITEM["questions"], [1, 0])])
        svc.poll_tracker()
        self.assertEqual(view_of(svc)["statement"]["inbox_items"], 0)
        self.assertEqual(self.keys(svc, "open"), [])
        self.assertEqual(self.keys(svc, "answered"), [ITEM["key"]])
        svc.poll_tracker()
        self.assertEqual(self.keys(svc, "open") + self.keys(svc, "answered"), [])

    def test_a_refused_tick_appends_nothing_and_keeps_the_item_open(self):
        for error in (answer.Refused(answer.CHANGED), ForgeError("gh_failed", "HTTP 403")):
            with self.subTest(error=type(error).__name__):
                svc = self.open(Scripted([ITEM]))
                svc.poll_tracker()
                rows, version = support.log_rows(self.store), svc.version
                self.raise_ = error
                with self.assertRaises(type(error)):
                    svc.answer("owner/p00", ITEM["key"], [1, 0])
                self.assertEqual(support.log_rows(self.store), rows)
                self.assertEqual(svc.version, version)
                self.assertEqual(self.keys(svc, "open"), [ITEM["key"]])
                self.raise_ = None
                svc.answer("owner/p00", ITEM["key"], [1, 0])
                self.assertEqual(self.keys(svc, "answered"), [ITEM["key"]])
                svc.close()

    def test_an_answer_the_inbox_cannot_take_never_ticks(self):
        svc = self.open(Scripted([ITEM, ANSWERED, CONFLICT]))
        svc.poll_tracker()
        table = [
            ("owner/p00", ITEM["key"], [2, 0], answer.CHOOSE),
            ("owner/p00", ITEM["key"], [0], answer.CHOOSE),
            ("owner/p00", ITEM["key"], [True, 0], answer.CHOOSE),
            ("owner/p00", ITEM["key"], "10", answer.CHOOSE),
            ("owner/p00", ITEM["key"], (1, 0), answer.CHOOSE),
            ("owner/p00", "octo/widgets#99/1", [0, 0], answer.NOT_OPEN),
            ("owner/p00", ANSWERED["key"], [0, 0], answer.NOT_OPEN),
            ("owner/p00", CONFLICT["key"], [0], answer.NOT_OPEN),
            ("owner/p99", ITEM["key"], [1, 0], answer.NOT_OPEN),
        ]
        for project, key, choices, reason in table:
            with self.subTest(key=key, choices=choices, project=project):
                with self.assertRaises(answer.Refused) as caught:
                    svc.answer(project, key, choices)
                self.assertEqual(str(caught.exception), reason)
        self.assertEqual(self.ticks, [])

    def test_a_second_answer_while_one_is_sending_is_refused(self):
        svc = self.open(Scripted([ITEM]))
        svc.poll_tracker()
        raised = []

        def again():
            self.inside = None
            try:
                svc.answer("owner/p00", ITEM["key"], [1, 0])
            except answer.Refused as error:
                raised.append(error)

        self.inside = again
        svc.answer("owner/p00", ITEM["key"], [1, 0])
        self.assertEqual([str(e) for e in raised], [answer.SENDING])
        self.assertEqual(len(self.ticks), 1)
        self.assertEqual(self.keys(svc, "answered"), [ITEM["key"]])

    def test_a_second_answer_while_one_is_retrying_is_refused(self):
        refused = []

        def again(seconds):
            try:
                svc.answer("owner/p00", ITEM["key"], [1, 0])
            except answer.Refused as error:
                refused.append(str(error))

        svc = self.open(Scripted([ITEM]), write_sleep=again)
        svc.poll_tracker()

        def drop_once():
            self.inside = None
            raise dropped()

        self.inside = drop_once
        svc.answer("owner/p00", ITEM["key"], [1, 0])
        self.assertEqual(refused, [answer.SENDING])
        self.assertEqual(len(self.ticks), 2)
        self.assertEqual(self.keys(svc, "answered"), [ITEM["key"]])

    def test_the_next_read_of_the_ticked_prompt_appends_nothing(self):
        svc = self.open(Scripted([ITEM], [TICKED]))
        svc.poll_tracker()
        svc.answer("owner/p00", ITEM["key"], [1, 0])
        before = [row for row in support.log_rows(self.store) if row[2] == view.INBOX_CHANGED]
        self.assertEqual(len(before), 1)
        svc.poll_tracker()
        after = [row for row in support.log_rows(self.store) if row[2] == view.INBOX_CHANGED]
        self.assertEqual(after, before)

    def test_a_read_begun_before_the_answer_keeps_it_answered_and_a_later_one_is_authoritative(self):
        calls = []

        def tracker(project_id, slug, *, cancelled):
            calls.append(project_id)
            if len(calls) == 2:
                svc.answer("owner/p00", ITEM["key"], [1, 0])
            return [ITEM]

        svc = self.open(tracker)
        svc.poll_tracker()
        svc.poll_tracker()
        self.assertEqual(self.keys(svc, "answered"), [ITEM["key"]])
        self.assertEqual(view_of(svc)["statement"]["inbox_items"], 0)
        svc.poll_tracker()
        self.assertEqual(self.keys(svc, "open"), [ITEM["key"]])
        self.assertEqual(view_of(svc)["statement"]["inbox_items"], 1)
        self.assertEqual(svc._answered, {})

    def test_a_prompt_that_changed_while_sending_is_not_marked_answered(self):
        svc = self.open(Scripted([ITEM]))
        svc.poll_tracker()
        edited = {**ITEM, "questions": [{**q, "options": [o + " (edited)" for o in q["options"]]}
                                        for q in ITEM["questions"]]}

        def edit_on_tracker():
            self.inside = None
            svc._tracker = Scripted([edited])
            svc.poll_tracker()

        self.inside = edit_on_tracker
        svc.answer("owner/p00", ITEM["key"], [1, 0])
        self.assertEqual(self.keys(svc, "open"), [ITEM["key"]])
        self.assertEqual(self.keys(svc, "answered"), [])

    def test_the_tick_runs_outside_the_ingest_lock(self):
        svc = self.open(Scripted([ITEM]))
        svc.poll_tracker()
        free = []

        def probe():
            free.append(svc._ingest.acquire(blocking=False))
            if free[-1]:
                svc._ingest.release()

        self.inside = probe
        svc.answer("owner/p00", ITEM["key"], [1, 0])
        self.assertEqual(free, [True])


P = "owner/p00"
NOTE = "The login page loads, but slowly.\nSecond line: naïve ✓"
CHECKS = {n: items(n, C + n, body)[0] for n, body in (
    (7, ask()), (8, ask()), (9, ask()), (10, approve("paid")), (11, act()), (12, approve()))}
ASK7, ASK8, ASK9, PAID10, ACT11, LIVE12 = (CHECKS[n] for n in (7, 8, 9, 10, 11, 12))
ALL_CHECKS = list(CHECKS.values())


REVIEW_ISSUE = 1091
R_STATE = ["api", f"repos/{SLUG}/issues/{REVIEW_ISSUE}"]
R_COMMENTS = ["api", "--paginate", "--slurp", f"repos/{SLUG}/issues/{REVIEW_ISSUE}/comments?per_page=100"]
HUMAN_LINE = "- [ ] [human] The card looks right"


def review_body(*lines):
    return ac_body(*lines)


REVIEW_BODY = review_body("- [x] [code] A", "- [x] [code] B", HUMAN_LINE).replace(
    "## Problem\n\nx\n", "## Problem\n\nx\n- [ ] unrelated\n", 1)
REVIEW_TICKED = REVIEW_BODY.replace(HUMAN_LINE, "- [x] [human] The card looks right")
V3 = inbox.criterion_version(REVIEW_ISSUE, inbox.acceptance_criteria(REVIEW_BODY)[2])


def issue_reply(body, state="open", labels=("needs-verification",), assoc="OWNER"):
    return {"number": REVIEW_ISSUE, "state": state, "body": body,
            "labels": [{"name": n} for n in labels], "author_association": assoc}


def R_PATCH(body):
    return ["api", "-X", "PATCH", f"repos/{SLUG}/issues/{REVIEW_ISSUE}", "-f", "body=" + body]


def review_item():
    return inbox.items_from_node("owner/p00", SLUG, held_issue(REVIEW_ISSUE, REVIEW_BODY))[0]


class CheckAnswerServiceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Path(tmp.name) / "state/console/events.sqlite3"
        self.registry = Path(tmp.name) / "fleet" / "registry.json"
        self.calls = []
        self.criterion_calls = []
        self.raise_ = None
        self.inside = None

    def recorder(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        if self.inside is not None:
            self.inside()
        if self.raise_ is not None:
            raise self.raise_

    def make(self, tracker, **kwargs):
        support.write_registry(self.registry, support.entries(1))
        svc = service.ConsoleService(
            self.store, self.registry, port=0, tracker=tracker, owner_path=self.recorder,
            slug_of=lambda root: SLUG, activity=lambda root: time.time(), session_dirs=lambda: [],
            profile_dirs=lambda: [], repo_of=lambda cwd: cwd,
            branch_pattern_of=lambda repo: "issue-<num>-<slug>", **kwargs)
        self.addCleanup(svc.close)
        return svc

    def open(self, tracker):
        return self.make(tracker)

    def serve(self, items):
        svc = self.make(Scripted(items), tracker_seconds=3600)
        svc.poll_tracker()
        svc.start()
        self.headers = {"Origin": f"http://127.0.0.1:{svc.address[1]}",
                        "X-Console-Token": (self.store.parent / "page-token").read_text().strip(),
                        "Content-Type": "application/json"}
        return svc

    def keys(self, svc, section):
        return [c["key"] for i in view_of(svc)["inbox"][section] for c in i.get("checks", [i])]

    def test_passed_failed_and_note_reach_the_owner_path_unchanged(self):
        svc = self.serve([ASK7, ASK8, ASK9])
        svc.answer_check(P, ASK7["key"], "passed", ASK7["version"])
        svc.answer_check(P, ASK8["key"], "failed", ASK8["version"])
        svc.answer_check(P, ASK9["key"], "note", ASK9["version"], note=NOTE)
        body = json.dumps({"project_id": P, "key": ASK9["key"], "answer": "note", "version": ASK9["version"],
                           "note": NOTE}).encode()
        got = support.post_page(svc.address, "/api/check-answer", self.headers, body)
        self.assertEqual((got[0], got[2]), (204, b""))
        self.assertEqual(self.calls, [
            ((SLUG, 7, C + 7, "passed"), {"version": ASK7["version"], "note": None, "paid": False}),
            ((SLUG, 8, C + 8, "failed"), {"version": ASK8["version"], "note": None, "paid": False}),
            ((SLUG, 9, C + 9, "note"), {"version": ASK9["version"], "note": NOTE, "paid": False}),
            ((SLUG, 9, C + 9, "note"), {"version": ASK9["version"], "note": NOTE, "paid": False})])

    def test_a_paid_approval_without_its_typed_confirmation_is_refused(self):
        svc = self.open(Scripted([PAID10, LIVE12]))
        svc.poll_tracker()
        rows = [(PAID10, c) for c in (None, "", "Octo/widgets#10", "octo/widgets#10 ", "octo/widgets#1")]
        rows += [(LIVE12, c) for c in (None, "octo/widgets#1")]
        for item, confirm in rows:
            with self.subTest(key=item["key"], confirm=confirm):
                with self.assertRaises(answer.Refused) as caught:
                    svc.answer_check(P, item["key"], "approve", item["version"], confirm=confirm)
                self.assertEqual(str(caught.exception), answer.CONFIRM)
        bare = self.open(Scripted([{**LIVE12, "confirm": ""}]))
        bare.poll_tracker()
        with self.assertRaises(answer.Refused) as caught:
            bare.answer_check(P, LIVE12["key"], "approve", LIVE12["version"], confirm="")
        self.assertEqual(str(caught.exception), answer.CONFIRM)
        self.assertEqual(self.calls, [])
        svc.answer_check(P, PAID10["key"], "approve", PAID10["version"], confirm="octo/widgets#10")
        svc.answer_check(P, LIVE12["key"], "approve", LIVE12["version"], confirm="octo/widgets#12")
        self.assertEqual(self.calls, [
            ((SLUG, 10, C + 10, "approve"), {"version": PAID10["version"], "note": None, "paid": True}),
            ((SLUG, 12, C + 12, "approve"), {"version": LIVE12["version"], "note": None, "paid": False})])

    def test_a_paid_approval_is_excluded_from_any_multi_item_action(self):
        self.assertEqual(service.PAGE_WRITES, {"/api/looked", "/api/answer", "/api/check-answer",
                                               "/api/goal", "/api/withdraw", "/api/approve",
                                               "/api/reply", "/api/retry-manager",
                                               "/api/message", "/api/stop", "/api/round-answer",
                                               "/api/continue", "/api/exclusion", "/api/pin",
                                               "/api/signin",
                                               "/api/signin-code", "/api/signin-cancel",
                                               "/api/signin-link", "/api/account-add",
                                           "/api/account-remove", "/api/account-signout",
                                           "/api/register-project",
                                           "/api/plan-answer", "/api/plan-approve",
                                           "/api/adoption-register", "/api/adoption-merge", "/api/plan-defer",
                                           "/api/register-confirm", "/api/register-cancel",
                                       "/api/trust-check", "/api/owner-notice",
                                       "/api/owner-notice-withdraw", "/api/live-fault-withdraw", "/api/project-question",
                                       "/api/project-question-delete", "/api/activate", "/api/share-tailnet",
                                       "/api/share-colleague", "/api/share-remove", "/api/look-retry",
                                       "/api/guest-account", "/api/guest-signin-code",
                                       "/api/guest-signin-cancel",
                                       "/api/guest-account-signout",
                                       "/api/guest-account-remove", "/api/release-answer",
                                       "/api/permission-answer", "/api/host-alerts-save",
                                       "/api/host-alerts-switch", "/api/host-alerts-chats",
                                       "/api/host-alerts-test"})
        keys = [PAID10["key"], LIVE12["key"]]
        single = {"project_id": P, "key": LIVE12["key"], "answer": "approve", "version": LIVE12["version"],
                  "confirm": "octo/widgets#12"}
        several = [
            {**single, "key": keys, "confirm": "octo/widgets#10"},
            {**single, "items": [{"project_id": P, "key": LIVE12["key"]}]},
            [single, {**single, "key": PAID10["key"]}]]
        for body in several:
            with self.subTest(body=body):
                with self.assertRaises(ValueError):
                    answer.parse_check_request(json.dumps(body).encode())
        svc = self.serve([PAID10, LIVE12])
        got = support.post_page(svc.address, "/api/check-answer", self.headers, json.dumps(several[0]).encode())
        self.assertEqual((got[0], got[2]), (400, b"bad answer\n"))
        self.assertEqual(self.calls, [])
        self.assertEqual(sorted(self.keys(svc, "open")), sorted(keys))

    def test_an_answer_the_item_cannot_take_never_reaches_the_owner_path(self):
        decision = {**ASK7, "key": "octo/widgets#20/1", "answers": []}
        svc = self.open(Scripted([ASK7, ACT11, decision]))
        svc.poll_tracker()
        table = [
            (P, ASK7["key"], "keep", answer.NOT_AN_ANSWER),
            (P, ACT11["key"], "passed", answer.NOT_OPEN),
            (P, "octo/widgets#99/1", "passed", answer.NOT_OPEN),
            ("owner/p99", ASK7["key"], "passed", answer.NOT_OPEN),
            (P, decision["key"], "passed", answer.NOT_OPEN)]
        for project, key, word, reason in table:
            with self.subTest(key=key, word=word, project=project):
                with self.assertRaises(answer.Refused) as caught:
                    svc.answer_check(project, key, word, "any")
                self.assertEqual(str(caught.exception), reason)
        self.assertEqual(self.calls, [])

    def test_a_fix_leaves_the_card_open_and_run_again_closes_it(self):
        failure = {**ASK7, "reason": "verify-failure", "kind": "failed-check",
                   "answers": ["fix", "rerun", "accept"]}
        svc = self.open(Scripted([failure]))
        svc.poll_tracker()
        svc.answer_check(P, failure["key"], "fix", failure["version"])
        self.assertEqual([args[3] for args, _ in self.calls], ["fix"])
        self.assertEqual(self.keys(svc, "open"), [failure["key"]])
        self.assertEqual(self.keys(svc, "answered"), [])
        svc.answer_check(P, failure["key"], "rerun", failure["version"])
        self.assertEqual([args[3] for args, _ in self.calls], ["fix", "rerun"])
        self.assertEqual(self.keys(svc, "open"), [])
        self.assertEqual(self.keys(svc, "answered"), [failure["key"]])

    def test_a_sent_answer_leaves_the_count_and_a_note_does_not(self):
        svc = self.open(Scripted([ASK7, ASK8]))
        svc.poll_tracker()
        self.assertEqual(view_of(svc)["statement"]["inbox_items"], 1)
        self.assertEqual(self.keys(svc, "open"), [ASK7["key"], ASK8["key"]])
        svc.answer_check(P, ASK7["key"], "passed", ASK7["version"])
        self.assertEqual(self.keys(svc, "answered"), [ASK7["key"]])
        self.assertEqual(view_of(svc)["statement"]["inbox_items"], 1)
        rows = support.log_rows(self.store)
        svc.answer_check(P, ASK8["key"], "note", ASK8["version"], note=NOTE)
        self.assertEqual(support.log_rows(self.store), rows)
        self.assertEqual(self.keys(svc, "open"), [ASK8["key"]])
        self.assertEqual(view_of(svc)["statement"]["inbox_items"], 1)

    def test_a_read_begun_before_a_sent_answer_keeps_it_answered(self):
        calls = []

        def tracker(project_id, slug, *, cancelled):
            calls.append(project_id)
            if len(calls) == 2:
                svc.answer_check(P, ASK7["key"], "passed", ASK7["version"])
            return [ASK7]

        svc = self.open(tracker)
        svc.poll_tracker()
        svc.poll_tracker()
        self.assertEqual(self.keys(svc, "answered"), [ASK7["key"]])
        svc.poll_tracker()
        self.assertEqual(self.keys(svc, "open"), [ASK7["key"]])

    def test_a_refused_owner_path_appends_nothing(self):
        for error in (verify_answer.Refused(verify_answer.ALREADY), ForgeError("gh_failed", "HTTP 403")):
            with self.subTest(error=type(error).__name__):
                svc = self.open(Scripted([ASK7]))
                svc.poll_tracker()
                rows, version = support.log_rows(self.store), svc.version
                self.raise_ = error
                with self.assertRaises(type(error)):
                    svc.answer_check(P, ASK7["key"], "passed", ASK7["version"])
                self.assertEqual(support.log_rows(self.store), rows)
                self.assertEqual(svc.version, version)
                self.assertEqual(self.keys(svc, "open"), [ASK7["key"]])
                svc.close()

    def test_the_owner_path_runs_outside_the_ingest_lock(self):
        svc = self.open(Scripted([ASK7]))
        svc.poll_tracker()
        free = []

        def probe():
            free.append(svc._ingest.acquire(blocking=False))
            if free[-1]:
                svc._ingest.release()

        self.inside = probe
        svc.answer_check(P, ASK7["key"], "passed", ASK7["version"])
        self.assertEqual(free, [True])

    def test_a_second_answer_while_one_is_sending_is_refused(self):
        svc = self.open(Scripted([ASK7]))
        svc.poll_tracker()
        raised = []

        def again():
            self.inside = None
            try:
                svc.answer_check(P, ASK7["key"], "passed", ASK7["version"])
            except answer.Refused as error:
                raised.append(error)

        self.inside = again
        svc.answer_check(P, ASK7["key"], "passed", ASK7["version"])
        self.assertEqual([str(e) for e in raised], [answer.SENDING])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.keys(svc, "answered"), [ASK7["key"]])

    def test_a_review_answer_reaches_the_criterion_path_not_the_owner_path(self):
        item = review_item()
        svc = self.make(Scripted([item]),
                        criterion_path=lambda *a, **k: self.criterion_calls.append((a, k)))
        svc.poll_tracker()
        svc.answer_check(P, item["key"], "note", item["version"], note=NOTE)
        svc.answer_check(P, item["key"], "passed", item["version"])
        self.assertEqual(self.criterion_calls, [
            ((SLUG, REVIEW_ISSUE, 3, "note"), {"version": item["version"], "note": NOTE}),
            ((SLUG, REVIEW_ISSUE, 3, "passed"), {"version": item["version"], "note": None})])
        self.assertEqual(self.calls, [])
        self.assertEqual(self.keys(svc, "answered"), [item["key"]])


class ReviewWriteTest(unittest.TestCase):
    def setUp(self):
        self.world = ForgeWorld(self)

    def reply(self, body, **kwargs):
        self.world.respond_json("gh", R_STATE, issue_reply(body, **kwargs))

    def assert_owner(self):
        self.assertTrue(all(call["token_visible"] is False for call in self.world.calls()))

    def test_approve_ticks_exactly_that_criterion_as_the_owner(self):
        self.world.comment_store(SLUG, REVIEW_ISSUE, [])
        self.reply(REVIEW_BODY)
        self.world.respond("gh", R_PATCH(REVIEW_TICKED), stdout="{}")
        answer.answer_criterion(SLUG, REVIEW_ISSUE, 3, "passed", version=V3)
        self.assertEqual(self.world.argvs("gh"), [R_STATE, R_COMMENTS, R_PATCH(REVIEW_TICKED)])
        self.assert_owner()

    def test_an_open_code_criterion_of_a_held_issue_does_not_stop_the_approval(self):
        body = review_body("- [ ] [code] A", "- [x] [code] B", HUMAN_LINE)
        ticked = body.replace(HUMAN_LINE, "- [x] [human] The card looks right")
        version = inbox.criterion_version(REVIEW_ISSUE, inbox.acceptance_criteria(body)[2])
        self.world.comment_store(SLUG, REVIEW_ISSUE, [])
        self.reply(body)
        self.world.respond("gh", R_PATCH(ticked), stdout="{}")
        answer.answer_criterion(SLUG, REVIEW_ISSUE, 3, "passed", version=version)
        self.assertEqual(self.world.argvs("gh"), [R_STATE, R_COMMENTS, R_PATCH(ticked)])

    def test_a_prompt_or_a_verify_check_that_arrived_after_the_card_stops_both_writes(self):
        block = json.dumps({"v": 1, "merge": "a" * 40, "checks": [{"ac": "AC3", "kind": "human"}]})
        table = {
            "a live runner prompt": [comment(C + 1, ask())],
            "a verify block check for the criterion": [comment(C + 1, f"Held.\n\n```verify\n{block}\n```\n")],
        }
        for name, comments in table.items():
            for word, note in (("passed", None), ("note", NOTE)):
                with self.subTest(name, word=word):
                    self.world.reset()
                    self.world.comment_store(SLUG, REVIEW_ISSUE, comments)
                    self.reply(REVIEW_BODY)
                    with self.assertRaises(answer.Refused) as caught:
                        answer.answer_criterion(SLUG, REVIEW_ISSUE, 3, word, version=V3, note=note)
                    self.assertEqual(str(caught.exception), answer.REVIEW_GONE)
                    self.assertEqual(self.world.argvs("gh"), [R_STATE, R_COMMENTS])
                    self.assertEqual(self.world.stored(), comments)

    def test_a_stranger_comment_or_another_checks_block_does_not_stop_the_approval(self):
        other = json.dumps({"v": 1, "merge": "a" * 40, "checks": [{"ac": "AC9", "kind": "human"}]})
        comments = [comment(C + 1, ask(), association="CONTRIBUTOR"),
                    comment(C + 2, f"```verify\n{other}\n```\n")]
        self.world.comment_store(SLUG, REVIEW_ISSUE, comments)
        self.reply(REVIEW_BODY)
        self.world.respond("gh", R_PATCH(REVIEW_TICKED), stdout="{}")
        answer.answer_criterion(SLUG, REVIEW_ISSUE, 3, "passed", version=V3)
        self.assertEqual(self.world.argvs("gh"), [R_STATE, R_COMMENTS, R_PATCH(REVIEW_TICKED)])

    def test_not_yet_posts_the_note_and_ticks_nothing(self):
        self.world.comment_store(SLUG, REVIEW_ISSUE, [])
        self.reply(REVIEW_BODY)
        answer.answer_criterion(SLUG, REVIEW_ISSUE, 3, "note", version=V3, note=NOTE)
        self.assertEqual([c["body"] for c in self.world.stored()],
                         [answer.review_note_body(SLUG, REVIEW_ISSUE, 3, NOTE)])
        self.assertFalse(any("PATCH" in argv for argv in self.world.argvs("gh")))
        self.assert_owner()

    def test_a_closed_issue_or_a_gone_criterion_is_refused_and_never_written(self):
        code2 = inbox.criterion_version(REVIEW_ISSUE, inbox.acceptance_criteria(REVIEW_BODY)[1])
        with_evidence = review_body("- [x] [code] A", "- [x] [code] B", HUMAN_LINE, "- [ ] [evidence] E")
        v_evidence = inbox.criterion_version(REVIEW_ISSUE, inbox.acceptance_criteria(with_evidence)[2])
        nested = review_body(HUMAN_LINE, "    ```", "    - [ ] [human] Example only", "    ```")
        v_nested = inbox.criterion_version(REVIEW_ISSUE, inbox.Criterion(2, False, "human", "Example only", 0))
        ended = review_body("- [ ] [human] One", "  ```", "  example", "- [ ] [evidence] Two")
        v_ended = inbox.criterion_version(REVIEW_ISSUE, inbox.Criterion(1, False, "human", "One", 0))
        reopened = review_body("- [ ] [human] One", "  ```", "  x", "```", "- [ ] [human] Two")
        v_reopened = inbox.criterion_version(REVIEW_ISSUE, inbox.Criterion(2, False, "human", "Two", 0))
        headed = review_body("- [ ] [human] One", "  ### Details", "- [ ] [evidence] Two")
        v_headed = inbox.criterion_version(REVIEW_ISSUE, inbox.Criterion(1, False, "human", "One", 0))
        table = {
            "an evidence box after a heading inside an item": ({}, headed, 1, v_headed, answer.REVIEW_GONE),
            "closed": ({"state": "closed"}, REVIEW_BODY, 3, V3, answer.CLOSED),
            "label gone": ({"labels": ("owner-action",)}, REVIEW_BODY, 3, V3, answer.REVIEW_GONE),
            "untrusted author": ({"assoc": "CONTRIBUTOR"}, REVIEW_BODY, 3, V3, answer.REVIEW_GONE),
            "not human": ({}, REVIEW_BODY, 2, code2, answer.REVIEW_GONE),
            "missing index": ({}, REVIEW_BODY, 9, V3, answer.REVIEW_GONE),
            "another open kind": ({}, with_evidence, 3, v_evidence, answer.REVIEW_GONE),
            "a fenced example": ({}, nested, 2, v_nested, answer.REVIEW_GONE),
            "an evidence box after an unclosed fence in an item": ({}, ended, 1, v_ended, answer.REVIEW_GONE),
            "a box inside a fence a dedented line opens": ({}, reopened, 2, v_reopened, answer.REVIEW_GONE),
        }
        for name, (kwargs, body, index, version, reason) in table.items():
            with self.subTest(name):
                self.world.reset()
                self.reply(body, **kwargs)
                with self.assertRaises(answer.Refused) as caught:
                    answer.answer_criterion(SLUG, REVIEW_ISSUE, index, "passed", version=version)
                self.assertEqual(str(caught.exception), reason)
                self.assertEqual(self.world.argvs("gh"), [R_STATE])

    def test_an_edited_criterion_is_refused(self):
        self.reply(REVIEW_BODY.replace("The card looks right", "The card looks right now"))
        with self.assertRaises(answer.Refused) as caught:
            answer.answer_criterion(SLUG, REVIEW_ISSUE, 3, "passed", version=V3)
        self.assertEqual(str(caught.exception), answer.REVIEW_EDITED)
        self.assertEqual(self.world.argvs("gh"), [R_STATE])

    def test_editing_only_the_pass_line_after_the_card_was_read_is_refused(self):
        read = review_body("- [x] [code] A", "- [x] [code] B", HUMAN_LINE, "  - Pass: it reads well")
        shown = inbox.items_from_node("owner/p00", SLUG, held_issue(REVIEW_ISSUE, read))[0]["version"]
        self.assertNotEqual(shown, V3)
        self.reply(read.replace("it reads well", "it reads badly"))
        with self.assertRaises(answer.Refused) as caught:
            answer.answer_criterion(SLUG, REVIEW_ISSUE, 3, "passed", version=shown)
        self.assertEqual(str(caught.exception), answer.REVIEW_EDITED)
        self.assertEqual(self.world.argvs("gh"), [R_STATE])

    def test_an_already_ticked_criterion_is_left_alone_and_a_note_is_refused(self):
        self.reply(REVIEW_TICKED)
        self.assertIsNone(answer.answer_criterion(SLUG, REVIEW_ISSUE, 3, "passed", version=V3))
        self.assertEqual(self.world.argvs("gh"), [R_STATE])
        with self.assertRaises(answer.Refused) as caught:
            answer.answer_criterion(SLUG, REVIEW_ISSUE, 3, "note", version=V3, note=NOTE)
        self.assertEqual(str(caught.exception), answer.REVIEW_ALREADY)
        self.assertEqual(self.world.argvs("gh"), [R_STATE, R_STATE])

    def test_a_carriage_return_body_keeps_every_other_byte(self):
        crlf = REVIEW_BODY.replace("\n", "\r\n")
        ticked = REVIEW_TICKED.replace("\n", "\r\n")
        self.world.comment_store(SLUG, REVIEW_ISSUE, [])
        self.reply(crlf)
        self.world.respond("gh", R_PATCH(ticked), stdout="{}")
        answer.answer_criterion(SLUG, REVIEW_ISSUE, 3, "passed", version=V3)
        self.assertEqual(self.world.argvs("gh"), [R_STATE, R_COMMENTS, R_PATCH(ticked)])

    def test_overlapping_approvals_of_different_criteria_both_stay_ticked(self):
        second = "- [ ] [human] The other card looks right"
        body = review_body("- [x] [code] A", HUMAN_LINE, second)
        versions = {c.index: inbox.criterion_version(REVIEW_ISSUE, c)
                    for c in inbox.acceptance_criteria(body)}
        current = [body]
        first_read = threading.Event()
        other_read = threading.Event()

        def api_get(path):
            snapshot = current[0]
            if not first_read.is_set():
                first_read.set()
                other_read.wait(0.5)
            else:
                other_read.set()
            return issue_reply(snapshot)

        def run_gh(argv):
            current[0] = argv[-1][len("body="):]

        with mock.patch.object(answer.forge_api, "api_get", api_get), \
                mock.patch.object(answer.forge_api, "run_gh", run_gh), \
                mock.patch.object(answer.fm, "list_comments", lambda slug, issue: []):
            workers = [threading.Thread(target=answer.answer_criterion,
                                        args=(SLUG, REVIEW_ISSUE, i, "passed"), kwargs={"version": versions[i]})
                       for i in (2, 3)]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(5)
        self.assertEqual(current[0], body.replace(HUMAN_LINE, "- [x] [human] The card looks right")
                         .replace(second, "- [x] [human] The other card looks right"))

    def test_bad_arguments_are_refused_before_any_call(self):
        bad = [("failed", None), ("approve", None), ("passed", "a note"), ("note", None),
               ("note", "  "), ("note", "n" * (verify_answer.MAX_NOTE_CHARS + 1))]
        for word, note in bad:
            with self.subTest(word=word, note=note):
                with self.assertRaises(ValueError):
                    answer.answer_criterion(SLUG, REVIEW_ISSUE, 3, word, version=V3, note=note)
        with self.assertRaises(answer.Refused) as caught:
            answer.answer_criterion(SLUG, REVIEW_ISSUE, 3, "note", version=V3,
                                    note="see\n```verify\n{}\n```")
        self.assertEqual(str(caught.exception), verify_answer.NOTE_BLOCK)
        self.assertEqual(self.world.argvs("gh"), [])


class ReviewAnswerRouteTest(unittest.TestCase):
    def setUp(self):
        self.world = ForgeWorld(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Path(tmp.name) / "state/console/events.sqlite3"
        registry = Path(tmp.name) / "fleet" / "registry.json"
        support.write_registry(registry, support.entries(1))
        self.item = review_item()
        self.svc = service.ConsoleService(
            self.store, registry, port=0, tracker=Scripted([self.item]), tracker_seconds=3600,
            slug_of=lambda root: SLUG, activity=lambda root: time.time(), session_dirs=lambda: [],
            profile_dirs=lambda: [], repo_of=lambda cwd: cwd,
            branch_pattern_of=lambda repo: "issue-<num>-<slug>")
        self.addCleanup(self.svc.close)
        self.svc.poll_tracker()
        self.svc.start()
        self.headers = {"Origin": f"http://127.0.0.1:{self.svc.address[1]}",
                        "X-Console-Token": (self.store.parent / "page-token").read_text().strip(),
                        "Content-Type": "application/json"}

    def post(self, **extra):
        body = {"project_id": P, "key": self.item["key"], "version": self.item["version"], **extra}
        got = support.post_page(self.svc.address, "/api/check-answer", self.headers,
                                json.dumps(body).encode())
        return got[0], got[2]

    def keys(self, section):
        return [c["key"] for i in view_of(self.svc)["inbox"][section] for c in i.get("checks", [i])]

    def test_approve_ticks_exactly_that_criterion_as_the_owner(self):
        self.world.comment_store(SLUG, REVIEW_ISSUE, [])
        self.world.respond_json("gh", R_STATE, issue_reply(REVIEW_BODY))
        self.world.respond("gh", R_PATCH(REVIEW_TICKED), stdout="{}")
        self.assertEqual(self.post(answer="passed"), (204, b""))
        self.assertEqual(self.world.argvs("gh"), [R_STATE, R_COMMENTS, R_PATCH(REVIEW_TICKED)])
        self.assertTrue(all(call["token_visible"] is False for call in self.world.calls()))
        self.assertIn(self.item["key"], self.keys("answered"))
        self.assertEqual(view_of(self.svc)["statement"]["inbox_items"], 0)

    def test_a_card_read_before_a_runner_prompt_arrived_writes_nothing(self):
        self.world.comment_store(SLUG, REVIEW_ISSUE, [comment(C + 1, ask())])
        self.world.respond_json("gh", R_STATE, issue_reply(REVIEW_BODY))
        for extra in ({"answer": "passed"}, {"answer": "note", "note": NOTE}):
            status, body = self.post(**extra)
            self.assertEqual(status, 409)
            self.assertIn(answer.REVIEW_GONE.encode(), body)
        self.assertFalse(any("PATCH" in argv or "POST" in argv for argv in self.world.argvs("gh")))
        self.assertEqual([c["id"] for c in self.world.stored()], [C + 1])
        self.assertEqual(self.keys("open"), [self.item["key"]])

    def test_not_yet_posts_the_note_and_ticks_nothing(self):
        self.world.comment_store(SLUG, REVIEW_ISSUE, [])
        self.world.respond_json("gh", R_STATE, issue_reply(REVIEW_BODY))
        self.assertEqual(self.post(answer="note", note=NOTE), (204, b""))
        self.assertEqual([c["body"] for c in self.world.stored()],
                         [answer.review_note_body(SLUG, REVIEW_ISSUE, 3, NOTE)])
        self.assertFalse(any("PATCH" in argv for argv in self.world.argvs("gh")))
        self.assertEqual(self.keys("open"), [self.item["key"]])


class ParseCheckRequestTest(unittest.TestCase):
    BASE = {"project_id": P, "key": "octo/widgets#7/1", "answer": "passed", "version": "v1"}

    def parse(self, value):
        return answer.parse_check_request(value if isinstance(value, bytes) else json.dumps(value).encode())

    def test_valid_bodies_round_trip(self):
        self.assertEqual(self.parse(self.BASE), (P, "octo/widgets#7/1", "passed", "v1", None, None))
        self.assertEqual(self.parse({**self.BASE, "answer": "note", "note": NOTE}),
                         (P, "octo/widgets#7/1", "note", "v1", NOTE, None))
        self.assertEqual(self.parse({**self.BASE, "answer": "approve", "confirm": "octo/widgets#7"}),
                         (P, "octo/widgets#7/1", "approve", "v1", None, "octo/widgets#7"))
        for word in answer.CHECK_ANSWERS:
            if word not in verify_answer.WORDS_ANSWERS:
                self.assertEqual(self.parse({**self.BASE, "answer": word})[2], word)
        self.assertEqual(self.parse({**self.BASE, "confirm": "x" * 200})[5], "x" * 200)

    def test_accept_carries_words_and_fix_and_rerun_carry_none(self):
        self.assertEqual(self.parse({**self.BASE, "answer": "accept", "note": "why"})[2:5], ("accept", "v1", "why"))
        for name, body in {"accept without words": {**self.BASE, "answer": "accept"},
                           "fix with words": {**self.BASE, "answer": "fix", "note": "why"},
                           "rerun with words": {**self.BASE, "answer": "rerun", "note": "why"}}.items():
            with self.subTest(name), self.assertRaises(ValueError):
                self.parse(body)
        for word in ("fix", "rerun"):
            self.assertEqual(self.parse({**self.BASE, "answer": word})[2], word)

    def test_anything_else_is_a_value_error(self):
        no_answer = {k: v for k, v in self.BASE.items() if k != "answer"}
        table = {
            "missing answer": no_answer,
            "missing version": {k: v for k, v in self.BASE.items() if k != "version"},
            "empty version": {**self.BASE, "version": ""},
            "non-string version": {**self.BASE, "version": 5},
            "extra key": {**self.BASE, "extra": 1},
            "unknown word": {**self.BASE, "answer": "maybe"},
            "note with passed": {**self.BASE, "note": "hi"},
            "note without a note": {**self.BASE, "answer": "note"},
            "blank note": {**self.BASE, "answer": "note", "note": " \n\t"},
            "long note": {**self.BASE, "answer": "note", "note": "n" * (verify_answer.MAX_NOTE_CHARS + 1)},
            "non-string note": {**self.BASE, "answer": "note", "note": 5},
            "long confirm": {**self.BASE, "confirm": "c" * 201},
            "non-string confirm": {**self.BASE, "confirm": 5},
            "empty key": {**self.BASE, "key": ""},
            "empty project": {**self.BASE, "project_id": ""},
            "duplicate key": (b'{"project_id": "p", "project_id": "q", "key": "k", "answer": "passed", "version": "v"}'),
            "nan": (b'{"project_id": "p", "key": "k", "answer": "passed", "version": "v", "confirm": NaN}'),
            "not an object": [self.BASE],
        }
        for name, body in table.items():
            with self.subTest(name):
                with self.assertRaises(ValueError):
                    self.parse(body)
        self.assertEqual(self.parse({**self.BASE, "answer": "note", "note": "n" * 600})[4], "n" * 600)


if __name__ == "__main__":
    unittest.main()
