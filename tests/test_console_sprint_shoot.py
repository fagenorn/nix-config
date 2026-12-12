"""`sprint ask` (`look_card`) checks a look card against the shoot that took its pictures (issue 2707).

A shoot is the pictures of a `stop_reached` event the engine's run records for the card's issue, in its
`look/<head>/` folder; a folder shaped like one anywhere else, files now in a run directory the run never recorded, or
a recorded pair whose before file has since gone, is no after-only shoot.

Run: just agent-workflow-tests
"""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.console import look_card
from agent_tools.delivery import engine_ledger, look_shoot
from tests.land_ledger_support import LedgerMaker

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

TIER = "fast"

HEAD = "a" * 40


def record_ids(final):
    """The `ids.json` a shoot writes into `final`: run -> file name -> sha256 of the bytes it copied."""
    ids = {run: {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted((final / run).glob("*.png"))}
           for run in ("before", "after")}
    (final / "ids.json").write_text(json.dumps(ids), encoding="utf-8")
NEW_STATE = "No picture was taken of this page state in the before run, so the shoot cannot tell whether the before run ran it."
OPTIONS = ["Approve this version", "Ask for changes"]


class LookCardAgainstShootTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch = Path(scratch.name)
        self.run_dir = self.scratch / "run"
        self.final = self.run_dir / "look" / HEAD

    def checked(self, card):
        """`card` read against the one run directory this case names for issue 7 (and none for another issue)."""
        return look_card.checked_against_shoot(card, lambda issue: [self.run_dir] if issue == 7 else [])

    def record(self, stop, run_dir=None, head=HEAD):
        """The `stop_reached` event the engine appends to a run's ledger for `stop`'s pictures."""
        event = {"event": "stop_reached", "at": "2026-12-12T09:00:00Z", "step": "looking", "stop": "awaiting-look",
                 "need": "owner-look", "look": {"head": head, "pictures": stop}}
        with ((run_dir or self.run_dir) / "events.jsonl").open("a", encoding="utf-8") as events:
            events.write(json.dumps(event) + "\n")

    def shoot(self, **names):
        """A shoot's folder holding `names` (run -> file names); the stop's pictures `look_shoot.shot_pictures` lists, recorded."""
        for run in ("before", "after"):  # a shoot always leaves both folders, `before/` empty for a new state
            (self.final / run).mkdir(parents=True, exist_ok=True)
        for run, found in names.items():
            for name in found:
                (self.final / run / name).parent.mkdir(parents=True, exist_ok=True)
                (self.final / run / name).write_bytes(f"{run}/{name}".encode())  # each picture has bytes, so an id, of its own
        record_ids(self.final)
        stop = look_shoot.shot_pictures(str(self.run_dir), HEAD)
        self.record(stop)
        return stop

    def card(self, *members):
        question = {"question": "Does the page look right?", "blocks": "the settings slice", "options": OPTIONS,
                    "recommended": OPTIONS[0],
                    "look": {"issue": 7, "pr": 12, "head": HEAD, "approve": OPTIONS[0]},
                    "pictures": [{"file": path, "line": "what to look at", **({"pair": pair} if pair else {})}
                                 for path, pair in members]}
        return {"questions": [question]}

    def test_a_state_the_before_run_made_no_picture_for_gets_the_shoots_line_on_its_after_picture(self):
        stop = self.shoot(after=["settings-1280.png", "settings-390.png"])
        after, detail = (item["path"] for item in stop if item["kind"] in ("after", "picture"))
        checked = self.checked(self.card((after, "after"), (detail, None)))
        lines = [(m["line"], m.get("pair")) for m in checked["questions"][0]["pictures"]]
        self.assertEqual(lines, [(NEW_STATE, "after"), ("what to look at", None)])
        self.assertNotIn("new", NEW_STATE)  # the recipe writes nothing for a state it does not know: that is no proof of a new page
        self.assertNotIn("main", NEW_STATE + look_card.LONE_AFTER)  # the shoot's before run is the integration branch, `develop` for some projects

    def test_an_after_only_card_that_leaves_out_another_picture_of_the_after_run_is_refused(self):
        stop = self.shoot(after=["settings-1280.png", "settings-390.png"])
        after = next(item["path"] for item in stop if item["kind"] == "after")
        with self.assertRaises(look_card.Refused) as caught:
            self.checked(self.card((after, "after")))
        self.assertIn("leave out none the shoot took", str(caught.exception))

    def test_the_new_state_sentence_on_a_picture_but_the_after_one_is_refused(self):
        stop = self.shoot(after=["settings-1280.png", "settings-390.png"])
        after, detail = (item["path"] for item in stop if item["kind"] in ("after", "picture"))
        for sentence in ("This page state is new at this head.", NEW_STATE, " this PAGE state is new at this head. "):
            card = self.card((after, "after"), (detail, None))
            card["questions"][0]["pictures"][1]["line"] = sentence
            with self.subTest(sentence), self.assertRaises(look_card.Refused) as caught:
                self.checked(card)
            self.assertIn("question 1 picture 2 carries the sentence that says the state is new", str(caught.exception))

    def test_a_card_that_leaves_out_a_before_picture_the_shoot_made_is_refused(self):
        stop = self.shoot(before=["settings-1280.png"], after=["settings-1280.png"])
        after = next(item["path"] for item in stop if item["kind"] == "after")
        with self.assertRaises(look_card.Refused) as caught:
            self.checked(self.card((after, "after")))
        self.assertIn("question 1 leaves out the before picture the shoot made (settings-1280.png)",
                      str(caught.exception))

    def test_a_card_that_carries_the_pair_is_sent_as_given(self):
        stop = self.shoot(before=["settings-1280.png"], after=["settings-1280.png"])
        before, after = (next(item["path"] for item in stop if item["kind"] == kind) for kind in ("before", "after"))
        card = self.card((before, "before"), (after, "after"))
        self.assertEqual(self.checked(card), card)

    def test_an_after_only_card_whose_picture_no_shoot_took_is_refused(self):
        """Owner condition 2: only a shoot can give an after-only card, so it always carries the shoot's line."""
        for name, member in {"a file taken elsewhere": {"file": "/tmp/mine/after.png"},
                             "an uploaded picture id": {"picture": "1" * 64}}.items():
            with self.subTest(name), self.assertRaises(look_card.Refused) as caught:
                self.checked({"questions": [{
                    **self.card(("/x", "after"))["questions"][0],
                    "pictures": [{**member, "pair": "after", "line": "the settings page"}]}]})
            self.assertIn("Only the engine's shoot of a page state it took no picture of in the before run", str(caught.exception))

    def test_a_pair_the_card_carries_is_sent_as_given_whatever_its_files(self):
        card = self.card(("/tmp/mine/before.png", "before"), ("/tmp/mine/after.png", "after"))
        self.assertEqual(self.checked(card), card)

    def test_an_after_only_card_for_a_new_state_is_refused_when_the_shoot_paired_another_state(self):
        """The shoot's pair is settings; a card that marks only the new dashboard picture hides that comparison."""
        stop = self.shoot(before=["settings-1280.png"], after=["dashboard-1280.png", "settings-1280.png"])
        dashboard = next(item["path"] for item in stop if item["path"].endswith("after/dashboard-1280.png"))
        with self.assertRaises(look_card.Refused) as caught:
            self.checked(self.card((dashboard, "after")))
        self.assertIn("leaves out the before picture the shoot made (settings-1280.png)", str(caught.exception))

    def test_an_after_only_card_for_a_folder_no_shoot_made_is_refused(self):
        """A folder shaped like a shoot's, made by hand, is no shoot: its files are not what a shoot listed."""
        fake = self.scratch / "mine" / "look" / HEAD
        (fake / "before").mkdir(parents=True)
        (fake / "after").mkdir()
        (fake / "after" / "settings-1280.png").write_bytes(b"png")
        self.shoot(after=["settings-390.png"])
        real = self.final / "after" / "settings-390.png"
        cards = {"a folder outside every run": self.card((str(fake / "after" / "settings-1280.png"), "after")),
                 "a fake picture beside a shoot's after picture": self.card(
                     (str(real), "after"), (str(fake / "after" / "settings-1280.png"), None)),
                 "a shoot's after file under another head": {"questions": [{
                     **self.card((str(real), "after"))["questions"][0],
                     "look": {"issue": 7, "pr": 12, "head": "b" * 40, "approve": OPTIONS[0]}}]},
                 "a shoot of another issue": {"questions": [{
                     **self.card((str(real), "after"))["questions"][0],
                     "look": {"issue": 8, "pr": 12, "head": HEAD, "approve": OPTIONS[0]}}]}}
        for name, card in cards.items():
            with self.subTest(name), self.assertRaises(look_card.Refused) as caught:
                self.checked(card)
            self.assertIn("Only the engine's shoot of a page state it took no picture of in the before run", str(caught.exception))

    def test_an_after_only_card_for_files_no_recorded_stop_lists_is_refused(self):
        """Files in a run directory the engine never recorded as a stop's pictures are no shoot's."""
        (self.final / "before").mkdir(parents=True)
        (self.final / "after").mkdir()
        (self.final / "after" / "settings-1280.png").write_bytes(b"png")
        with self.assertRaises(look_card.Refused) as caught:
            self.checked(self.card((str(self.final / "after" / "settings-1280.png"), "after")))
        self.assertIn("Only the engine's shoot of a page state it took no picture of in the before run", str(caught.exception))

    def test_a_recorded_pair_whose_before_file_has_gone_is_not_an_after_only_shoot(self):
        stop = self.shoot(before=["settings-1280.png"], after=["settings-1280.png"])
        after = next(item["path"] for item in stop if item["kind"] == "after")
        Path(next(item["path"] for item in stop if item["kind"] == "before")).unlink()
        with self.assertRaises(look_card.Refused) as caught:
            self.checked(self.card((after, "after")))
        self.assertIn("leaves out the before picture the shoot made (settings-1280.png)", str(caught.exception))

    def test_an_after_only_card_is_refused_when_the_runs_shared_no_name_and_the_before_run_took_pictures(self):
        """No shared name lists the before run's picture as kind `picture`, but the before run did take it."""
        stop = self.shoot(before=["settings-1280.png"], after=["settings-1440.png"])
        after = next(item["path"] for item in stop if item["kind"] == "after")
        with self.assertRaises(look_card.Refused) as caught:
            self.checked(self.card((after, "after")))
        self.assertIn("leaves out the before picture the shoot made (settings-1280.png)", str(caught.exception))

    def test_a_card_that_marks_an_unpaired_detail_for_the_after_picture_is_refused(self):
        stop = self.shoot(after=["settings-1280.png", "settings-390.png"])
        after, detail = (item["path"] for item in stop if item["kind"] in ("after", "picture"))
        with self.assertRaises(look_card.Refused) as caught:
            self.checked(self.card((detail, "after"), (after, None)))
        self.assertIn("Only the engine's shoot of a page state it took no picture of in the before run", str(caught.exception))

    def test_a_recorded_stop_whose_pictures_lie_outside_the_runs_folder_is_no_shoot(self):
        outside = self.scratch / "elsewhere" / "after"
        outside.mkdir(parents=True)
        self.run_dir.mkdir()
        (outside / "settings-1280.png").write_bytes(b"png")
        self.record([{"kind": "after", "path": str(outside / "settings-1280.png")}])
        with self.assertRaises(look_card.Refused) as caught:
            self.checked(self.card((str(outside / "settings-1280.png"), "after")))
        self.assertIn("Only the engine's shoot of a page state it took no picture of in the before run", str(caught.exception))

    def test_a_shoot_that_listed_no_picture_gives_no_after_only_card(self):
        (self.final / "before").mkdir(parents=True)
        (self.final / "after").mkdir()
        with self.assertRaises(look_card.Refused):
            self.checked(self.card((str(self.final / "after" / "settings-1280.png"), "after")))

    def test_the_console_reads_ids_only_from_the_last_recorded_stop_of_the_head_and_an_id_less_stop_takes_no_after_only_card(self):
        """Issue 2707: a stop written before ids existed is never read by hashing its files, and a re-shoot's stop supersedes."""
        (self.final / "before").mkdir(parents=True)
        (self.final / "after").mkdir()
        picture = self.final / "after" / "settings-390.png"
        picture.write_bytes(b"the first shoot")
        first = hashlib.sha256(b"the first shoot").hexdigest()

        def card(ident):
            return {"look": {"issue": 7, "pr": 12, "head": HEAD, "approve": OPTIONS[0]},
                    "pictures": [{"picture": ident, "pair": "after", "line": "what to look at"}]}

        def refusal(ident):
            return look_card.shoot_refusal(1, card(ident), lambda issue: [self.run_dir] if issue == 7 else [])

        self.record([{"kind": "after", "path": str(picture)}])  # the shape written before ids: no `id`
        self.assertEqual(refusal(first), look_card.LONE_AFTER.format(n=1))  # its files hash to `first`, which names no stop's picture
        picture.write_bytes(b"the re-shoot")  # a re-shoot replaces the folder whole
        second = hashlib.sha256(b"the re-shoot").hexdigest()
        self.assertEqual(refusal(second), look_card.LONE_AFTER.format(n=1))  # until its stop is written
        self.record([{"kind": "after", "path": str(picture), "id": second}])
        self.assertEqual(refusal(first), look_card.LONE_AFTER.format(n=1))  # the superseded bytes
        self.assertIsNone(refusal(second))

    def test_a_later_run_of_the_issue_that_took_a_before_picture_supersedes_an_earlier_after_only_stop(self):
        """The runs come oldest first: the latest stop of the head is the shoot, not the first that lists the card's file."""
        stop = self.shoot(after=["settings-1280.png"])
        after = stop[0]["path"]
        newer = self.scratch / "newer"
        folder = newer / "look" / HEAD
        for run in ("before", "after"):
            (folder / run).mkdir(parents=True)
            (folder / run / "settings-1280.png").write_bytes(f"{run} again".encode())
        record_ids(folder)
        self.record(look_shoot.shot_pictures(str(newer), HEAD), newer)
        card = self.card((after, "after"))
        self.assertEqual(look_card.checked_against_shoot(card, lambda issue: [self.run_dir] if issue == 7 else [])["questions"][0]
                         ["pictures"][0]["line"], NEW_STATE)  # alone, the earlier run's stop is the shoot
        with self.assertRaises(look_card.Refused) as caught:
            look_card.checked_against_shoot(card, lambda issue: [self.run_dir, newer] if issue == 7 else [])
        self.assertIn("Only the engine's shoot of a page state it took no picture of in the before run", str(caught.exception))

    def test_a_failed_reshoot_of_the_head_leaves_no_earlier_after_only_card_standing(self):
        stop = self.shoot(after=["settings-1280.png"])
        card = self.card((stop[0]["path"], "after"))
        self.assertEqual(self.checked(card)["questions"][0]["pictures"][0]["line"], NEW_STATE)
        with (self.run_dir / "events.jsonl").open("a", encoding="utf-8") as events:
            events.write(json.dumps({"event": "stop_reached", "at": "2026-12-12T10:00:00Z", "step": "looking",
                                     "stop": "awaiting-look", "need": "owner-look",
                                     "look": {"head": HEAD, "reason": "the after run exited 3: browser missing"}}) + "\n")
        with self.assertRaises(look_card.Refused):
            self.checked(card)
        ids = {"questions": [{"look": card["questions"][0]["look"], "pictures": [{"picture": stop[0]["id"], "pair": "after"}]}]}
        self.assertEqual(look_card.shoot_refusal(1, ids["questions"][0], lambda issue: [self.run_dir]),
                         look_card.LONE_AFTER.format(n=1))

    def test_a_run_whose_ledger_cannot_be_read_supersedes_an_earlier_after_only_stop(self):
        """An unreadable newer ledger may hold the failed reshoot: the earlier listing stands only until a readable stop says otherwise."""
        stop = self.shoot(after=["settings-1280.png"])
        card = self.card((stop[0]["path"], "after"))
        newer = self.scratch / "newer"
        newer.mkdir()
        (newer / "events.jsonl").write_text("not an event\n", encoding="utf-8")
        with self.assertRaises(look_card.Refused):
            look_card.checked_against_shoot(card, lambda issue: [self.run_dir, newer] if issue == 7 else [])
        again = self.scratch / "again"  # a later readable stop of the head establishes the shoot again
        (again / "look" / HEAD / "before").mkdir(parents=True)
        (again / "look" / HEAD / "after").mkdir()
        (again / "look" / HEAD / "after" / "settings-1280.png").write_bytes(b"again")
        record_ids(again / "look" / HEAD)
        reshot = look_shoot.shot_pictures(str(again), HEAD)
        self.record(reshot, again)
        again_card = self.card((reshot[0]["path"], "after"))
        runs = lambda issue: [self.run_dir, newer, again] if issue == 7 else []  # noqa: E731
        self.assertEqual(look_card.checked_against_shoot(again_card, runs)["questions"][0]["pictures"][0]["line"], NEW_STATE)
        with (self.run_dir / "events.jsonl").open("a", encoding="utf-8") as events:  # a corrupt event after the stop, in its own run
            events.write("not an event\n")
        with self.assertRaises(look_card.Refused):
            self.checked(card)

    def test_a_before_item_outside_the_before_folder_is_still_a_before_the_card_leaves_out(self):
        """The ledger lets a `before` item lie anywhere under the head's folder: its kind, not its folder, makes it a before."""
        stop = self.shoot(after=["settings-1280.png"])
        odd = self.final / "odd" / "settings-1280.png"
        odd.parent.mkdir()
        odd.write_bytes(b"a before elsewhere")
        (self.run_dir / "events.jsonl").unlink()
        self.record(stop + [{"kind": "before", "path": str(odd), "id": hashlib.sha256(b"a before elsewhere").hexdigest()}])
        with self.assertRaises(look_card.Refused) as caught:
            self.checked(self.card((stop[0]["path"], "after")))
        self.assertIn("leaves out the before picture the shoot made (settings-1280.png)", str(caught.exception))

    def test_the_services_own_runs_root_names_the_runs_and_no_root_names_none(self):
        home = self.scratch / "home"
        home.mkdir()
        maker = LedgerMaker()
        maker.use_home(home)
        run = maker.run_of("deliver", issue=7, project="example/mine")
        elsewhere = self.scratch / "elsewhere"  # the process-wide root holds no run of the issue
        with mock.patch.object(engine_ledger, "runs_root", return_value=elsewhere):
            self.assertEqual(look_card.run_dirs_in(home / ".agents" / "state" / "engine" / "runs", "example/mine")(7), [run])
            self.assertEqual(look_card.run_dirs_in(None, "example/mine")(7), [])

    def test_a_later_look_stop_with_no_look_at_all_leaves_no_earlier_after_only_card_standing(self):
        """The states line removed from the issue: the next look stop is pictureless, names no head, and ends the earlier shoot."""
        stop = self.shoot(after=["settings-1280.png"])
        card = self.card((stop[0]["path"], "after"))
        with (self.run_dir / "events.jsonl").open("a", encoding="utf-8") as events:
            events.write(json.dumps({"event": "stop_reached", "at": "2026-12-12T10:00:00Z", "step": "looking",
                                     "stop": "checks-pending", "need": "retry"}) + "\n")  # another stop is no look stop
        self.assertEqual(self.checked(card)["questions"][0]["pictures"][0]["line"], NEW_STATE)
        with (self.run_dir / "events.jsonl").open("a", encoding="utf-8") as events:
            events.write(json.dumps({"event": "stop_reached", "at": "2026-12-12T11:00:00Z", "step": "looking",
                                     "stop": "awaiting-look", "need": "owner-look"}) + "\n")
        with self.assertRaises(look_card.Refused):
            self.checked(card)
        self.record(stop)  # a shoot of the head after it stands again
        self.assertEqual(self.checked(card)["questions"][0]["pictures"][0]["line"], NEW_STATE)

    def test_a_card_posted_without_one_of_two_pictures_of_identical_bytes_is_refused(self):
        """The ids are counted, not set: two files of the same bytes are two pictures, and the card holds both."""
        for run in ("before", "after"):
            (self.final / run).mkdir(parents=True)
        for name in ("new-w.png", "new-x.png"):
            (self.final / "after" / name).write_bytes(b"the same bytes")
        record_ids(self.final)
        self.record(look_shoot.shot_pictures(str(self.run_dir), HEAD))
        ident = hashlib.sha256(b"the same bytes").hexdigest()
        look = {"issue": 7, "pr": 12, "head": HEAD, "approve": OPTIONS[0]}

        def refusal(*pairs):
            card = {"look": look, "pictures": [{"picture": ident, "pair": pair} for pair in pairs]}
            return look_card.shoot_refusal(1, card, lambda issue: [self.run_dir] if issue == 7 else [])

        self.assertEqual(refusal("after"), look_card.LONE_AFTER.format(n=1))
        self.assertIsNone(refusal("after", None))
        self.assertEqual(refusal("after", None, None), look_card.LONE_AFTER.format(n=1))

    def test_the_ledger_lookup_is_scoped_to_the_project_of_the_asking_sprint(self):
        home = self.scratch / "home"
        home.mkdir()
        maker = LedgerMaker()
        maker.use_home(home)
        mine = maker.run_of("deliver", issue=7, project="example/mine")
        other = maker.run_of("deliver", issue=7, project="example/other")
        with mock.patch.object(engine_ledger, "runs_root", return_value=home / ".agents" / "state" / "engine" / "runs"):
            self.assertEqual(look_card.engine_run_dirs(7, "example/mine"), [mine])
            self.assertEqual(look_card.engine_run_dirs(7, "example/other"), [other])
            self.assertEqual(look_card.engine_run_dirs(7), [])  # no project to tell the two apart

    def test_the_engine_ledger_names_the_run_directories_of_the_cards_issue(self):
        home = self.scratch / "home"
        home.mkdir()
        maker = LedgerMaker()
        maker.use_home(home)
        run = maker.run_of("deliver", issue=7)
        maker.run_of("deliver", issue=8)
        (run / "look" / HEAD / "before").mkdir(parents=True)
        (run / "look" / HEAD / "after").mkdir()
        (run / "look" / HEAD / "after" / "settings-1280.png").write_bytes(b"png")
        record_ids(run / "look" / HEAD)
        stop = look_shoot.shot_pictures(str(run), HEAD)
        self.record(stop, run)
        with mock.patch.object(engine_ledger, "runs_root", return_value=home / ".agents" / "state" / "engine" / "runs"), \
                mock.patch.object(look_card, "sprint_project", return_value="example/project") as project:
            checked = look_card.checked_against_shoot(self.card((stop[0]["path"], "after")), root="/the/manager/root")
        project.assert_called_once_with("/the/manager/root")
        self.assertEqual(checked["questions"][0]["pictures"][0]["line"], NEW_STATE)


if __name__ == "__main__":
    unittest.main()
