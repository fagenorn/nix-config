"""The picture run's `action-question` state: two owner-only action questions, each with a long command.

The state shows `owner/web`'s question as the lead card and `owner/api`'s as an inbox row. Each command is long
and holds a hyphenated word and `--flag`s, so on the base page, where a command may break anywhere, it breaks inside
a word at 480 wide: that is the before picture.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .console_screenshots import _Seed

MINUTE = 60.0  # console_screenshots' own constant: importing it at run time would be a cycle
ACTION_STATE = "action-question"
ACTION_OPTIONS = ["Run it once", "Do not run it"]
ACTION_LEAD_COMMAND = ("sudo systemctl restart upload-worker.service && journalctl --unit upload-worker.service "
                       "--since '2026-11-28 09:00' --no-pager --output short-precise")
ACTION_ROW_COMMAND = ("journalctl --unit importer-reindex-worker.service --since yesterday --until today "
                      "--grep checkpoint-write-failed --no-pager")


def action_question(text: str, command: str) -> dict:
    """An owner-only question that asks leave to run `command` once."""
    return {"question": text, "blocks": "the first slice", "options": ACTION_OPTIONS,
            "recommended": ACTION_OPTIONS[0], "owner_only": True,
            "action": {"command": command, "approve": ACTION_OPTIONS[0]}}


def seed_action_questions(seed: _Seed, web: str, api: str) -> None:
    """One sprint each for `web` and `api`, each having asked its action question four minutes ago."""
    asked = [
        (web, seed.sprint(web, "Add resumable uploads", started=30 * MINUTE, report=6 * MINUTE),
         "May the manager restart the upload worker and read its log once?", ACTION_LEAD_COMMAND),
        (api, seed.sprint(api, "Keep the importer fast", started=60 * MINUTE, report=45 * MINUTE),
         "May the manager search the importer's log once?", ACTION_ROW_COMMAND)]
    for project, (sprint_id, goal), text, command in asked:
        seed.put(4 * MINUTE, "questions.asked", project, {
            "sprint_id": sprint_id, "goal": goal, "blocker": False,
            "questions": [action_question(text, command)]})
