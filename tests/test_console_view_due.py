"""The view names the earliest instant a clock comparison of its derive next flips (#2590, ADR-console-129).

The fixtures are those of `test_console_view`.
"""
import dataclasses
import unittest

from agent_tools.console import clock_due
from agent_tools.console.deliveries import QUIET_AFTER_MS
from agent_tools.console.held_checks import TO_OWNER_AFTER_MS
from agent_tools.console.sprints import FINISHED_AFTER_MS, WAITING, Manager, Message
from agent_tools.console.view import encode_view

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_view import (
    A, MIN, R, T0, T0_MS, InboxRecord, check_item, closed, entry, idle_session, iso, line, moving, reported, sprint,
    started, with_manager)
from .test_console_view_held_checks import ONE, cards
from . import test_console_view_held_sprint as held_sprint

TIER = "fast"

OFFSET = 17_000  # a threshold off every minute, so no minute boundary of an age text can stand in for it
STEPS = 40


def derive(build, now_ms):
    """`(view, bytes, due)` of the fixture at `now_ms`: the earliest instant its derive named, None when it named none."""
    with clock_due.collecting() as found:
        shown = build(now_ms)
    return shown, encode_view(shown), found.at_ms


def quiet(now_ms):
    return line(reported(with_manager(started(A)), R + OFFSET), now_ms)


def finished(now_ms):
    ended = R + 5 * MIN + OFFSET
    return line(closed(reported(started(A), R), ended, ((12, "landed"),)), now_ms)


def handed_over(now_ms):
    held = dataclasses.replace(held_sprint.HeldSprintViewTest.held, started_by=ONE)
    record = dataclasses.replace(check_item("p00", "k1", 13, []), ready_since=iso(R + OFFSET))
    record = InboxRecord({**record.item, "version": "v1"}, record.waiting_since, record.updated_at, None, record.ready_since)
    return line(held, now_ms, {("p00", "k1"): record})


def waiting(now_ms):
    release = R + 20 * MIN + OFFSET
    return line(reported(with_manager(started(A)), R), now_ms, sessions=[idle_session],
                movement=moving(release_ms=release))


RESET = T0_MS + 10 * MIN + OFFSET


def reset(now_ms):
    held = dataclasses.replace(sprint(A), manager=Manager(WAITING, T0, until=iso(RESET)),
                               messages=(Message(9, "text", T0, None, "hi"),))
    return line(held, now_ms)


# name: (build, the instant its threshold flips, whether the reading has flipped in the view)
FIXTURES = {
    "quiet": (quiet, R + OFFSET + QUIET_AFTER_MS, lambda shown: entry(shown)["state"] == "quiet"),
    "finished": (finished, R + 5 * MIN + OFFSET + FINISHED_AFTER_MS,
                 lambda shown: shown["entries"][0]["finished_sprints"] is not None),
    "handed over": (handed_over, R + OFFSET + TO_OWNER_AFTER_MS, lambda shown: len(cards(shown)) == 1),
    "waiting": (waiting, R + 20 * MIN + OFFSET + QUIET_AFTER_MS, lambda shown: entry(shown)["state"] == "quiet"),
    "reset": (reset, RESET, lambda shown: entry(shown)["messages"][0]["state"] == "not_picked_up"),
}


class ViewDueTest(unittest.TestCase):
    def test_the_view_is_the_same_at_every_instant_before_its_due_and_changes_only_from_it(self):
        for name, (build, flip, flipped) in FIXTURES.items():
            with self.subTest(name):
                now = flip - 4 * MIN - 3_000
                self.assertFalse(flipped(build(now)), "the reading starts unflipped")
                for _ in range(STEPS):
                    _, before, due = derive(build, now)
                    self.assertIsNotNone(due, f"no instant noted at {now}")
                    self.assertGreater(due, now)
                    for sampled in (now + 1, (now + due) // 2, due - 1):
                        self.assertEqual(derive(build, sampled)[1], before, f"changed at {sampled}, before its due {due}")
                    shown, after, _ = derive(build, due)
                    self.assertNotEqual(after, before, f"unchanged at its due {due}")
                    now = due
                    if flipped(shown):
                        break
                self.assertEqual(now, flip, "the reading flips at the threshold's instant, no sooner and no later")


if __name__ == "__main__":
    unittest.main()
