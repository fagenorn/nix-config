"""The section the engine appends to the prompt of a planner, implementer or reviewer step: the project's standards paths."""

from __future__ import annotations

from collections.abc import Sequence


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
