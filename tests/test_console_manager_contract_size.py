"""The manager's rule book keeps every safety rule on its checklist (issue 2481).

Run: just agent-workflow-tests
"""
import re
import unittest

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_sprint_command import run_sprint

TIER = "fast"

# The word bound of part 5 (#2481) and the measured words the lead's eight standing rules added (issue 2694).
BASE_WORD_BOUND = 6750
LEAD_RULE_WORDS = 197
WORD_BOUND = BASE_WORD_BOUND + LEAD_RULE_WORDS

# The lead's eight standing rules (issue 2694) and the clauses a needle must also pin: each is stated once, so each needle matches once.
LEAD_RULES = (
    ("filing", r"only for planned work or for a fault that stops, corrupts or hides work"),
    ("tests and bounds", r"Never loosen, skip or edit a test or a bound to make a check pass"),
    ("look mark", r"check that the issue carries the look criterion"),
    ("status lines", r"says green only with the result"),
    ("plan cards", r"A plan card says plainly what will be built, one line each"),
    ("unanswered cards", r"unanswered for 15 minutes"),
    ("host declarations", r"a host declaration member never lands in the same change as the code that first accepts it"),
    ("look approvals", r"only from a look card carrying `look`"),
    ("filing: closed on merge", r"An issue is closed when its change merges"),
    ("tests and bounds: edited assertion named", r"name any edited existing assertion in the proof"),
    ("status lines: says what failed", r"It says what failed"),
    ("look mark: the slices it marks",
     r"Mark each slice that changes the look, a grant, the guard, a run's lifecycle or what the owner is asked, with one acceptance criterion"),
    ("look mark: a missing mark is added", r"when step 3 calls for it, adding it if missing"),
    ("asking: taste is named in the context", r"each answer that is a matter of taste named in `context`"),
)

# Each rule: a name and a regex matched against the text `sprint contract` prints, whitespace flattened.
CHECKLIST = (
    ("merge only at the matched head", r"pull request merge at its matched head"),
    ("rerun only a finished run", r"when every job of the run has finished"),
    ("rerun only at the current head", r"the run is at the current head of its pull request"),
    ("rerun at most twice per head commit", r"at most twice per head commit"),
    ("no administrator merge", r"never an administrator \(`--admin`\) merge"),
    ("a refused merge is reported, never asked", r"A merge the guard refuses is reported, never asked"),
    ("only issues not landed count against the report's bound", r"at most 200 of them neither `landed` nor `held`"),
    ("a wait is at most 24 hours ahead", r"`wait_until` is an ISO 8601 UTC time .{0,80}at most 24 hours ahead"),
    ("a wait carries its reason", r"A wait without a `wait_reason`, or a `wait_reason` without a `wait_until`, is refused"),
    ("never both a wait and a pause", r"never both a wait and a pause"),
    ("a pause stands until the next report", r"A pause stands until your next report"),
    ("a helper wait is at most 30 minutes and names the helper",
     r"`wait_until` at most 30 minutes ahead and a `wait_reason` that names the helper"),
    ("a card is raised at the moment of a hold", r"raise a card for whoever it waits on at the moment you hold it"),
    ("read the inbox at the start of every turn", r"Start every turn with `sprint inbox`"),
    ("end the turn once the closing report is sent", r"After a closing report, end your turn"),
    ("only an approved release card approves a release", r"Only an approved release card approves a release"),
    ("never record a look approval yourself", r"never record an approval yourself"),
    ("never write code", r"never write code"),
    ("never enter or create a worktree", r"Never enter or create a worktree yourself"),
    ("at most three deliveries at once", r"Run at most three at once per sprint"),
    ("no engine run for a live fault", r"never start `engine deliver` for an issue listed under `live_faults`"),
) + LEAD_RULES


class ManagerContractSizeTest(unittest.TestCase):
    def test_every_safety_rule_is_still_stated(self) -> None:
        text = " ".join(run_sprint("contract").stdout.split())
        for name, pattern in CHECKLIST:
            with self.subTest(rule=name):
                self.assertTrue(re.search(pattern, text), f"the rule book no longer states: {name}")

    def test_the_trim_kept_the_rules_the_checklist_does_not_list(self) -> None:
        text = " ".join(run_sprint("contract").stdout.split())
        for rule in ("never start another manager",
                     "answer it this turn: it is given back at most three times",
                     'each marked `"start": true`)'):
            with self.subTest(rule=rule):
                self.assertIn(rule, text)

    def test_the_trim_kept_the_batch_rules_of_starting_work(self) -> None:
        text = " ".join(run_sprint("contract").stdout.split())
        for rule in ("Run at most three at once per sprint, the issues of a batch included",
                     "through `engine deliver <n> --answer` (need `owner-decision`)",
                     "(need `retry`)"):
            with self.subTest(rule=rule):
                self.assertIn(rule, text)

    def test_the_trim_kept_the_at_once_rule_for_a_look_stop(self) -> None:
        text = " ".join(run_sprint("contract").stdout.split())
        self.assertIn("Handle each such stop at once:", text)

    def test_the_trim_kept_the_key_text_rule_for_any_question(self) -> None:
        questions = run_sprint("contract").stdout.partition("\n## Questions\n")[2].partition("\n## ")[0]
        self.assertIn("never ask for a key's text in an answer", questions)

    def test_the_review_restored_the_rules_the_trim_dropped(self) -> None:
        text = " ".join(run_sprint("contract").stdout.split())
        for rule in ("says it repeats an earlier ask and why",
                     "stall card (an hour of held work with no card open) never replaces yours",
                     "the console sends you this message once",
                     "the fix stops the harm and nothing more",
                     "one whose overlap the rule cannot settle",
                     "both keep working",
                     "in the nix-config repository",
                     "If you cannot read those documents from your session, apply these sentences",
                     "Only pictures of this sprint are accepted",
                     "the same questions in the same order",
                     "check `sprint recap` and your own replies first",
                     "Any refusal by the guard or the console of a merge or of a rerun is reported as Reporting says and never asked about."):
            with self.subTest(rule=rule):
                self.assertIn(rule, text)
        self.assertNotIn(". a picture", text)

    def test_each_shared_rule_is_stated_once(self) -> None:
        text = " ".join(run_sprint("contract").stdout.split())
        for name, needle in (
            ("the picture limits", "over 2 MiB"),
            ("the way back to the contract", "run `sprint contract` again"),
            ("the refused-merge report", "merge refused: "),
        ):
            with self.subTest(rule=name):
                self.assertEqual(text.count(needle), 1, f"{name} must be stated once")
        for name, pattern in LEAD_RULES:
            with self.subTest(rule=name):
                self.assertEqual(len(re.findall(pattern, text)), 1, f"{name} must be stated once")

    def test_the_rule_book_is_at_most_6947_words(self) -> None:
        words = len(run_sprint("contract").stdout.split())
        self.assertLessEqual(words, WORD_BOUND, f"the rule book is {words} words")


if __name__ == "__main__":
    unittest.main()
