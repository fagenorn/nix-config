"""`suite_output`: the failing text of a verification command's output, read from the suite runner's blocks (issue 2832).

A command may launch the suite runner more than once (`test-touched` runs one launch for each environment, then the
.NET tests, and exits with the first non-zero code), so the last lines of its output can be a green launch.

`output_summary(output)` is the last `SUMMARY_LINES` non-blank lines of `output`.

`failure_summary(output)` is, in order: the last `SUMMARY_LINES` non-blank lines of each member whose block, of any
launch, ends `failed` (a member that failed in two launches keeps its last block), then the last `SUMMARY_LINES`
non-blank lines outside every closed block (a failure the suite runner does not frame, such as the .NET tests', and the
runner's own `failed` and `summary` lines). With no failed block it is `output_summary(output)`.

A member's block runs from its `suite-runner: begin <member>` marker to its `suite-runner: end <member> passed|failed `
marker. A marker is found anywhere in a line, because the serial runner forwards a member's output unframed and writes
its markers with no newline before them, so a member's unterminated output shares a line with its `end` marker. The text
before an `end` marker belongs to the block, the text before a `begin` marker to what is outside. A `begin` marker that
arrives while a block is open (the member's `end` never came) closes that block unread: its lines count as outside, and
the new block starts, so one unclosed block hides no later one.
"""

from __future__ import annotations

import re

SUITE_PREFIX = "suite-runner: "
SUMMARY_LINES = 20
_BEGIN = re.compile(re.escape(SUITE_PREFIX) + r"begin (\S+)\s*$")
_END = re.compile(re.escape(SUITE_PREFIX) + r"end (\S+) (passed|failed) ")


def output_summary(output: str) -> str:
    """The last `SUMMARY_LINES` non-blank lines of `output`."""
    lines = [line for line in output.splitlines() if line.strip()]
    return "\n".join(lines[-SUMMARY_LINES:])


def failure_summary(output: str) -> str:
    """The failing output of every launch in `output`; see the module docstring."""
    blocks: dict[str, list[str]] = {}
    outside: list[str] = []
    member: str | None = None
    lines: list[str] = []
    for line in output.splitlines():
        begun = _BEGIN.search(line)
        if begun:
            outside.extend(lines)  # a block still open here never ended
            outside.append(line[:begun.start()])
            member, lines = begun[1], []
            continue
        ended = _END.search(line)
        if member is not None and ended and ended[1] == member:
            lines.append(line[:ended.start()])
            if ended[2] == "failed":
                blocks.pop(member, None)
                blocks[member] = _tail(lines)
            member, lines = None, []
        else:
            (outside if member is None else lines).append(line)
    outside.extend(lines)
    if not blocks:
        return output_summary(output)
    return "\n".join([line for kept in blocks.values() for line in kept] + _tail(outside))


def _tail(lines: list[str]) -> list[str]:
    """The last `SUMMARY_LINES` non-blank lines of `lines`."""
    return [line for line in lines if line.strip()][-SUMMARY_LINES:]
