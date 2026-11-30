"""Tests that the outline prompts state every rule the `outline-mapped` grader enforces (`engine_graders`)."""

from __future__ import annotations

import unittest

from agent_tools.delivery.engine_graders import GRADERS
from tests.engine_procedure_copies import PROCEDURES

TIER = "fast"

ISSUE = "# t\n\n## Acceptance criteria\n- [ ] [code] greet() returns the greeting\n- [ ] [code] `just lint` and `just test` pass\n"
SLICE = {"n": 1, "test": "t", "assertion": "a"}
CRITERIA = [{"id": "AC1", "slice": 1}, {"id": "AC2", "slice": 1}]


def grade(slices, criteria):
    return GRADERS["outline-mapped"].grade({"outline.slices": slices, "outline.criteria": criteria,
                                            "outline.issue_text": ISSUE})


def prompt(name: str) -> str:
    return " ".join((PROCEDURES / name).read_text("utf-8").split())


class OutlinePromptTest(unittest.TestCase):
    def test_the_grader_refuses_each_input_the_fix_prompt_must_teach(self):
        self.assertEqual(grade([SLICE], CRITERIA), "mapped")
        self.assertEqual(grade([dict(SLICE, n=3)], CRITERIA), "unmapped")
        self.assertEqual(grade([SLICE], [CRITERIA[0], dict(CRITERIA[0])]), "unmapped")
        self.assertEqual(grade([SLICE], [CRITERIA[0], {"id": "error path covered", "slice": 1}]), "unmapped")
        self.assertEqual(grade([SLICE], [CRITERIA[0]]), "unmapped")

    def test_the_fix_prompt_states_the_slice_numbering_the_grader_requires(self):
        text = prompt("outline-fix.md")
        self.assertIn("numbered 1, 2, 3 and so on in build order, each number once, with no gap", text)

    def test_the_fix_prompt_states_the_criterion_id_set_the_grader_requires(self):
        text = prompt("outline-fix.md")
        self.assertIn("each id AC<i> of the issue exactly once", text)
        self.assertIn("no id of the AC<n> shape that the issue does not have", text)
        self.assertIn("no criterion repeated", text)

    def test_the_fix_prompt_keeps_the_criteria_of_the_plans_own_the_grader_allows(self):
        text = prompt("outline-fix.md")
        self.assertIn("Criteria of the plan's own", text)
        self.assertIn("keep each one that is valid", text)
        self.assertNotIn("no criterion at all when the issue has no acceptance criteria", text)

    def test_the_slice_prompt_asks_for_the_plans_own_criteria_beside_the_issue_ones(self):
        text = prompt("outline-slice.md")
        self.assertIn("every criterion of the outline, the issue's and the plan's own", text)

    def test_the_first_prompt_does_not_tell_the_planner_to_drop_a_criterion_the_grader_requires(self):
        text = prompt("outline.md")
        self.assertNotIn("Return no criterion that only restates", text)
        self.assertIn("including one that only restates a declared verification command passing", text)

    def test_the_outline_and_design_review_prompts_name_carries_and_the_rubric_question(self):
        outline = " ".join((PROCEDURES / "outline.md").read_text("utf-8").split())
        review = " ".join((PROCEDURES / "design-review.md").read_text("utf-8").split())

        self.assertIn("carries (what the slice stores or carries between runs, fix rounds or continues", outline)
        self.assertIn("empty string when it carries nothing", outline)
        rereview = " ".join((PROCEDURES / "design-rereview.md").read_text("utf-8").split())
        rule = ("a slice whose change persists state between runs or rounds but whose `carries` is empty, "
                "or whose `carries` names no invalidation")

        self.assertIn("carries (what the slice stores or carries between runs, fix rounds or continues", outline)
        self.assertIn("and how it is invalidated", outline)
        self.assertIn("empty string when it carries nothing", outline)
        self.assertIn(rule, review)
        self.assertIn(rule, rereview)


if __name__ == "__main__":
    unittest.main()
