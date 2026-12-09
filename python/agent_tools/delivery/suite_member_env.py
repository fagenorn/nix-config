"""A variable for some suite members only, made after the members are selected (issue 2355).

The suite runner reads `SUITE_RUNNER_MEMBER_ENV` (`ENV`), `GLOB=NAME=CMD`. The value splits on its first `=`
into GLOB and the rest, the rest on its first `=` into NAME and CMD; an empty GLOB, an empty CMD, a NAME that
is not an identifier, a CMD that does not split as a shell word list, or a value with no `=` is a usage error.
An unset or empty variable asks for nothing.

`resolve` is called with the final member list, after `--changed-since` added its cases and after sharding. A
member matches when `fnmatch.fnmatchcase` matches its file path (the target before `::`) against GLOB. When no
member matches, or NAME already has a non-empty value in the environment, nothing runs and the members inherit
that value. Otherwise CMD runs once from the working directory with the runner's environment, its stderr passed
through; exit 0 with non-blank stdout gives every matching member NAME set to that output, trimmed, and no other
member. CMD exiting non-zero, printing nothing, or failing to start (a missing or non-executable program) removes
every matching member from the run and says on stderr, the members space-separated in run order:
`suite-runner: skipped <n>: <NAME> is unavailable (<CMD> exited <code>|printed nothing|could not start: <error>): <members>`.
`resolve_with_reason` also gives that reason, `<NAME> is unavailable (<CMD> ...)`, so a run that writes the fail proof's
results can record each removed member as not measured with it (issue 2526).
"""

from __future__ import annotations

import fnmatch
import shlex
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TextIO

ENV = "SUITE_RUNNER_MEMBER_ENV"
PART_SEPARATOR = "::"


def parse(text: str) -> tuple[str, str, str]:
    """The `(glob, name, command)` of `text`; a malformed value raises `ValueError`."""
    glob, _, rest = text.partition("=")
    name, separator, command = rest.partition("=")
    try:
        words = shlex.split(command)
    except ValueError as error:
        raise ValueError(f"{ENV} {text!r}: {error}") from None
    if not glob or not separator or not words or not name.isidentifier():
        raise ValueError(f"{ENV} {text!r}: expected GLOB=NAME=CMD")
    return glob, name, command


def resolve(members: Sequence[str], text: str, environ: Mapping[str, str], cwd: Path,
            err: TextIO) -> tuple[list[str], dict[str, dict[str, str]]]:
    """The members that still run, and each one's own variables (`member -> {NAME: value}`)."""
    kept, own, _reason = resolve_with_reason(members, text, environ, cwd, err)
    return kept, own


def resolve_with_reason(members: Sequence[str], text: str, environ: Mapping[str, str], cwd: Path,
                        err: TextIO) -> tuple[list[str], dict[str, dict[str, str]], str]:
    """`resolve`, and the reason the members it removed are unavailable (empty when it removed none)."""
    if not text:
        return list(members), {}, ""
    glob, name, command = parse(text)
    matching = [m for m in members if fnmatch.fnmatchcase(m.partition(PART_SEPARATOR)[0], glob)]
    if not matching or environ.get(name):
        return list(members), {}, ""
    try:
        done = subprocess.run(shlex.split(command), cwd=cwd, stdout=subprocess.PIPE, text=True, check=False)
        code, output = done.returncode, done.stdout.strip()
        reason = f"exited {code}" if code else "printed nothing"
    except OSError as error:
        code, output, reason = 1, "", f"could not start: {error}"
    if code == 0 and output:
        return list(members), {member: {name: output} for member in matching}, ""
    err.write(f"suite-runner: skipped {len(matching)}: {name} is unavailable ({command} {reason}): "
              f"{' '.join(matching)}\n")
    err.flush()
    return [m for m in members if m not in matching], {}, f"{name} is unavailable ({command} {reason})"
