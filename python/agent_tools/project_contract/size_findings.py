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

`worktree_size_findings(root, contract, timeout)` is the same list read over a worktree for
`landing prepare`: the reporting never-rise enforcers (`never_rise_enforcers` less the gating
ones) judged against the merge base with the contract's integration branch, then the size-cap
breaches of the worktree's own engine (`tree_breaches`) the merge base does not already carry
(`change_breaches`). It raises `Unavailable` with the reason when the history, an enforcer or
the procedure check cannot be read.

`tree_breaches(tree, project_ids, timeout)` is the breach list of the engine check run as the
tree's own process: `python -m agent_tools.delivery.procedure_check` with the tree's `python`
directory first on `PYTHONPATH`, over the tree's procedures, so the package, the graders and the
prompts measured are the tree's and not the running installation's. It is `None` for a tree with
no `python/agent_tools/delivery/procedures`. `change_breaches(root, branch, breaches, project_ids,
timeout)` keeps of `breaches` (the absolute list of the tree) those the change owns: the merge
base with the integration branch is read out with `git archive` and measured the same way, and a
breach the base carries for the same thing at the same size or larger is inherited, so a prompt
already over its cap on the integration branch is no finding of an unrelated change. Without a
readable merge base or engine every breach is the change's.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import NamedTuple, Protocol

from agent_tools.delivery import never_rise

ENGINE = "engine"
CHECK_SECONDS = 120
PACKAGE_ROOT = "python"
PROCEDURES_RELATIVE = "agent_tools/delivery/procedures"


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


class Unavailable(Exception):
    """The findings of a worktree could not be read; the reason is the message."""


def tree_breaches(tree: Path, project_ids: Sequence[str], timeout: float):
    """The size-cap breaches the tree's own engine check lists, or None for a tree with no engine."""
    from agent_tools.delivery import size_caps
    package = tree / PACKAGE_ROOT
    procedures = package / PROCEDURES_RELATIVE
    if not procedures.is_dir():
        return None
    argv = [sys.executable, "-m", "agent_tools.delivery.procedure_check", f"--procedures={procedures}",
            *(f"--project-command={name}" for name in project_ids)]
    env = {**os.environ, "PYTHONPATH": str(package)}
    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
                              cwd=tree, env=env)
    except (OSError, subprocess.SubprocessError) as error:
        raise Unavailable(f"the engine check of the tree did not run: {error}") from None
    try:
        listed = json.loads(done.stdout.decode("utf-8"))["breaches"] if done.returncode in (0, 1) else None
        return tuple(size_caps.Breach(b["thing"], b["size"], b["cap"], b["unit"]) for b in listed)
    except (ValueError, KeyError, TypeError, RecursionError):
        last = done.stderr.decode("utf-8", errors="replace").strip().splitlines()[-1:] or [""]
        raise Unavailable(f"the engine check of the tree exited {done.returncode} without a verdict: {last[0]}") from None


def _base_tree_breaches(root: Path, base: str, project_ids: Sequence[str], timeout: float):
    """The breaches of the engine the commit `base` holds, or None when it holds none."""
    try:
        archived = subprocess.run(["git", "-C", str(root), "archive", "--format=tar", base, "--", PACKAGE_ROOT],
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    if archived.returncode != 0:
        return None
    with tempfile.TemporaryDirectory(prefix="size-findings-") as scratch:
        try:
            with tarfile.open(fileobj=io.BytesIO(archived.stdout)) as archive:
                archive.extractall(scratch, filter="data")
        except (tarfile.TarError, OSError):
            return None
        return tree_breaches(Path(scratch), project_ids, timeout)


def change_breaches(root: Path, branch: str, breaches: Sequence[CapBreach], project_ids: Sequence[str],
                    timeout: float) -> tuple[CapBreach, ...]:
    """The `breaches` the change owns: those the merge base with `branch` does not carry at that size or more."""
    pair = never_rise.revisions(root, branch, timeout)
    if pair is None or not breaches:
        return tuple(breaches)
    try:
        held = _base_tree_breaches(root, pair[0], project_ids, timeout)
    except Unavailable:
        held = None
    if not held:
        return tuple(breaches)
    carried = {(b.thing, b.unit): b.size for b in held}
    return tuple(b for b in breaches if carried.get((b.thing, b.unit), -1) < b.size)


def worktree_size_findings(root: Path, contract: Mapping, timeout: float) -> tuple[SizeFinding, ...]:
    """Every size finding of the worktree at `root` against its merge base; see the module docstring."""
    from agent_tools.delivery import engine_commands, procedure_check
    from agent_tools.project_contract import conformance_checks as checks
    branch = contract["bindings"]["vcs"]["integration_branch"]
    pair = never_rise.revisions(root, branch, timeout)
    if pair is None:
        raise Unavailable(f"no readable merge base with {branch}")
    reporting = tuple(e for e in checks.never_rise_enforcers(contract, pair)
                      if e.reports or e.reports_kinds)
    try:
        verdict = never_rise.judge(root, branch, reporting, timeout)
    except never_rise.EnforcerFailed as error:
        raise Unavailable(f"{error.enforcer} could not judge: {error.reason}") from None
    if verdict is None:
        raise Unavailable(f"the history of {branch} is unavailable")
    try:
        table = engine_commands.CommandTable(
            engine_commands.PLATFORM_MODULES, contract["bindings"]["commands"], str(root))
        project_ids = table.project_ids()
        breaches = tree_breaches(root, project_ids, timeout)
        if breaches is None:
            _, breaches = procedure_check.verdict(checks.SHIPPED_PROCEDURES, project_ids)
        else:
            breaches = change_breaches(root, branch, breaches, project_ids, timeout)
    except (procedure_check.DeclarationError, ValueError, OSError) as error:
        raise Unavailable(f"the procedure check is unusable: {error}") from None
    return size_findings(verdict.findings, breaches)
