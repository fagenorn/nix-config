"""An older engine for a stubbed run: a copy of `python/` that has one declared outcome and its mappings removed, and a
host admission that does not know the `verify_memory` member of the host declaration (#2056).

`older_engine(tmp)` copies the package into `tmp` and removes `closed` from `landing pull`'s verdicts in
`command_verdicts.json` and from the `on` of every step that runs it (`land-attempt` and `look`), so a run started on that tree
holds a procedure copy the current commands refuse once the outcome is declared. The tree's path is what
`StubbedRun.deliver(engine=...)` puts on `PYTHONPATH`.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

PYTHON = Path(__file__).resolve().parents[1] / "python"
DELIVERY = Path("agent_tools/delivery")


def older_engine(tmp: Path) -> Path:
    tree = tmp / "older-engine"
    shutil.copytree(PYTHON, tree, ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"))
    admission = tree / DELIVERY / "host_admission.py"
    text = admission.read_text(encoding="utf-8")
    known = '"verify_repository_slots", "verify_short_lane",\n     "verify_memory"})'
    assert known in text
    admission.write_text(text.replace(known, '"verify_repository_slots", "verify_short_lane"})'), encoding="utf-8")
    verdicts = tree / DELIVERY / "command_verdicts.json"
    document = json.loads(verdicts.read_text(encoding="utf-8"))
    document["landing"]["subcommands"]["pull"].remove("closed")
    verdicts.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    for path in sorted((tree / DELIVERY / "procedures").glob("*.json")):  # the check refuses a mapping the step cannot produce
        procedure = json.loads(path.read_text(encoding="utf-8"))
        pulls = [step for step in procedure.get("steps", ())
                 if step.get("command") == "landing" and step.get("subcommand") == "pull"]
        for step in pulls:
            del step["on"]["closed"]
        if pulls:
            path.write_text(json.dumps(procedure, indent=2) + "\n", encoding="utf-8")
    return tree
