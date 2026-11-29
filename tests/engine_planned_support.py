"""The shared base of the planned-route scenario modules (`tests/test_engine_stubbed_planned*.py`): the `Planned` case, which
holds the standard-lane issue body they run."""

from __future__ import annotations

from tests.engine_stubbed_scenario import Scenario


class Planned(Scenario):
    STANDARD = ("Add a greet() function to the fixture module, next to `secrets/x.yaml`.\n\n"
                "## Acceptance criteria\n\n- [ ] [code] greet() returns the greeting\n")

    # no repository rule ignores `.superpowers/` here: the planner's files stay untracked unless the engine's worktree
    # step makes git ignore them, and the close-out removes the worktree without force after the merge
