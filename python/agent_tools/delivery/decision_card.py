"""One home for raising a decision card on a marked issue (issues 2280 and 2257).

`raise_decision(repo, ...)` raises one card on the forge with `gh` (which `agent_tools.system.forge_api` runs) and
returns whether it was raised. `marked_issue` finds an open issue by a trusted author (`cleanup_issue.trusted`) with
the card's marker as a whole line, as `suite_upkeep` finds its issue, or files one. `post` then posts a `decision`
owner-action marker on it with one `forge-claim owner-action post --reason decision` child
(`siblings.platform_argv`, the .NET tool for a `dotnet` row): the question is the caller's text and the options are
its own. The child re-adopts a live unanswered prompt of the same question, so a retry of the same card raises no
second one. The reason `decision` is reused, and the console inbox renders the prompt as it renders any decision.
Nothing acts on the answer. The child's one JSON answer is graded here: a failed or unparseable answer is no card.

The open marked issue is the only forge-side state: closing it, or answering the prompt, lets the next card raise a
new one. A forge failure, an untrusted filer, a missing `gh`, a child that fails or answers no JSON, a cancel, a
timeout, or a `dotnet` row without `AGENT_TOOLS_DOTNET` prints one stderr line and returns False, so the caller
keeps the card and tries again.

`prompt_state` is the lookup a caller makes before it posts: the .NET post re-adopts only an unanswered prompt of
the same digest, so a post after the owner answered writes a new round. A caller that must not re-ask posts only
when the card's prompt is `ABSENT` (and `label`s the issue when it is `UNLABELLED`, a child that died between
writing the prompt and labelling the issue). `post` runs its own child so that a `cancel` event ends the child's
whole process group at once and the child is reaped before `post` returns; `land_lock_adapter.land` is not
cancellable.
"""

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Sequence
from pathlib import Path

from agent_tools.claims import forge_markers, forge_owner_action, land_lock_adapter
from agent_tools.delivery import cleanup_issue
from agent_tools.system import forge_api, siblings

# The .NET post retries after 20 s and 40 s; past this a caller must not stay blocked on a hung child.
POST_TIMEOUT_SECONDS = 120
CANCEL_POLL_SECONDS = 0.5

CLOSED, ANSWERED, OPEN, UNLABELLED, ABSENT = "closed", "answered", "open", "unlabelled", "absent"


class _Stopped(Exception):
    """The child was ended before it answered: a cancel or a timeout."""


def is_marked(body: str, marker: str) -> bool:
    return any(line.rstrip(" \r\t") == marker for line in body.splitlines())


def marked_issue(repo: str, *, marker: str, title: str, body: str) -> int:
    """The number of the lowest open issue holding `marker` as a line, filed when there is none."""
    github = cleanup_issue.GitHubTracker(repo)
    numbers = sorted(issue.number for issue in github.open_issues() if is_marked(issue.body, marker))
    if numbers:
        return numbers[0]
    if not github.trusted_writer():
        raise cleanup_issue.Refusal("the filer is not a trusted author: its issue would be invisible to the next card")
    return github.create(title, body)


def prompt_state(repo: str, issue: int, *, question: str, options: Sequence[str]) -> str:
    """Where the card's prompt stands on `issue`: `CLOSED`, `ANSWERED`, `OPEN`, `UNLABELLED` or `ABSENT`.

    The card's prompts are the `decision` markers whose `opts` digest is that of `question` and `options`, live or
    ended. An answered or ended one is `ANSWERED` (the owner's answer is kept, never re-asked). Raises `ForgeError`."""
    found = forge_api.api_get(f"repos/{repo}/issues/{issue}")
    if not isinstance(found, dict):
        raise forge_api.ForgeError("payload_invalid", "the issue is not an object")
    if found.get("state") == "closed":
        return CLOSED
    digest = forge_owner_action.options_digest([{"question": question, "options": list(options)}])
    markers = forge_markers.list_markers(repo, issue, forge_owner_action.TRUSTED)
    prompts = [m for m in markers if m.kind == forge_owner_action.KIND
               and m.fields.get("reason") == "decision" and m.fields.get("opts") == digest]
    if not prompts:
        return ABSENT
    if any(forge_owner_action.answered(m) or not forge_markers.is_live(m, markers) for m in prompts):
        return ANSWERED
    labels = found.get("labels")
    names = {entry.get("name") for entry in labels if isinstance(entry, dict)} if isinstance(labels, list) else set()
    return OPEN if forge_owner_action.LABEL[0] in names else UNLABELLED


def label(repo: str, issue: int) -> None:
    """Put the inbox label on `issue`, as the .NET post does after it writes a prompt. Raises `ForgeError`."""
    forge_api.ensure_label(repo, *forge_owner_action.LABEL)
    forge_api.add_label(repo, issue, forge_owner_action.LABEL[0])


def _not_raised(prog: str, reason: object) -> bool:
    print(f"{prog}: the card was not raised ({' '.join(str(reason).split())})", file=sys.stderr)
    return False


def _kill_group(process: subprocess.Popen) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):  # gone, or only zombies left (macOS)
        pass
    process.wait()


def _run(argv: list[str], cancel: threading.Event | None, timeout: float) -> str:
    """The child's stdout once it exits; `_Stopped` after a cancel or the timeout has killed and reaped its group."""
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, start_new_session=True) as process:
        deadline = time.monotonic() + timeout
        try:
            while True:
                if cancel is not None and cancel.is_set():
                    _kill_group(process)
                    raise _Stopped("cancelled")
                left = deadline - time.monotonic()
                if left <= 0:
                    _kill_group(process)
                    raise _Stopped(f"timed out after {timeout:g} s")
                try:
                    out, _ = process.communicate(timeout=min(left, CANCEL_POLL_SECONDS))
                except subprocess.TimeoutExpired:
                    continue
                return out
        except BaseException:
            # An interrupt never reaches a child in its own session, and `Popen` assumes it did.
            if process.returncode is None:
                _kill_group(process)
            raise


def post(repo: str, issue: int, *, holder: str, question: str, options: Sequence[str], prog: str,
         cancel: threading.Event | None = None, timeout: float = POST_TIMEOUT_SECONDS) -> bool:
    """Post the card's decision prompt on `issue`; False (one stderr line) when it was not posted."""
    try:
        with tempfile.TemporaryDirectory() as directory:
            questions = Path(directory) / "questions.json"
            questions.write_text(json.dumps([{"question": question, "options": list(options)}]), encoding="utf-8")
            out = _run([
                *siblings.platform_argv(land_lock_adapter.NAME, land_lock_adapter.ROW), "owner-action", "post",
                "--repo", repo, "--issue", str(issue), "--reason", "decision", "--holder", holder,
                "--questions-file", str(questions)], cancel, timeout)
        found = json.loads(out)
    except (_Stopped, OSError, ValueError, siblings.DotnetToolUnset) as error:
        return _not_raised(prog, error)
    if not isinstance(found, dict) or found.get("verdict") not in ("posted", "already_posted"):
        detail = found.get("detail") or found.get("error") or found.get("verdict") if isinstance(found, dict) else found
        return _not_raised(prog, detail)
    return True


def raise_decision(repo: str, *, marker: str, title: str, body: str, holder: str, question: str,
                   options: Sequence[str], prog: str, timeout: float = POST_TIMEOUT_SECONDS) -> bool:
    """Raise the card on its marked issue (filed when there is none); False (one stderr line) when it could not be."""
    try:
        number = marked_issue(repo, marker=marker, title=title, body=body)
    except (cleanup_issue.Refusal, forge_api.ForgeError, OSError, ValueError) as error:
        return _not_raised(prog, error)
    return post(repo, number, holder=holder, question=question, options=options, prog=prog, timeout=timeout)
