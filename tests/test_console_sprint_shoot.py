"""`sprint ask` (`look_card`) checks a look card against the shoot that took its pictures (issue 2707).

A shoot is the `look/<head>/` folder of an engine run the ledger records for the card's issue; a folder shaped like one
anywhere else, or one the engine's run never took, is no shoot.

Run: just agent-workflow-tests
"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.console import look_card
from agent_tools.delivery import engine_ledger, look_shoot
from tests.land_ledger_support import LedgerMaker

TIER = "fast"

HEAD = "a" * 40
NEW_STATE = "This page state is new at this head and has no earlier picture."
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

    def shoot(self, **names):
        """A shoot's folder holding `names` (run -> file names), and the stop's pictures `look_shoot.listed` names."""
        for run in ("before", "after"):  # a shoot always leaves both folders, `before/` empty for a new state
            (self.final / run).mkdir(parents=True, exist_ok=True)
        for run, found in names.items():
            for name in found:
                (self.final / run / name).parent.mkdir(parents=True, exist_ok=True)
                (self.final / run / name).write_bytes(b"png")
        return look_shoot.listed(self.final, {"before": [], "after": [], **names})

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
            self.assertIn("only a shoot's after file", str(caught.exception))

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
            self.assertIn("only a shoot's after file", str(caught.exception))

    def test_a_shoot_that_listed_no_picture_gives_no_after_only_card(self):
        (self.final / "before").mkdir(parents=True)
        (self.final / "after").mkdir()
        with self.assertRaises(look_card.Refused):
            self.checked(self.card((str(self.final / "after" / "settings-1280.png"), "after")))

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
        stop = look_shoot.shot_pictures(str(run), HEAD)
        with mock.patch.object(engine_ledger, "runs_root", return_value=home / ".agents" / "state" / "engine" / "runs"):
            checked = look_card.checked_against_shoot(self.card((stop[0]["path"], "after")))
        self.assertEqual(checked["questions"][0]["pictures"][0]["line"], NEW_STATE)


if __name__ == "__main__":
    unittest.main()
