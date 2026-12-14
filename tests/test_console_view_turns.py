"""A running sprint's entry says whose turn it is, decided by the rule that wrote its now-sentence (#1806)."""
import dataclasses
import unittest

from agent_tools.console import guest
from agent_tools.console.movement import PullMovement
from agent_tools.console.sprints import LiveFault, Manager, Question
from agent_tools.console.turns import RULE_CARD_WAIT, count_line, sprint_turn

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_sprint_engine import LIVE, engine_state
from agent_tools.console.view import derive_view

from .test_console_view import (
    A, MIN, NAME, R, U, asked, entry, idle_session, iso, line, moving, open_item, out, reported, session, sprint,
    started, state, with_manager)

TIER = "fast"

NOW = R + 20 * MIN
BASE = reported(with_manager(started(A)), R)
REFUSED = reported(with_manager(started(A)), R, status="merge refused: the checks failed on the pull request")
STATED = dataclasses.replace(BASE, report=dataclasses.replace(BASE.report, wait_until=iso(R + 120 * MIN)))
PAUSED = dataclasses.replace(BASE, report=dataclasses.replace(BASE.report, paused="the lead paused it"))
OPEN_QUESTION = {("p00", "k1"): open_item("p00", "k1", 4)}
LATER_UNTIL = "2026-11-12T12:00:00Z"
FIRST_WAIT_UNTIL = iso(R + 90 * MIN)
AWAITING_FIRST_MANAGER = dataclasses.replace(
    sprint(A), manager=Manager("waiting", iso(R), None, None, None, FIRST_WAIT_UNTIL))


def shown(sprint_state, **extra):
    return entry(line(sprint_state, extra.pop("now", NOW), sessions=[idle_session], **extra))


DAY = 86_400_000
LOGIN = "c1@example.com"


def asked_at(sprint_state, at_ms):
    """`sprint_state` started by a colleague, with its two questions asked at `at_ms`."""
    waiting = asked(sprint_state)
    return dataclasses.replace(waiting, started_by=LOGIN, questions=tuple(
        dataclasses.replace(q, at=iso(at_ms)) for q in waiting.questions))


def reading(got):
    return got["turn"], got["turn_text"], got["turn_until"]


class SprintTurnTest(unittest.TestCase):
    def test_a_stated_wait_beside_open_cards_is_a_pause_that_counts_the_cards(self):
        self.assertEqual(sprint_turn(RULE_CARD_WAIT, "owner", None, cards=1), ("paused", "1 card open", None, None, "paused"))
        self.assertEqual(sprint_turn(RULE_CARD_WAIT, "owner", None, cards=3), ("paused", "3 cards open", None, None, "paused"))

    def test_each_reading_gives_one_turn_and_a_refused_merge_under_a_usage_limit_follows_the_sentence(self):
        ci = moving(pulls=(PullMovement(40, frozenset({4}), NOW - MIN, None),), read_ms=NOW - MIN)
        cases = (
            ("an open question", shown(BASE, records=OPEN_QUESTION), ("owner", "waits on you", None)),
            ("a refused merge", shown(REFUSED), ("lead", "waits on the lead", None)),
            ("a CI wait", shown(BASE, movement=ci), ("moving", "moving on its own", None)),
            ("a lock wait", shown(BASE, movement=moving(locks=((4, NOW - MIN),))),
             ("moving", "moving on its own", None)),
            ("a quiet sprint", shown(BASE, now=R + 61 * MIN), ("moving", "may be stuck", None)),
            ("a stated wait", shown(STATED), ("paused", "paused until", iso(R + 120 * MIN))),
            ("a stated pause", shown(PAUSED), ("paused", "paused", None)),
            ("a manager out of quota", shown(BASE, capacity=out()), ("paused", "paused until", U)),
            ("a refused merge and a manager out of quota", shown(REFUSED, capacity=out()),
             ("paused", "paused until", U)),
            ("a refused merge and a usage limit",
             shown(REFUSED, engine_runs=[engine_state("sprint-usage-limit.jsonl", LIVE)]),
             ("lead", "waits on the lead", None)),
            ("a usage limit", shown(BASE, engine_runs=[engine_state("sprint-usage-limit.jsonl", LIVE)]),
             ("paused", "paused until", LATER_UNTIL)),
            ("a first manager waiting for an account with room", shown(AWAITING_FIRST_MANAGER),
             ("paused", "paused until", FIRST_WAIT_UNTIL)),
            ("a free host slot", shown(BASE, engine_runs=[engine_state("sprint-host-slot.jsonl", LIVE)]),
             ("moving", "moving on its own", None)),
        )
        for label, got, expected in cases:
            with self.subTest(label):
                self.assertEqual(reading(got), expected)
        self.assertEqual(shown(BASE)["now_text"], "nothing is running", "the label stays, the sentence says no run moves")

    def test_a_moving_run_keeps_the_moving_label_under_a_stated_wait_a_stated_pause_and_a_usage_limit(self):
        run = engine_state("sprint-moving.jsonl", LIVE)
        limit = engine_state("sprint-usage-limit.jsonl", LIVE, issue=5)
        cases = (
            ("a stated wait", shown(STATED, engine_runs=[run]), ("moving", "moving on its own", None)),
            ("a stated pause", shown(PAUSED, engine_runs=[run]), ("moving", "moving on its own", None)),
            ("a usage limit", shown(BASE, engine_runs=[run, limit]), ("moving", "moving on its own", None)),
            ("a manager out of quota", shown(BASE, capacity=out(), engine_runs=[run]), ("paused", "paused until", U)),
            ("an open question", shown(BASE, records=OPEN_QUESTION, engine_runs=[run]),
             ("owner", "waits on you", None)),
        )
        for label, got, expected in cases:
            with self.subTest(label):
                self.assertEqual(reading(got), expected)
                self.assertTrue(got["now_text"].startswith("Building 1 issue"), got["now_text"])
                self.assertEqual((got["now_until"], got["now_reason"]), (None, None))

    def test_every_reading_draws_the_sign_its_words_name(self):
        run = engine_state("sprint-moving.jsonl", LIVE)
        working = session("s1", "working", name=NAME)
        # The sign each set of words names, written out by hand: play only for the moving readings, a dashed ball for
        # nobody's, the owner's and the lead's own, and the pause for every other reading.
        sign_named = {
            "moving on its own": "moving", "moving to another account": "moving", "may be stuck": "nobody",
            "waits on you": "owner", "waits on " + LOGIN: "owner", "waits on the lead": "lead",
            "1 card open": "paused", "paused": "paused", "paused until": "paused",
        }
        waiting_with_reason = dataclasses.replace(STATED, report=dataclasses.replace(
            STATED.report, wait_reason="the daily verification workflow"))
        readings = (
            ("moving on its own", BASE, {"movement": moving(locks=((4, NOW - MIN),))}),
            ("may be stuck", BASE, {"now": R + 61 * MIN}),
            ("moving to another account", BASE, {"capacity": out(), "room": [A]}),
            ("waits on you", BASE, {"records": OPEN_QUESTION}),
            ("waits on <login>", asked_at(BASE, NOW - DAY), {}),
            ("waits on the lead", REFUSED, {}),
            ("<n> cards open", waiting_with_reason, {"records": OPEN_QUESTION}),
            ("paused", PAUSED, {}),
            ("paused until", STATED, {}),
        )
        beside = (("alone", {"sessions": [idle_session]}),
                  ("a working manager", {"sessions": [working]}),
                  ("a run moving", {"sessions": [idle_session], "engine_runs": [run]}))
        seen = set()
        for label, sprint_state, extra in readings:
            for company, more in beside:
                with self.subTest(f"{label} beside {company}"):
                    given = {**extra, **more}
                    got = entry(line(sprint_state, given.pop("now", NOW), **given))
                    seen.add(got["turn_text"])
                    self.assertEqual(got["sign"], sign_named[got["turn_text"]], got["turn_text"])
        self.assertEqual(seen, set(sign_named), "every reading a row can show was drawn")
        with self.subTest("a working manager, a stated pause on one delivery and a run building"):
            got = entry(line(PAUSED, NOW, sessions=[working], engine_runs=[run]))
            self.assertEqual((got["turn"], got["turn_text"], got["sign"]), ("moving", "moving on its own", "moving"))
        with self.subTest("an open card beside a working manager"):
            got = entry(line(BASE, NOW, sessions=[working], records=OPEN_QUESTION))
            self.assertEqual((got["turn"], got["turn_text"], got["sign"]), ("owner", "waits on you", "owner"))

    def test_a_refused_merge_waits_on_the_lead_over_a_stated_pause_and_beside_moving_work(self):
        refusal = "merge refused: the checks failed on the pull request"
        run = engine_state("sprint-moving.jsonl", LIVE)
        limit = engine_state("sprint-usage-limit.jsonl", LIVE, issue=5)

        def stated(**changes):
            return dataclasses.replace(REFUSED, report=dataclasses.replace(REFUSED.report, **changes))
        lead = ("lead", "waits on the lead", None)
        cases = (
            ("a stated pause", shown(stated(paused="the lead paused it")), lead, refusal),
            ("a stated wait", shown(stated(wait_until=iso(R + 120 * MIN))), lead, refusal),
            ("a moving run", shown(REFUSED, engine_runs=[run]), lead, "Building 1 issue; " + refusal),
            ("a moving run and a stated wait", shown(stated(wait_until=iso(R + 120 * MIN)), engine_runs=[run]), lead,
             "Building 1 issue; " + refusal),
            ("a manager out of quota", shown(REFUSED, capacity=out()), ("paused", "paused until", U), None),
            ("a manager out of quota and a moving run", shown(REFUSED, capacity=out(), engine_runs=[run]),
             ("paused", "paused until", U), "Building 1 issue; " + refusal),
            ("a usage limit", shown(REFUSED, engine_runs=[limit]), lead, refusal),
        )
        for label, got, expected, sentence in cases:
            with self.subTest(label):
                self.assertEqual(reading(got), expected)
                if sentence is not None:
                    self.assertEqual(got["now_text"], sentence)

    def test_a_sprint_whose_open_card_is_the_colleagues_waits_on_the_colleague_and_on_you_on_their_view(self):
        theirs = asked_at(BASE, NOW - DAY)
        ours = lambda got: (got["turn"], got["turn_text"], got["turn_until"], got["turn_to"])
        got = shown(theirs)
        self.assertEqual(ours(got), ("owner", "waits on " + LOGIN, None, LOGIN))
        mine = guest.mark_steer(line(theirs, NOW, sessions=[idle_session]), LOGIN, frozenset({A}))
        self.assertEqual(ours(entry(mine)), ("owner", "waits on you", None, LOGIN))
        other = guest.mark_steer(line(theirs, NOW, sessions=[idle_session]), "c2@example.com", frozenset())
        self.assertEqual(entry(other)["turn_text"], "waits on " + LOGIN)
        self.assertEqual(ours(shown(theirs, records=OPEN_QUESTION)), ("owner", "waits on you", None, None))
        past = asked_at(BASE, NOW - 3 * DAY)
        self.assertEqual(ours(shown(past)), ("owner", "waits on you", None, None))
        self.assertIsNone(shown(BASE, records=OPEN_QUESTION)["turn_to"])
        self.assertIsNone(shown(BASE)["turn_to"])

    def test_a_colleagues_failed_look_approval_is_their_card_so_the_row_waits_on_them(self):
        """The sole card of the sprint is the retry card of an answered look: a card, not a tracker item that waits on you."""
        look = dataclasses.replace(
            Question(41, 0, iso(NOW - DAY), False, "Approve the card?", "the card", ("Approve", "Change"), "Approve"),
            answer="Approve", chosen="Approve", answered_at=iso(NOW - DAY), look_state="failed")
        theirs = dataclasses.replace(BASE, started_by=LOGIN, questions=(look,))
        got = shown(theirs)
        self.assertEqual((got["turn"], got["turn_text"], got["turn_to"]), ("owner", "waits on " + LOGIN, LOGIN))

    def test_the_turn_and_the_faults_line_of_an_ended_sprint_are_null(self):
        ended = dataclasses.replace(BASE, stopped_at=iso(R + MIN))
        got = shown(ended)
        self.assertEqual((reading(got), got["faults_text"]), ((None, None, None), None))

    def test_the_faults_line_counts_the_open_live_faults(self):
        def faulted(*faults):
            return dataclasses.replace(BASE, faults=faults)
        one, two = LiveFault(1, iso(R), 4, "o", "w", "p"), LiveFault(2, iso(R), 5, "o", "w", "p")
        gone = LiveFault(3, iso(R), 6, "o", "w", "p", iso(R + MIN))
        for label, faults, text in (("none", (), None), ("one", (one,), "1 problem users are hitting"),
                                    ("two", (one, two), "2 problems users are hitting"),
                                    ("withdrawn", (one, gone), "1 problem users are hitting")):
            with self.subTest(label):
                self.assertEqual(shown(faulted(*faults))["faults_text"], text)


def running(sid, seq, issue, **changes):
    """A reported sprint of its own, `sid` ending in its letter, listed by `seq` (newest first) and owning `issue`."""
    began = started(sid)
    listed = dataclasses.replace(began, stated_seq=seq)
    return dataclasses.replace(reported(listed, R, issues=((issue, "building"),)), **changes)


def refused(sprint_state):
    return reported(sprint_state, R, issues=sprint_state.report.issues, status="merge refused: the checks failed")


def paused_until(sprint_state, at_ms):
    return dataclasses.replace(sprint_state, report=dataclasses.replace(sprint_state.report, wait_until=iso(at_ms)))


class DeskCountTest(unittest.TestCase):
    IDS = {name: name * 16 for name in "abcdefg"}

    STUCK_NOW = R + 61 * MIN  # an hour and a minute after the report: the sprints nothing moved since read may be stuck (issue 2855)

    def desk(self, sprints, records=None, now_ms=NOW):
        return derive_view([state("p00", 1)], records, sprints={s.sprint_id: s for s in sprints}, now_ms=now_ms)

    def seven(self, paused_at=R + 120 * MIN):
        """Project order, newest first: paused a, moving b and c, owner d, refused e, moving f and g."""
        ids = self.IDS
        return (paused_until(running(ids["a"], 7, 10), paused_at), running(ids["b"], 6, 11),
                running(ids["c"], 5, 12), running(ids["d"], 4, 13), refused(running(ids["e"], 3, 14)),
                running(ids["f"], 2, 15), running(ids["g"], 1, 16))

    def test_a_first_manager_wait_with_a_time_no_clock_reads_pauses_with_no_time_and_the_desk_renders(self):
        for until in ("unknown", "2026-11-12T12:00:00"):
            with self.subTest(until=until):
                waiting = dataclasses.replace(sprint(A), manager=Manager("waiting", iso(R), None, None, None, until))
                got = self.desk([waiting])
                self.assertEqual(got["turns"], {"text": "1 paused", "until": None, "order": [A]})
                self.assertEqual(reading(got["entries"][0]["sprints"][0]), ("paused", "paused", None))

    def test_a_row_waiting_on_a_colleague_is_counted_as_waiting_not_on_you_where_the_view_knows_its_reader(self):
        rows = [{"sprint_id": "a", "turn": "owner", "turn_text": "waits on you", "turn_to": None},
                {"sprint_id": "b", "turn": "owner", "turn_text": "waits on " + LOGIN, "turn_to": LOGIN},
                {"sprint_id": "c", "turn": "paused", "turn_text": "1 card open", "turn_to": None},
                {"sprint_id": "d", "turn": "paused", "turn_text": "paused", "turn_to": None}]
        self.assertEqual(count_line(rows, elsewhere=True), ("1 waits on you, 2 waiting, not on you, 1 paused", None))
        self.assertEqual(count_line(rows), ("2 wait on you, 1 waiting, not on you, 1 paused", None),
                         "a colleague's view does not know its reader, so its page splits the owner-turn rows")
        self.assertEqual(count_line(rows[1:2], elsewhere=True), ("1 waiting, not on you", None))

    def test_a_sprint_moved_to_another_account_is_counted_apart_from_the_moving_ones(self):
        rows = [{"sprint_id": "a", "turn": "moving", "turn_text": "moving on its own"},
                {"sprint_id": "b", "turn": "moving", "turn_text": "moving to another account"},
                {"sprint_id": "c", "turn": "moving", "turn_text": "may be stuck"},
                {"sprint_id": "d", "turn": "paused", "turn_text": "paused"}]
        self.assertEqual(count_line(rows), (
            "1 moving on its own, 1 moving to another account, 1 may be stuck, 1 paused", None))
        self.assertEqual(count_line(rows[1:2]), ("1 moving to another account", None))

    def test_a_sprint_that_may_be_stuck_is_counted_apart_from_the_moving_ones(self):
        ids = self.IDS
        sprints = [reported(s, self.STUCK_NOW - MIN, issues=s.report.issues)
                   if s.sprint_id in (ids["b"], ids["c"], ids["f"]) else s for s in self.seven()]
        got = self.desk(sprints, {("p00", "k1"): open_item("p00", "k1", 13)}, self.STUCK_NOW)
        by_id = {s["sprint_id"]: s["turn_text"] for e in got["entries"] for s in e["sprints"]}
        self.assertEqual([by_id[ids[c]] for c in "bcfg"],
                         ["moving on its own"] * 3 + ["may be stuck"], "one of the four moving sprints may be stuck")
        self.assertEqual(got["turns"], {
            "text": "1 waits on you, 1 on the lead, 3 moving on their own, 1 may be stuck, 1 paused until",
            "until": iso(R + 120 * MIN), "order": [ids[c] for c in "debcfga"]})

    def test_seven_sprints_order_by_whose_turn_under_one_count_line(self):
        ids = self.IDS
        got = self.desk(self.seven(), {("p00", "k1"): open_item("p00", "k1", 13)}, self.STUCK_NOW)
        self.assertEqual(got["turns"], {
            "text": "1 waits on you, 1 on the lead, 4 may be stuck, 1 paused until",
            "until": iso(R + 120 * MIN),
            "order": [ids[c] for c in "debcfga"]})
        two = self.desk((paused_until(running(ids["a"], 3, 10), R + 180 * MIN),
                         paused_until(running(ids["b"], 2, 11), R + 120 * MIN), running(ids["c"], 1, 12)),
                        now_ms=self.STUCK_NOW)
        self.assertEqual(two["turns"], {
            "text": "1 may be stuck, 2 paused, the first until", "until": iso(R + 120 * MIN),
            "order": [ids[c] for c in "cab"]})
