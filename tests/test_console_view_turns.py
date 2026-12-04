"""A running sprint's entry says whose turn it is, decided by the rule that wrote its now-sentence (#1806)."""
import dataclasses
import unittest

from agent_tools.console.movement import PullMovement
from agent_tools.console.sprints import LiveFault

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_sprint_engine import LIVE, engine_state
from .test_console_view import (
    A, MIN, R, U, entry, idle_session, iso, line, moving, open_item, out, reported, started, with_manager)

TIER = "fast"

NOW = R + 20 * MIN
BASE = reported(with_manager(started(A)), R)
REFUSED = reported(with_manager(started(A)), R, status="merge refused: the checks failed on the pull request")
STATED = dataclasses.replace(BASE, report=dataclasses.replace(BASE.report, wait_until=iso(R + 120 * MIN)))
PAUSED = dataclasses.replace(BASE, report=dataclasses.replace(BASE.report, paused="the lead paused it"))
OPEN_QUESTION = {("p00", "k1"): open_item("p00", "k1", 4)}
LATER_UNTIL = "2026-11-12T12:00:00Z"


def shown(sprint_state, **extra):
    return entry(line(sprint_state, extra.pop("now", NOW), sessions=[idle_session], **extra))


def reading(got):
    return got["turn"], got["turn_text"], got["turn_until"]


class SprintTurnTest(unittest.TestCase):
    def test_each_reading_gives_one_turn_and_a_refused_merge_under_a_usage_limit_follows_the_sentence(self):
        ci = moving(pulls=(PullMovement(40, frozenset({4}), NOW - MIN, None),), read_ms=NOW - MIN)
        cases = (
            ("an open question", shown(BASE, records=OPEN_QUESTION), ("owner", "waits on you", None)),
            ("a refused merge", shown(REFUSED), ("lead", "waits on the lead", None)),
            ("a CI wait", shown(BASE, movement=ci), ("moving", "moving on its own", None)),
            ("a lock wait", shown(BASE, movement=moving(locks=((4, NOW - MIN),))),
             ("moving", "moving on its own", None)),
            ("a quiet sprint", shown(BASE), ("moving", "may be stuck", None)),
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
            ("a free host slot", shown(BASE, engine_runs=[engine_state("sprint-host-slot.jsonl", LIVE)]),
             ("moving", "moving on its own", None)),
        )
        for label, got, expected in cases:
            with self.subTest(label):
                self.assertEqual(reading(got), expected)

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
