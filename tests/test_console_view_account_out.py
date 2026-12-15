"""The row of a sprint whose manager waits on its account's reset (issue 2400); the fixtures are those of `test_console_view`."""
import dataclasses
import unittest

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from agent_tools.console import guest
from agent_tools.console.capacity import MoveNote
from agent_tools.console import view
from agent_tools.console.manager import UNKNOWN_PROFILE, session_name
from agent_tools.console.view import _headline, derive_view
from agent_tools.console.sprints import NOT_PICKED_UP_AFTER_MS, WAITING, Manager, Message
from .test_console_view import (A, NAME, R, T0, T0_MS, MIN, U, SessionMovement, entry, iso, line, moving, out, reported, session,
                                sprint, started, state, with_manager)

TIER = "fast"

KNOWN = "its account has no allowance left until"
UNKNOWN = "its account has no allowance left, reset time unknown"
NO_ACCOUNT_TEXT = "no account is signed in and included to run it"
STEP = {"move": "Press Move to another account", "signout": "Sign out work"}
MOVING = "its account has no allowance left; the console is moving the manager to an account with room"


def out_until(until):
    """The `out` capacity with the profile's reset set to `until` (None: no reset known)."""
    capacity = out()
    capacity["profiles"][0]["out_until"] = until
    return capacity


class AccountOutRowTest(unittest.TestCase):
    sprint = with_manager(started(A))

    def row(self, capacity):
        return entry(line(self.sprint, T0_MS + 5 * MIN, capacity=capacity))

    def test_the_row_says_its_account_has_no_allowance_left_until_the_reset(self):
        shown = self.row(out_until(U))
        self.assertEqual((shown["now_text"], shown["state_text"], shown["manager_text"]), (KNOWN,) * 3)
        self.assertEqual((shown["now_until"], shown["state_until"], shown["manager_until"]), (U,) * 3)

    def test_with_no_known_reset_each_line_says_the_reset_time_is_unknown_and_none_ends_at_until(self):
        shown = self.row(out_until(None))
        self.assertEqual((shown["now_text"], shown["state_text"], shown["manager_text"]), (UNKNOWN,) * 3)
        self.assertEqual((shown["now_until"], shown["state_until"], shown["manager_until"]), (None,) * 3)
        for words in ("now_text", "state_text", "manager_text"):
            self.assertFalse(shown[words].endswith("until"), words)


class NoAccountRowTest(unittest.TestCase):
    """A manager waiting because no account is signed in and included is not out of allowance."""
    unready = dataclasses.replace(started(A), manager=Manager(WAITING, T0, reason="no_account"))

    def test_the_row_says_no_account_can_run_it_not_that_its_allowance_is_gone(self):
        first = dataclasses.replace(sprint(A), manager=self.unready.manager)
        shown = entry(line(first, T0_MS + 5 * MIN))
        self.assertEqual((shown["now_text"], shown["manager_text"]), (NO_ACCOUNT_TEXT,) * 2)
        self.assertNotIn("allowance", shown["manager_text"])

    def test_a_mark_on_it_is_not_a_wait_on_a_reset(self):
        marked = dataclasses.replace(self.unready, no_progress_at=iso(T0_MS + MIN))
        shown = line(marked, T0_MS + 5 * MIN)
        self.assertEqual(entry(shown)["ball"], "owner")
        self.assertEqual([i["reason"] for i in shown["inbox"]["open"]], ["progress"])
        # the neighbouring case the change does alter: the same mark on a started manager whose account is used up
        waiting = line(AccountOutOwnerTest.marked, T0_MS + 5 * MIN, capacity=out())
        self.assertNotEqual(entry(waiting)["ball"], "owner")
        self.assertEqual(entry(waiting)["now_text"], KNOWN)
        self.assertEqual([i for i in waiting["inbox"]["open"] if i["reason"] == "progress"], [])


class AccountOutOwnerTest(unittest.TestCase):
    marked = dataclasses.replace(with_manager(started(A)), no_progress_at=iso(T0_MS + MIN))

    def shown(self, capacity):
        return line(self.marked, T0_MS + 5 * MIN, capacity=capacity)

    def test_a_marked_sprint_waiting_on_its_reset_is_not_the_owners_and_has_no_no_progress_card(self):
        shown = self.shown(out())
        row = entry(shown)
        self.assertNotEqual(row["ball"], "owner")
        self.assertEqual((row["now_text"], row["now_until"]), (KNOWN, U))
        self.assertEqual((row["turn"], row["turn_until"]), ("paused", U))
        self.assertEqual([i for i in shown["inbox"]["open"] if i["reason"] == "progress"], [])
        self.assertEqual(shown["statement"]["inbox_items"], 0)
        self.assertEqual(shown["statement"]["headline"], "You're done for now")

    def test_the_same_marked_sprint_whose_account_has_room_is_the_owners_with_its_card(self):
        shown = self.shown(None)
        row = entry(shown)
        self.assertEqual((row["ball"], row["turn"]), ("owner", "owner"))
        self.assertEqual([i["reason"] for i in shown["inbox"]["open"]], ["progress"])
        self.assertEqual(shown["statement"]["inbox_items"], 1)

    def test_a_guest_sees_the_same_wait_and_no_no_progress_card_for_the_sprint(self):
        inputs = {"states": [state("p00", 1)], "sprints": {A: self.marked}, "capacity": out(),
                  "now_ms": T0_MS + 5 * MIN}
        shown = derive_view(**guest.scoped(inputs, frozenset({"p00"})))
        row = entry(shown)
        self.assertNotEqual(row["ball"], "owner")
        self.assertEqual((row["now_text"], row["now_until"]), (KNOWN, U))
        self.assertEqual([i for i in shown["inbox"]["open"] if i["reason"] == "progress"], [])
        self.assertEqual(shown["statement"]["inbox_items"], 0)

    def test_a_guest_view_of_a_sprint_on_an_account_with_room_keeps_its_no_progress_card(self):
        inputs = {"states": [state("p00", 1)], "sprints": {A: self.marked}, "capacity": None,
                  "now_ms": T0_MS + 5 * MIN}
        shown = derive_view(**guest.scoped(inputs, frozenset({"p00"})))
        self.assertEqual([i["reason"] for i in shown["inbox"]["open"]], ["progress"])
        # the neighbouring case the change does alter: the same sprint with its manager's account used up
        out_inputs = {**inputs, "capacity": out()}
        waiting = derive_view(**guest.scoped(out_inputs, frozenset({"p00"})))
        self.assertNotEqual(entry(waiting)["ball"], "owner")
        self.assertEqual(entry(waiting)["now_text"], KNOWN)
        self.assertEqual([i for i in waiting["inbox"]["open"] if i["reason"] == "progress"], [])

    def test_a_guest_reads_a_listed_manager_on_another_account_than_its_record_as_the_owner_does(self):
        """The record says `work` (room) and the listed session runs under `home` (out): the guest's row waits as the owner's (issue 2539)."""
        capacity = out("home")
        capacity["profiles"].append({"profile": "work", "state": "ok", "week_left": 50, "five_hour_left": 50,
                                     "next_reset": None, "out_until": None, "read_at": T0})
        listed = dataclasses.replace(session("s-1", "idle", name=NAME), profile="home")
        inputs = {"states": [state("p00", 1)], "sprints": {A: self.marked}, "capacity": capacity,
                  "sessions": [listed], "now_ms": T0_MS + 5 * MIN}
        owner = entry(derive_view(**inputs))
        guest_row = entry(derive_view(**guest.scoped(inputs, frozenset({"p00"}))))
        self.assertEqual(owner["now_text"], KNOWN)
        self.assertEqual((guest_row["now_text"], guest_row["now_until"], guest_row["ball"]),
                         (owner["now_text"], owner["now_until"], owner["ball"]))


class AccountOutMessageTest(unittest.TestCase):
    WAITING = "waiting for the manager's return"

    def row(self, now_ms, capacity, kind="text", **fields):
        sprint = dataclasses.replace(with_manager(started(A)), messages=(Message(9, kind, T0, None, "hi", **fields),))
        return entry(line(sprint, now_ms, capacity=capacity))

    def message(self, now_ms, capacity, **fields):
        return self.row(now_ms, capacity, **fields)["messages"][0]

    def test_a_message_to_a_manager_out_until_the_reset_reads_waiting_with_the_time(self):
        for now in (T0_MS + MIN, T0_MS + NOT_PICKED_UP_AFTER_MS + MIN):
            with self.subTest(now=now):
                shown = self.message(now, out())
                self.assertEqual((shown["state"], shown["state_text"], shown["state_until"], shown["action_text"]),
                                 ("waiting", self.WAITING, U, None))
        self.assertIsNone(self.message(T0_MS + MIN, out_until(None))["state_until"])
        self.assertEqual(self.message(T0_MS + MIN, out_until(None))["state"], "waiting")

    def test_a_persisted_waiting_row_whose_reset_has_passed_no_longer_makes_a_message_wait(self):
        reset = T0_MS + 10 * MIN
        waiting = dataclasses.replace(
            sprint(A), manager=Manager(WAITING, T0, until=iso(reset)), messages=(Message(9, "text", T0, None, "hi"),))
        for now, state in ((reset - MIN, "waiting"), (reset + MIN, "not_picked_up")):
            with self.subTest(now=now):
                shown = entry(line(waiting, now))["messages"][0]
                self.assertEqual((shown["state"], shown["state_until"]), (state, iso(reset) if state == "waiting" else None))

    def test_the_same_message_with_the_account_having_room_reads_sent_then_not_picked_up(self):
        self.assertEqual(self.message(T0_MS + MIN, None)["state"], "sent")
        late = self.message(T0_MS + NOT_PICKED_UP_AFTER_MS + MIN, None)
        self.assertEqual((late["state"], late["state_until"]), ("not_picked_up", None))

    def test_a_message_read_replied_to_or_held_is_not_waiting(self):
        for fields, state in (({"read_at": T0}, "picked_up"), ({"reply": "ok"}, "replied")):
            with self.subTest(fields=fields):
                self.assertEqual(self.message(T0_MS + MIN, out(), **fields)["state"], state)

    def test_the_approval_entry_waits_too_but_a_held_one_does_not(self):
        waiting = self.row(T0_MS + MIN, out(), "approved")["approval"]
        self.assertEqual((waiting["state"], waiting["state_until"]), ("waiting", U))
        held = self.row(T0_MS + MIN, out(), "approved", held=True)["approval"]
        self.assertEqual((held["state"], held["state_until"]), ("sent", None))


class AccountOutNoRoomTest(unittest.TestCase):
    """The no-room form (#2445, ADR-console-124): the manager is stopped and no account has room to move it to."""
    sprint = dataclasses.replace(with_manager(started(A)), messages=(Message(9, "text", T0, None, "hi"),))
    NOW = T0_MS + 6 * MIN

    def test_with_no_account_with_room_one_card_says_the_manager_is_stopped_until_the_reset_and_the_message_waits_for_it(self):
        shown = line(self.sprint, self.NOW, capacity=out(), no_room=[A])
        (card,) = [i for i in shown["inbox"]["open"] if i["reason"] == "account_out"]
        self.assertEqual((card["key"], card["action"], card["until"], card["sprint_id"]), (f"account-out/{A}", "wait", U, A))
        self.assertIn("stopped until", card["headline"])
        self.assertIn("reset", card["headline"])
        parts = {p["part"]: p["text"] for p in card["card_parts"]}
        self.assertIn("sign in or add an account with room", parts["steps"].lower())
        self.assertIn("wait for the reset", parts["steps"])
        self.assertEqual(card["steps_missing"], False)
        self.assertEqual((shown["statement"]["inbox_items"], shown["statement"]["headline"]),
                         (0, "Nothing needs you; 1 optional step"))
        message = entry(shown)["messages"][0]
        self.assertEqual((message["state"], message["state_until"], message["action_text"]), ("waiting", U, None))
        self.assertIn("no account has room", message["state_text"])
        self.assertNotIn("not picked up", message["state_text"])

    def test_with_no_known_reset_the_card_says_so_and_a_sprint_not_in_no_room_gets_no_wait_card(self):
        shown = line(self.sprint, self.NOW, capacity=out_until(None), no_room=[A])
        (card,) = [i for i in shown["inbox"]["open"] if i["reason"] == "account_out"]
        self.assertEqual((card["action"], card["until"]), ("wait", None))
        self.assertIn("reset time is unknown", card["headline"])
        plain = line(self.sprint, self.NOW, capacity=out())
        self.assertEqual([i for i in plain["inbox"]["open"] if i["reason"] == "account_out"], [])


class OptionalHeadlineTest(unittest.TestCase):
    def test_optional_steps_are_counted_apart_and_never_raise_the_needs_you_headline(self):
        for args, expected in (((0, False, False, 1, 0, 2), "Nothing needs you; 2 optional steps"),
                               ((1, False, False, 1, 0, 1), "1 card needs you"),
                               ((2, False, False, 1, 0, 3), "2 cards need you"),
                               ((0, True, False, 1, 0, 1), "The tracker cannot be read"),
                               ((0, False, False, 1, 1, 1), "A sprint's manager cannot hear the console"),
                               ((0, False, False, 1, 2, 3), "2 sprints' managers cannot hear the console")):
            with self.subTest(args=args):
                self.assertEqual(_headline(*args), expected)

    def test_a_deaf_manager_beside_an_account_out_card_still_reads_the_deaf_headline_and_sentence(self):
        B = "b" * 16
        deaf = reported(with_manager(started(A)), R)
        out_sprint = dataclasses.replace(with_manager(started(B)), manager=Manager("started", T0, "work", session_name("p00", B)))
        shown = derive_view(
            [state("p00", 1)], None, sprints={A: deaf, B: out_sprint},
            sessions=[session("s1", "idle", name=NAME)], now_ms=R + 2 * MIN, managers=True,
            capacity={**out(), "profiles": [{**out()["profiles"][0], "owner": "colleague"}]}, room=[B],
            movement=moving(sessions=(SessionMovement("s1", A, None, None, None, R + MIN, True),)))
        self.assertEqual([i["reason"] for i in shown["inbox"]["open"]], ["account_out"])
        self.assertEqual((shown["statement"]["inbox_items"], shown["statement"]["headline"], shown["statement"]["sentence"]),
                         (0, view.DEAF_HEADLINE, "Bring Ship the importer's manager back, or drop it."))


class AccountOutCardTest(unittest.TestCase):
    sprint = with_manager(started(A))
    marked = dataclasses.replace(sprint, no_progress_at=iso(T0_MS + MIN))
    NOW = T0_MS + 5 * MIN

    def shown(self, sprint, capacity=None, room=True, offer=None, owner=None):
        capacity = out() if capacity is None else capacity
        if owner is not None:
            capacity["profiles"][0]["owner"] = owner
        moves = {} if offer is None else {A: MoveNote("a note", offer)}
        return line(sprint, self.NOW, capacity=capacity, room=[A] if room else [], moves=moves)

    def cards(self, view):
        return [i for i in view["inbox"]["open"] if i["reason"] == "account_out"]

    def test_one_card_names_the_step_that_moves_the_manager_and_what_happens_otherwise(self):
        cases = (
            ("move", self.marked, True, "colleague"),
            ("signout", self.sprint, None, "colleague"),
            ("signout", self.sprint, False, "colleague"),
            ("signout", self.marked, False, "colleague"),
        )
        for action, sprint, offer, owner in cases:
            with self.subTest(action=action, offer=offer):
                view = self.shown(sprint, offer=offer, owner=owner)
                (card,) = self.cards(view)
                self.assertEqual((card["key"], card["action"], card["profile"], card["until"], card["sprint_id"]),
                                 (f"account-out/{A}", action, "work", U, A))
                parts = {p["part"]: p["text"] for p in card["card_parts"]}
                self.assertEqual(list(parts), ["what", "why", "steps", "after"])
                self.assertIn("resumes by itself", parts["after"])
                self.assertIn(STEP[action], parts["steps"])
                self.assertEqual([a for a, text in STEP.items() if text in parts["steps"]], [action])
                self.assertTrue(view["statement"]["sentence"].startswith("Optional"))
                self.assertNotIn("GitHub", view["statement"]["sentence"])
                # the card is optional: it raises no "needs you" and counts for no one (owner's fix on #2416)
                self.assertEqual((view["statement"]["inbox_items"], view["statement"]["headline"]),
                                 (0, "Nothing needs you; 1 optional step"))
                self.assertNotEqual(entry(view)["ball"], "owner")
                self.assertEqual(entry(view)["manager_text"], KNOWN)
        card = self.cards(self.shown(self.sprint, owner="colleague"))[0]
        self.assertIn("colleague", " ".join(p["text"] for p in card["card_parts"]))

    def test_a_marked_sprint_gets_the_card_an_unmarked_one_gets_and_none_names_continue(self):
        cases = ((None, None, None), ("signout", False, "colleague"), (None, False, None))
        for action, offer, owner in cases:
            with self.subTest(action=action):
                view = self.shown(self.marked, offer=offer, owner=owner)
                cards = self.cards(view)
                self.assertEqual([c["action"] for c in cards], [] if action is None else [action])
                unmarked = self.cards(self.shown(self.sprint, offer=offer, owner=owner))
                self.assertEqual([c["action"] for c in cards], [c["action"] for c in unmarked])
                for card in cards:
                    self.assertNotIn("Continue", " ".join(p["text"] for p in card["card_parts"]))

    def test_a_sprint_the_console_moves_itself_gets_no_card_a_calm_headline_and_a_row_saying_it_is_being_moved(self):
        for label, sprint in (("marked", self.marked), ("unmarked", self.sprint)):
            with self.subTest(label):
                shown = self.shown(sprint)
                self.assertEqual(self.cards(shown), [])
                self.assertEqual((shown["statement"]["inbox_items"], shown["statement"]["headline"]),
                                 (0, "You're done for now"))
                row = entry(shown)
                self.assertEqual((row["now_text"], row["state_text"], row["manager_text"]), (MOVING,) * 3)
                self.assertEqual((row["now_until"], row["state_until"], row["manager_until"]), (None,) * 3)
                self.assertEqual((row["turn"], row["turn_text"], row["turn_until"], row["sign"]),
                                 ("moving", "moving to another account", None, "moving"))
                self.assertEqual(shown["turns"]["text"], "1 moving to another account")

    def test_the_row_reads_the_reset_not_a_move_when_the_console_will_not_move_the_manager(self):
        for label, sprint in (("marked", self.marked), ("unmarked", self.sprint)):
            with self.subTest(label):
                unmoved = line(sprint, self.NOW, capacity=out(), room=[A], unmoved=[A])
                self.assertEqual(self.cards(unmoved), [])
                self.assertEqual(entry(unmoved)["manager_text"], KNOWN)
                self.assertEqual((entry(unmoved)["turn"], entry(unmoved)["turn_text"]), ("paused", "paused until"))
                owned = out()
                owned["profiles"][0]["owner"] = "colleague"
                self.assertEqual([c["action"] for c in self.cards(
                    line(sprint, self.NOW, capacity=owned, room=[A], unmoved=[A]))], ["signout"])

    def test_once_moved_the_manager_is_on_an_account_with_room_and_the_row_no_longer_speaks_of_the_account(self):
        moved = dataclasses.replace(self.marked, manager=with_manager(self.marked, "home").manager)
        row = entry(line(moved, self.NOW, capacity=out(), room=[]))
        for words in ("now_text", "state_text", "manager_text"):
            self.assertNotIn("allowance", row[words] or "", words)

    def test_a_stalled_sprint_gets_no_card_saying_nothing_is_to_press_since_the_console_will_not_move_it(self):
        for label, sprint in (("marked", self.marked), ("unmarked", self.sprint)):
            stalled = dataclasses.replace(sprint, stalled="the manager stopped again after it was brought back",
                                          stalled_at=iso(T0_MS + 2 * MIN))
            with self.subTest(label):
                self.assertEqual(self.cards(self.shown(stalled)), [])
                self.assertEqual([c["action"] for c in self.cards(self.shown(stalled, offer=True))], ["move"])
                self.assertEqual([c["action"] for c in self.cards(self.shown(stalled, owner="colleague"))], ["signout"])

    def test_there_is_no_card_without_room_or_without_a_step_that_holds_and_the_row_still_speaks(self):
        for label, view in (("no room", self.shown(self.marked, room=False, offer=True, owner="colleague")),
                            ("a note that offers no move", self.shown(self.sprint, offer=False)),
                            ("account has room", self.shown(self.marked, capacity={**out(), "profiles": []}, offer=True))):
            with self.subTest(label):
                self.assertEqual(self.cards(view), [])
                if label != "account has room":
                    self.assertEqual(entry(view)["manager_text"], KNOWN)
        self.assertEqual(self.shown(self.sprint, offer=False)["statement"]["inbox_items"], 0)


class AccountOutLiveSessionTest(unittest.TestCase):
    """The account a sprint is read against is the listed manager session's, the record's only when none is listed (issue 2539)."""
    sprint = with_manager(started(A))  # the record says `work`
    NOW = T0_MS + 5 * MIN

    def shown(self, capacity, listed_profile="home", **extra):
        listed = dataclasses.replace(session("s-1", "idle", name=NAME), profile=listed_profile)
        return line(self.sprint, self.NOW, capacity=capacity, sessions=[listed], room=[A], **extra)

    def test_a_listed_manager_on_another_account_than_its_record_is_read_against_that_account(self):
        room = out()
        room["profiles"].append({"profile": "home", "state": "ok", "week_left": 50, "five_hour_left": 50,
                                 "next_reset": None, "out_until": None, "read_at": T0})
        shown = self.shown(room)
        row = entry(shown)
        self.assertEqual([i for i in shown["inbox"]["open"] if i["reason"] == "account_out"], [])
        for words in ("manager_text", "now_text", "state_text"):
            self.assertNotIn("allowance", row[words] or "", words)
        self.assertNotIn(row["turn_text"], ("paused until", "moving to another account"))
        self.assertNotIn("another account", shown["turns"]["text"])
        home_out = out("home")
        home_out["profiles"].append({"profile": "work", "state": "ok", "week_left": 50, "five_hour_left": 50,
                                     "next_reset": None, "out_until": None, "read_at": T0})
        home_out["profiles"][0]["owner"] = "colleague"
        shown = self.shown(home_out)
        (card,) = [i for i in shown["inbox"]["open"] if i["reason"] == "account_out"]
        self.assertEqual(card["profile"], "home")
        self.assertIn("home", " ".join(p["text"] for p in card["card_parts"]))
        self.assertNotIn("work", " ".join(p["text"] for p in card["card_parts"]))
        self.assertEqual(entry(shown)["manager_text"], KNOWN)

    def test_a_working_listed_manager_gets_no_move_and_is_not_drawn_as_moving(self):
        working = dataclasses.replace(session("s-1", "working", name=NAME), profile="work")
        capacity = out()
        capacity["profiles"].append({"profile": "home", "state": "ok", "week_left": 50, "five_hour_left": 50,
                                     "next_reset": None, "out_until": None, "read_at": T0})
        for label, moves in (("a note offers the move", {A: MoveNote("a note", True)}), ("no note", {})):
            with self.subTest(label):
                shown = line(self.sprint, self.NOW, capacity=capacity, sessions=[working], room=[A], moves=moves)
                self.assertEqual([c["action"] for c in shown["inbox"]["open"] if c["reason"] == "account_out"], [])
                row = entry(shown)
                self.assertNotIn(row["now_text"], (MOVING, view.MOVING_TO_ROOM_TEXT))
                self.assertNotEqual((row["turn"], row["turn_text"]), ("moving", "moving to another account"))
                self.assertNotIn("moving to another account", shown["turns"]["text"])
        shown = line(self.sprint, self.NOW, capacity=capacity, sessions=[working], room=[A])
        self.assertEqual((entry(shown)["now_text"], entry(shown)["manager_text"]), (KNOWN, KNOWN))
        owned = {**capacity, "profiles": [{**capacity["profiles"][0], "owner": "colleague"}, *capacity["profiles"][1:]]}
        shown = line(self.sprint, self.NOW, capacity=owned, sessions=[working], room=[A],
                     moves={A: MoveNote("a note", True)})
        self.assertEqual([c["action"] for c in shown["inbox"]["open"] if c["reason"] == "account_out"], ["signout"])

    def live(self, sid, state, profile, state_ms=None):
        return dataclasses.replace(session(sid, state, name=NAME), profile=profile, state_ms=state_ms)

    def room_on(self, out_profile, *with_room):
        capacity = out(out_profile)
        capacity["profiles"].extend({"profile": p, "state": "ok", "week_left": 50, "five_hour_left": 50,
                                     "next_reset": None, "out_until": None, "read_at": T0} for p in with_room)
        capacity["profiles"][0]["owner"] = "colleague"
        return capacity

    def cards(self, shown):
        return [(c["action"], c["profile"]) for c in shown["inbox"]["open"] if c["reason"] == "account_out"]

    def draws_nothing(self, shown):
        self.assertEqual(self.cards(shown), [])
        self.assertEqual([c for c in shown["inbox"]["open"] if c["reason"] == "account_out"], [])  # no Move action either
        self.assertIs(entry(shown)["move"], False)  # the row draws no Move button from a note offered for an account that is not known
        self.assertNotIn("allowance", " ".join(entry(shown)[k] or "" for k in ("now_text", "state_text", "manager_text")))

    def test_sessions_of_one_manager_name_on_two_accounts_read_as_unknown_whatever_their_rank(self):
        """The mirror image of the real case: ids 8e6d85f2 (stopped, `work`), de0e1345 (working, `home`), f961bf27 (failed, `home`),
        with `home` out. The unended sessions name two accounts, so the account is unknown: no card, no Move, no wait. The real
        nodocom case is the service test `test_the_real_nodocom_case_...`."""
        listed = [self.live("8e6d85f2", "idle", "work", 100), self.live("de0e1345", "working", "home", 200),
                  self.live("f961bf27", "limit", "home", 50)]
        shown = line(self.sprint, self.NOW, capacity=self.room_on("home", "work"), sessions=listed, room=[A],
                     moves={A: MoveNote("a note", True)})
        self.draws_nothing(shown)

    def test_an_older_idle_session_on_one_account_beside_a_newer_one_on_another_reads_as_unknown_and_draws_no_card_or_move_offer(self):
        capacity = self.room_on("home", "work")
        for label, older, newer in (("the newer session is on the account that is out", "work", "home"),
                                    ("the newer session is on the account with room", "home", "work")):
            with self.subTest(label):
                listed = [self.live("a-1", "idle", older, 100), self.live("a-2", "idle", newer, 200)]
                shown = line(self.sprint, self.NOW, capacity=capacity, sessions=listed, room=[A],
                             moves={A: MoveNote("a note", True)})
                self.draws_nothing(shown)

    def test_sessions_of_one_rank_on_different_accounts_leave_the_account_unknown_and_nothing_is_drawn(self):
        for label, listed in (
                ("two work", [self.live("a-1", "working", "work", 100), self.live("a-2", "working", "home", 100)]),
                ("two as new", [self.live("a-1", "idle", "work", 100), self.live("a-2", "idle", "home", 100)])):
            with self.subTest(label):
                shown = line(self.sprint, self.NOW, capacity=self.room_on("home", "work"), sessions=listed, room=[A],
                             moves={A: MoveNote("a note", True)})
                self.assertEqual(self.cards(shown), [])
                self.assertNotIn("allowance", " ".join(entry(shown)[k] or "" for k in ("now_text", "state_text", "manager_text")))

    def test_a_listed_session_with_no_known_profile_draws_no_wait_from_the_record_alone(self):
        """The record says `work`, which is out; the one listed session's account is unknown (the profile the service gives
        a session no row and no listing places): the account is unknown, not the record's. A session with no profile at all
        says nothing about its account and the record's is read."""
        capacity = self.room_on("work", "home")
        shown = line(self.sprint, self.NOW, capacity=capacity, sessions=[self.live("a-1", "idle", UNKNOWN_PROFILE)], room=[A],
                     moves={A: MoveNote("a note", True)})
        self.assertEqual(self.cards(shown), [])
        self.assertNotIn("allowance", " ".join(entry(shown)[k] or "" for k in ("now_text", "state_text", "manager_text")))
        shown = line(self.sprint, self.NOW, capacity=capacity, sessions=[], room=[A])  # none listed: the record's
        self.assertEqual(self.cards(shown), [("signout", "work")])
        shown = line(self.sprint, self.NOW, capacity=capacity, sessions=[self.live("a-1", "idle", None)], room=[A])
        self.assertEqual(self.cards(shown), [("signout", "work")], "a session with no profile at all says nothing: the record's")
