"""A manager turn that ended early on an API error gives its message back (#2398, ADR-console-115).

Run: just agent-workflow-tests
"""
import unittest
from datetime import datetime, timedelta, timezone

from agent_tools.console import event_log, sessions, sprints
from agent_tools.console.event_log import Event

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

TIER = "fast"

SID = "b" * 16
START = datetime(2026, 12, 7, 9, 0, 0, tzinfo=timezone.utc)


def at(seconds):
    return (START + timedelta(seconds=seconds)).isoformat(timespec="microseconds")


def ms(seconds):
    return int((START + timedelta(seconds=seconds)).timestamp() * 1000)


def row(seq, seconds, kind, payload):
    return Event(seq, at(seconds), kind, "p00", {"sprint_id": SID, **payload})


def lost(seq, seconds, covers):
    return row(seq, seconds, event_log.SPRINT_TURN_LOST, {"covers": covers, "error": "server_error"})


def retried(seq, seconds, covers, ok=True):
    payload = {"covers": covers, "route": "relay", "ok": ok}
    if not ok:
        payload["reason"] = "no route"
    return row(seq, seconds, event_log.SPRINT_RETRIED, payload)


def message_of(rows):
    return sprints.sprint_states(rows)[SID].messages[0]


class LostTurnFoldTest(unittest.TestCase):
    def test_a_lost_turn_gives_the_message_back_and_the_tries_stop_at_the_limit(self):
        rows = [row(1, 0, event_log.GOAL_STATED, {"goal": "make the importer resumable"}),
                row(2, 1, event_log.SPRINT_MESSAGED, {"goal": "g", "text": "keep the schema"}),
                row(3, 2, event_log.SPRINT_NUDGED, {"through": 2, "route": "relay", "ok": True})]
        too_late = ms(2) + sprints.UNREAD_AGAIN_MS
        self.assertEqual(sprints.unread_step(sprints.sprint_states(rows)[SID], too_late),
                         sprints.RELAY_AGAIN)
        rows += [row(4, 10, event_log.SPRINT_READ, {"through": 2})]
        state = sprints.sprint_states(rows)[SID]
        self.assertEqual(sprints.unread(state), ())
        self.assertEqual(sprints.lost_reads(state, ms(5), ms(60), None), (2,))
        self.assertEqual(sprints.lost_reads(state, ms(5), ms(60), ms(30)), ())
        self.assertEqual(sprints.lost_reads(state, ms(15), ms(60), None), ())
        self.assertEqual(sprints.lost_reads(state, None, ms(60), ms(3)), (2,))
        self.assertEqual(sprints.lost_reads(state, None, ms(60), ms(30)), ())
        # a send earlier in the same turn, before the message was read, ends the claim as well (AC3: the whole turn)
        self.assertEqual(sprints.lost_reads(state, ms(5), ms(60), ms(7)), ())
        self.assertEqual(sprints.lost_reads(state, ms(5), ms(60), ms(4)), (2,))  # a send of an earlier turn does not
        self.assertEqual(sprints.lost_reads(state, ms(5), ms(60), ms(61)), (2,))  # nor one after the turn ended

        rows += [lost(5, 60, [2])]
        state = sprints.sprint_states(rows)[SID]
        message = state.messages[0]
        self.assertEqual((message.read_at, message.lost_at, message.first_lost_at, message.lost_turns, message.retries),
                         (None, at(60), at(60), 1, 0))
        self.assertEqual([m.message_id for m in sprints.unread(state)], [2])
        self.assertIsNone(sprints.unread_step(state, too_late + 10 ** 7))
        self.assertEqual((sprints.RETRY_LIMIT, sprints.RETRY_AFTER_MS), (3, 120_000))
        self.assertIsNone(sprints.retry_step(state, ms(60) + sprints.RETRY_AFTER_MS - 1))
        self.assertEqual(sprints.retry_step(state, ms(60) + sprints.RETRY_AFTER_MS), sprints.RETRY)
        self.assertIsNone(sprints.unwakeable_since(state))

        seq, clock = 6, 200
        for tried in range(1, sprints.RETRY_LIMIT + 1):
            rows += [retried(seq, clock, [2], ok=tried != 2)]
            state = sprints.sprint_states(rows)[SID]
            self.assertEqual((state.messages[0].retries, state.messages[0].retried_at),
                             (tried, at(clock)))
            if tried < sprints.RETRY_LIMIT:
                self.assertIsNone(sprints.retry_step(state, ms(clock) + sprints.RETRY_AFTER_MS - 1))
                self.assertEqual(sprints.retry_step(state, ms(clock) + sprints.RETRY_AFTER_MS),
                                 sprints.RETRY)
                rows += [row(seq + 1, clock + 5, event_log.SPRINT_READ, {"through": 2}),
                         lost(seq + 2, clock + 20, [2])]
                seq, clock = seq + 3, clock + 300
            else:
                seq += 1
        state = sprints.sprint_states(rows)[SID]
        self.assertEqual((state.messages[0].retries, state.messages[0].lost_turns), (3, 3))
        self.assertIsNone(sprints.retry_step(state, ms(clock) + 10 ** 9))
        self.assertIsNone(sprints.unwakeable_since(state))

        rows += [row(seq, clock + 5, event_log.SPRINT_READ, {"through": 2}),
                 lost(seq + 1, clock + 30, [2])]
        state = sprints.sprint_states(rows)[SID]
        self.assertEqual(state.messages[0].lost_turns, 4)
        self.assertIsNone(sprints.retry_step(state, ms(clock) + 10 ** 9))
        self.assertEqual(sprints.unwakeable_since(state), at(60))  # the first loss, not the fourth

        rows += [row(seq + 2, clock + 90, event_log.SPRINT_MESSAGED, {"goal": "g", "text": "again"})]
        state = sprints.sprint_states(rows)[SID]
        self.assertIsNone(sprints.unwakeable_since(state))
        self.assertIsNone(sprints.retry_step(state, ms(clock) + 10 ** 9))
        first = state.messages[0]
        self.assertEqual((first.lost_at, first.first_lost_at, first.lost_turns, first.retries, first.retried_at,
                          first.retry_ok), (None, None, 0, 0, None, None))

    def test_tries_that_all_fail_to_send_give_up_and_a_try_that_sent_waits_for_the_manager(self):
        rows = [row(1, 0, event_log.GOAL_STATED, {"goal": "make the importer resumable"}),
                row(2, 1, event_log.SPRINT_MESSAGED, {"goal": "g", "text": "keep the schema"}),
                row(3, 10, event_log.SPRINT_READ, {"through": 2}),
                lost(4, 60, [2])]
        seq, clock = 5, 200
        for tried in range(1, sprints.RETRY_LIMIT + 1):
            self.assertIsNone(sprints.unwakeable_since(sprints.sprint_states(rows)[SID]))
            rows += [retried(seq, clock, [2], ok=False)]
            seq, clock = seq + 1, clock + 200
        state = sprints.sprint_states(rows)[SID]
        self.assertEqual((state.messages[0].lost_turns, state.messages[0].retries), (1, sprints.RETRY_LIMIT))
        self.assertIsNone(sprints.retry_step(state, ms(clock) + 10 ** 9))
        self.assertEqual(sprints.unwakeable_since(state), at(60))
        # the same tries with the last one sent: the manager has its message and its turn may still be running
        sent = rows[:-1] + [retried(seq, clock, [2], ok=True)]
        self.assertIsNone(sprints.unwakeable_since(sprints.sprint_states(sent)[SID]))
        # a try that failed before the limit gives nothing up
        early = rows[:-2]
        self.assertIsNone(sprints.unwakeable_since(sprints.sprint_states(early)[SID]))
        # an owner message gives the tries back
        again = rows + [row(seq, clock, event_log.SPRINT_MESSAGED, {"goal": "g", "text": "again"})]
        self.assertIsNone(sprints.unwakeable_since(sprints.sprint_states(again)[SID]))

    def test_a_console_run_stopped_message_does_not_give_the_tries_back(self):
        rows = [row(1, 0, event_log.GOAL_STATED, {"goal": "make the importer resumable"}),
                row(2, 1, event_log.SPRINT_MESSAGED, {"goal": "g", "text": "keep the schema"}),
                row(3, 10, event_log.SPRINT_READ, {"through": 2}),
                lost(4, 60, [2])]
        seq, clock = 5, 200
        for _ in range(sprints.RETRY_LIMIT):
            rows += [retried(seq, clock, [2], ok=False)]
            seq, clock = seq + 1, clock + 200
        self.assertEqual(sprints.unwakeable_since(sprints.sprint_states(rows)[SID]), at(60))
        # the console's own word that a run stopped is not the owner's: the give-up and the counts stay
        rows += [row(seq, clock, event_log.SPRINT_MESSAGED,
                     {"goal": "g", "text": "run stopped", sprints.ENGINE_STOP: "k1"})]
        state = sprints.sprint_states(rows)[SID]
        self.assertEqual(sprints.unwakeable_since(state), at(60))
        first = state.messages[0]
        self.assertEqual((first.lost_at, first.first_lost_at, first.lost_turns, first.retries),
                         (at(60), at(60), 1, sprints.RETRY_LIMIT))
        # a later owner message still gives them back
        rows += [row(seq + 1, clock + 1, event_log.SPRINT_MESSAGED, {"goal": "g", "text": "again"})]
        self.assertIsNone(sprints.unwakeable_since(sprints.sprint_states(rows)[SID]))

    def test_a_retried_row_carries_the_mode_a_wake_wrote_into_the_sprint(self):
        rows = [row(1, 0, event_log.GOAL_STATED, {"goal": "make the importer resumable"}),
                row(2, 1, event_log.SPRINT_MESSAGED, {"goal": "g", "text": "keep the schema"}),
                row(3, 10, event_log.SPRINT_READ, {"through": 2}), lost(4, 60, [2])]
        self.assertIsNone(sprints.sprint_states(rows)[SID].permission)
        rows += [row(5, 200, event_log.SPRINT_RETRIED, {
            "covers": [2], "route": "retry_wake", "ok": True,
            "permission": {"mode": "bypassPermissions", "reason": "rules in place"}})]
        mode = sprints.sprint_states(rows)[SID].permission
        self.assertEqual((mode.mode, mode.reason), ("bypassPermissions", "rules in place"))

    def test_a_replied_message_is_not_lost_and_the_rows_are_kept_by_retention(self):
        rows = [row(1, 0, event_log.GOAL_STATED, {"goal": "make the importer resumable"}),
                row(2, 1, event_log.SPRINT_MESSAGED, {"goal": "g", "text": "keep the schema"}),
                row(3, 10, event_log.SPRINT_READ, {"through": 2}),
                row(4, 20, event_log.SPRINT_ANSWERED, {"message": 2, "reply": "done"})]
        state = sprints.sprint_states(rows)[SID]
        self.assertEqual(sprints.lost_reads(state, ms(5), ms(60), None), ())
        self.assertEqual({event_log.SPRINT_TURN_LOST, event_log.SPRINT_RETRIED}
                         - event_log.KEPT_KINDS, set())

    def test_a_stop_hook_sets_the_turn_end_and_every_other_row_keeps_it(self):
        base = {"session_id": "s1", "cwd": "/srv/p00", "repo": "/srv/p00"}

        def hook(seq, seconds, event, **more):
            return Event(seq, at(seconds), event_log.SESSION_HOOK, None,
                         {**base, "event": event, "received_ms": ms(seconds), **more})

        rows = [hook(1, 1, "SessionStart")]
        self.assertIsNone(sessions.session_states(rows)["s1"].turn_ms)
        rows += [hook(2, 2, "Stop")]
        self.assertEqual(sessions.session_states(rows)["s1"].turn_ms, ms(2))
        rows += [hook(3, 3, "PermissionRequest", tool_name="Bash"),
                 hook(4, 4, "Notification", notification_type="other"),
                 Event(5, at(5), event_log.SESSION_SEEN, None, {**base, "state": "working"})]
        self.assertEqual(sessions.session_states(rows)["s1"].turn_ms, ms(2))
        rows += [hook(6, 6, "StopFailure", error="server_error")]
        self.assertEqual(sessions.session_states(rows)["s1"].turn_ms, ms(6))
        rows += [Event(7, at(7), event_log.SESSION_PROFILE, None,
                       {"session_id": "s1", "profile": "work"})]
        self.assertEqual(sessions.session_states(rows)["s1"].turn_ms, ms(6))


if __name__ == "__main__":
    unittest.main()
