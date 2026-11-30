"""Every size finding of a change as one list of records, and its GitHub annotations.

`size_findings(findings, breaches)` is the one function that turns the findings of a reporting
never-rise rule (`never_rise.Finding`, a verdict's `findings`) and the size-cap breaches of the
shipped procedures (`size_caps.Breach`) into `SizeFinding` records: the rule, or `engine`, the
path and line (an engine breach has neither), the base measure (a never-rise finding's) and the
branch measure or the cap, and the text a reviewer reads. A never-rise finding's text is
`Finding.text()`, an engine breach's `<thing> <size> of <cap> <unit>`.

`annotation` writes one record as a GitHub workflow command,
`::warning file=<path>,line=<line>,title=<rule> size finding::<text>`, a property escaping `%`,
CR, LF, `:` and `,` and a message escaping `%`, CR and LF, as GitHub's runner reads them; an
engine breach has no `file` or `line`. The count is not bounded here: GitHub shows the first ten
of a step, and the job log holds them all.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import NamedTuple, Protocol

from agent_tools.delivery import never_rise

ENGINE = "engine"


class SizeFinding(NamedTuple):
    rule: str
    path: str | None
    line: int | None
    base: int | None
    value: int
    text: str


class CapBreach(Protocol):
    """A `size_caps.Breach`: a thing over a cap, read by its fields only."""
    thing: str
    size: int
    cap: int
    unit: str


def breach_text(breach: CapBreach) -> str:
    return f"{breach.thing} {breach.size} of {breach.cap} {breach.unit}"


def size_findings(findings: Sequence[never_rise.Finding],
                  breaches: Sequence[CapBreach]) -> tuple[SizeFinding, ...]:
    """The never-rise findings, then the engine breaches, each as one record."""
    found = [SizeFinding(f.rule, f.path, f.line, f.base, f.branch, f.text()) for f in findings]
    found += [SizeFinding(ENGINE, None, None, None, b.cap, breach_text(b)) for b in breaches]
    return tuple(found)


def _escape(text: str, property_value: bool) -> str:
    text = text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return text.replace(":", "%3A").replace(",", "%2C") if property_value else text


def annotation(finding: SizeFinding) -> str:
    """The `::warning` workflow command of one finding."""
    properties = []
    if finding.path is not None:
        properties.append(f"file={_escape(finding.path, True)}")
        properties.append(f"line={finding.line}")
    properties.append(f"title={_escape(f'{finding.rule} size finding', True)}")
    return f"::warning {','.join(properties)}::{_escape(finding.text, False)}"
