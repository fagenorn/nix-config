"""The general sentences the engine briefs carry about the evidence a change brings.

This module is the home of `SENTENCES`, the plain sentences a brief states about tests. Each brief under `procedures/`
carries a verbatim copy of the sentences it needs, each on a line of its own, the same way `review_findings.KINDS` is
copied into the reply schemas; the engine reads the briefs alone, and the brief tests read the briefs from disk and
compare each copy with the sentence here. Only `standards_section` is called by the engine, which appends it to the
prompt of a planner, implementer or reviewer step. The sentences name no project, language or test tool: the project's
own testing standard decides what the cheapest level is.

It imports nothing but the standard library.
"""

from __future__ import annotations

from collections.abc import Sequence

# A builder and fix brief asks for evidence that fails without the change.
EVIDENCE = ("Give the change evidence that fails without it, at the cheapest level the project's testing standard "
            "offers: an assertion added to an existing test counts, and a test may be replaced when the "
            "replacement is named with the fault it catches.")

# A fix brief keeps its ban on weakening a test or a check, without forbidding a named replacement of a test.
KEEP = ("Never weaken, skip or delete a test to make a failing test pass; a named replacement is not a deletion. "
        "Never weaken, skip or disable a check to make it pass.")

# A builder and fix brief never changes a check's rule to pass it: it stops and reports the rule instead.
RULE = ("Never change a check's rule to make the check pass, neither its number nor what it measures: no raised or "
        "lowered cap, limit or ceiling, no moved test pin of such a number, no added exception, no widened allowed "
        "list in a lint, layout or size table, no lines joined or rewritten only to pass a line count, and no code "
        "moved or imports changed only so that code still in use drops out of what a check measures; when the only "
        "way to pass is such a change, change nothing for it, return status blocked and name which rule and why in "
        "notes, and the run stops for the owner; a change the issue's acceptance criteria or the owner's answer ask "
        "for is allowed.")

# A review brief asks for a finding on a test that costs more than the fault needs.
COSTLY_TEST = ("Report a test that costs more than the fault needs, of kind costly-test: one at the wrong level, "
               "a duplicate of an existing test, or broader than the decision it proves, judged against the "
               "project's testing standard.")

# A planner brief asks each part of the plan for the three fields a review reads.
PLAN_FIELDS = ("Name for each part where its decision is made (decided_in), the existing test it extends or replaces "
               "or the word none (extends), and a reason when it adds a test at the level the project's testing "
               "standard calls expensive (expensive_reason, else an empty string).")

SENTENCES = (EVIDENCE, KEEP, RULE, COSTLY_TEST, PLAN_FIELDS)


def standards_section(standards: Sequence[str]) -> str:
    """The section a brief gets that hands it the project's standards paths, or an empty string for none.

    The contract carries a list of standards paths and no named testing standard, so the section names the paths and
    leaves the agent to find the testing rules in them.
    """
    if not standards:
        return ""
    paths = "\n".join(f"- {path}" for path in standards)
    return ("The project's testing standard is in these files:\n" + paths + "\n"
            "Read them for the test levels, the expensive level and what makes a test cost more than the fault needs, "
            "and judge each test you write or review by them.")
