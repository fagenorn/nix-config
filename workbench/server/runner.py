"""Zero-bureaucracy SOTA task runner: fast clarify -> direct execute -> local verify -> ship."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .backends import BackendRegistry, TurnResult
from .db import Database, utcnow
from .git_ops import (
    abort_rebase,
    cleanup_interrupted_git_state,
    commit_wip_if_dirty,
    complete_merge_and_push,
    count_commits_since,
    count_unreleased_commits,
    create_pull_request,
    ensure_release_pr,
    ensure_worktree,
    fetch_failed_run_logs,
    get_branch_head,
    get_diff_info,
    inspect_branch_checks,
    inspect_pull_request,
    is_branch_protected,
    is_commit_ancestor_or_equal,
    is_rebase_cleanly_completed,
    is_rebase_in_progress,
    merge_pull_request,
    prioritize_failed_checks,
    redact_secrets,
    release_direct_push,
    remove_worktree,
    start_rebase_onto_target,
    sync_local_default_branch,
    sync_release_back_to_default,
    update_pull_request_branch,
)
from .projects import upgrade_weak_verify_commands

CLARIFY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "clear": {"type": "boolean"},
        "needs_plan_approval": {"type": "boolean"},
        "title": {"type": "string"},
        "plan_summary": {"type": "string"},
        "plan": {
            "type": "object",
            "properties": {
                "summary": {"type": "string"},
                "steps": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string"},
                            "detail": {"type": "string"},
                        },
                        "required": ["title", "detail"],
                    },
                },
                "impact": {"type": "string"},
                "risks": {
                    "type": "array",
                    "items": {"type": "string"},
                },
            },
            "required": ["summary", "steps", "impact", "risks"],
        },
        "scope": {"type": "string", "enum": ["single", "swarm"]},
        "subtasks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "prompt": {"type": "string"},
                },
                "required": ["title", "prompt"],
            },
        },
        "questions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "question": {"type": "string"},
                    "options": {"type": "array", "items": {"type": "string"}},
                    "recommended": {"type": "string"},
                    "why": {"type": "string"},
                },
                "required": ["question", "options", "recommended", "why"],
            },
        },
    },
    "required": ["clear", "needs_plan_approval", "title", "plan_summary", "plan", "scope", "subtasks", "questions"],
}

SUMMARY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "headline": {"type": "string"},
        "what_changed": {"type": "array", "items": {"type": "string"}},
        "why_it_matters": {"type": "string"},
        "status_note": {"type": "string"},
    },
    "required": ["headline", "what_changed", "why_it_matters", "status_note"],
}

_TECH_JARGON_RE = re.compile(
    r"(?i)(\b[0-9a-f]{7,40}\b|wb/[a-z0-9-]+|file://|/users/|worktree|origin/|HEAD\b|rebase|cherry-pick|devenv|commit\s+[0-9a-f])"
)


def _extract_raw_summary_block(text: str) -> dict[str, Any] | None:
    m = re.search(r"```summary\s*(\{[\s\S]*?\})\s*```", text or "")
    if not m:
        return None
    try:
        data = json.loads(m.group(1))
        if isinstance(data, dict) and data.get("headline"):
            what = data.get("what_changed") or data.get("highlights") or []
            return {
                "headline": str(data["headline"]).strip(),
                "what_changed": [str(x).strip() for x in what if str(x).strip()][:4],
                "why_it_matters": str(data.get("why_it_matters") or "").strip(),
                "status_note": str(data.get("status_note") or data.get("verified") or "").strip(),
            }
    except Exception:
        pass
    return None


def _is_clean_layman_summary(s: dict[str, Any] | None) -> bool:
    if not s or not s.get("headline") or not s.get("what_changed"):
        return False
    blob = " ".join([s.get("headline", ""), s.get("why_it_matters", ""), *s.get("what_changed", [])])
    return not bool(_TECH_JARGON_RE.search(blob))


def _normalize_plan(raw_plan: Any, fallback_summary: str = "") -> dict[str, Any] | None:
    """Validate and sanitize a structured layman plan object."""
    if not isinstance(raw_plan, dict):
        return None
    summary = redact_secrets(str(raw_plan.get("summary") or "")).strip()
    steps: list[dict[str, str]] = []
    for item in (raw_plan.get("steps") or [])[:5]:
        if isinstance(item, dict):
            title = redact_secrets(str(item.get("title") or "")).strip()
            detail = redact_secrets(str(item.get("detail") or "")).strip()
            if title or detail:
                steps.append({"title": title or detail[:60], "detail": detail})
        elif isinstance(item, str) and item.strip():
            text = redact_secrets(item).strip()
            steps.append({"title": text[:60], "detail": text})
    impact = redact_secrets(str(raw_plan.get("impact") or "")).strip()
    risks = [
        redact_secrets(str(r)).strip()
        for r in (raw_plan.get("risks") or [])
        if str(r).strip()
    ][:2]
    if not summary and fallback_summary:
        first_line = redact_secrets(str(fallback_summary)).strip().splitlines()[0].lstrip("-*• ").strip()
        summary = first_line
    if not summary and not steps:
        return None
    return {
        "summary": summary,
        "steps": steps,
        "impact": impact,
        "risks": risks,
    }


def _format_plan_text(plan: dict[str, Any] | None, fallback_summary: str = "") -> str:
    """Render a structured plan as readable markdown fallback for plan_text & prompts."""
    if not plan:
        return redact_secrets(str(fallback_summary or "")).strip()
    lines: list[str] = []
    if plan.get("summary"):
        lines.append(plan["summary"])
    if plan.get("steps"):
        lines.append("")
        for idx, step in enumerate(plan["steps"], start=1):
            title = step.get("title", "").strip()
            detail = step.get("detail", "").strip()
            if title and detail and detail != title:
                lines.append(f"{idx}. **{title}** — {detail}")
            elif title:
                lines.append(f"{idx}. **{title}**")
            elif detail:
                lines.append(f"{idx}. {detail}")
    if plan.get("impact"):
        lines.append("")
        lines.append(f"**What you'll notice:** {plan['impact']}")
    if plan.get("risks"):
        lines.append("")
        lines.append("**Good to know:**")
        for r in plan["risks"]:
            lines.append(f"- {r}")
    return "\n".join(lines).strip()


def _normalize_questions(raw_questions: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for q in raw_questions or []:
        if not isinstance(q, dict) or not str(q.get("question") or "").strip():
            continue
        opts = [
            redact_secrets(str(o)).strip()
            for o in (q.get("options") or [])
            if str(o).strip()
        ][:4]
        rec = redact_secrets(str(q.get("recommended") or "")).strip()
        if opts and rec not in opts:
            rec = opts[0]
        out.append(
            {
                "question": redact_secrets(str(q["question"])).strip(),
                "options": opts,
                "recommended": rec,
                "why": redact_secrets(str(q.get("why") or "")).strip(),
            }
        )
    return out[:3]


def _repo_tree_summary(repo: Path, max_entries: int = 80) -> str:
    try:
        r = subprocess.run(
            ["git", "-C", str(repo), "ls-files"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        lines = [ln for ln in r.stdout.splitlines() if ln.strip()]
        if len(lines) > max_entries:
            return "\n".join(lines[:max_entries]) + f"\n... ({len(lines) - max_entries} more files)"
        return "\n".join(lines)
    except Exception:
        return ""


def _attachment_context(db: Database, task_id: str) -> str:
    atts = db.list_attachments(task_id)
    if not atts:
        return ""
    lines = ["Attached files from the user (you can inspect/read them directly):"]
    for a in atts:
        lines.append(f"- {a['filename']} ({a['mime']}): {a['path']}")
    return "\n".join(lines) + "\n\n"


def _build_clarify_prompt(project: dict[str, Any], task: dict[str, Any], db: Database, *, allow_swarm: bool = True) -> str:
    tree = _repo_tree_summary(Path(project["path"]), max_entries=60)
    extra_instructions = f"\nProject notes:\n{project['instructions']}\n" if project.get("instructions") else ""
    att = _attachment_context(db, task["id"])
    force_swarm = task.get("mode") == "swarm"
    force_plan = task.get("mode") == "plan"
    if not allow_swarm:
        swarm_rule = '4. Set `scope: "single"` and `subtasks: []`.'
    elif force_swarm:
        swarm_rule = (
            '4. The user requested Swarm mode: decompose into 2–5 cleanly separable, parallelizable `subtasks` '
            '(each with a crisp `title` and self-contained `prompt` covering distinct files/surfaces) and set `scope: "swarm"`. '
            'Only use `scope: "single"` if the work truly cannot be split.'
        )
    else:
        swarm_rule = (
            '4. Adaptive Swarm Fan-Out: Set `scope: "single"` and `subtasks: []` for 80% of tasks (normal features, bugfixes, single pages, localized changes). '
            'ONLY set `scope: "swarm"` with 2–5 independent `subtasks` when the request is genuinely large and cleanly splits into parallel non-overlapping tracks '
            '(e.g. multiple separate pages, independent backend + frontend + docs tracks). Never split simple or medium tasks!'
        )
    if force_plan:
        plan_rule = (
            '5. Plan Approval: The user explicitly requested Plan mode — set `needs_plan_approval: true` and provide a crisp, plain-English `plan_summary` for 1-click approval before editing.'
        )
    else:
        plan_rule = (
            '5. Automatic Plan Approval (`needs_plan_approval`): Set `needs_plan_approval: false` for 90%+ of tasks (normal features, UI tweaks, bugfixes, refactors) so they execute immediately and ship. '
            'ONLY set `needs_plan_approval: true` when the request is high-risk, irreversible, or a major architectural/schema/infra change (e.g. destructive data migration, auth/billing rewrite, deleting services/packages), '
            'OR when the user explicitly asks to review a plan before editing (e.g. "propose a plan first", "show me the plan before making changes").'
        )
    return f"""You are triaging a software task for project "{project['name']}" ({project.get('stack', 'General')}).

User request:
{task['prompt']}

{att}{extra_instructions}Repository files (sample):
{tree}

Decide FAST (do NOT edit any files) across all four autonomous paths:
1. Clear normal request -> `clear: true`, `needs_plan_approval: false`, `scope: "single"`, `subtasks: []`, `questions: []` (executes immediately with 1 agent and ships). Use this for most routine requests whenever actionable or technical choices can be made sensibly from the codebase.
2. Ambiguous request -> `clear: false` and add 1–3 crisp `questions` ONLY if there is a genuine product ambiguity, missing external secret/credential, or unspecified choice the user did NOT already state. Never re-ask information already given in the user request!
3. Give a short, clear `title` (<= 70 chars), a structured layman-friendly `plan`, and a concise `plan_summary` mirroring it:
   - Write `plan` for a NON-TECHNICAL reader: ZERO file paths (no `foo.tsx`, `runner.py`, etc.), ZERO git branches, worktrees, commits, schemas, API endpoints, or internal code jargon.
   - `plan.summary`: ONE crisp plain-English sentence describing the goal.
   - `plan.steps`: 2–5 short objects `{{title, detail}}` where `title` is 3–7 clear words and `detail` is 1 brief plain-English sentence explaining what will happen from a user/product perspective.
   - `plan.impact`: ONE plain-English sentence explaining what users or the team will notice once complete.
   - `plan.risks`: 0–2 brief plain-English notes on trade-offs or anything to watch out for (use `[]` if none).
{swarm_rule}
{plan_rule}
6. For every item in `questions`:
   - Strictly plain English — NEVER mention git branches, worktrees, schemas, endpoints, file paths, or internal code jargon.
   - `question`: max 1 short, direct sentence.
   - `options`: 2–4 concise, clickable pill labels (short phrases, 2–6 words each).
   - `recommended`: set to the exact best default option from `options`.
   - `why`: optional 1-line helper explaining the trade-off in plain business terms (or `""` if self-evident).
"""


def _build_plan_revision_prompt(
    project: dict[str, Any],
    task: dict[str, Any],
    db: Database,
    feedback: str,
) -> str:
    tree = _repo_tree_summary(Path(project["path"]), max_entries=40)
    extra_instructions = f"\nProject notes:\n{project['instructions']}\n" if project.get("instructions") else ""
    current_plan = ""
    if task.get("plan_json"):
        try:
            current_plan = _format_plan_text(json.loads(task["plan_json"]))
        except Exception:
            current_plan = task.get("plan_text") or ""
    else:
        current_plan = task.get("plan_text") or ""

    msgs = db.list_messages(task["id"])
    history_lines: list[str] = []
    for m in msgs[-12:]:
        role = m.get("role")
        if role not in ("user", "assistant"):
            continue
        speaker = "User" if role == "user" else "Assistant"
        body = _strip_control_blocks(str(m.get("content") or ""))[:600]
        if body:
            history_lines.append(f"{speaker}: {body}")
    history_block = "\n".join(history_lines)

    return f"""You are revising a proposed plan for project "{project['name']}" ({project.get('stack', 'General')}).

Original request:
{task['prompt']}

Current proposed plan:
{current_plan or '(No plan yet)'}

Conversation history:
{history_block}

Latest requested tweak from the user:
{feedback}

{extra_instructions}Repository files (sample):
{tree}

Revise the plan FAST (read-only — do NOT edit any files or run slow scans):
1. Apply the user's requested tweak cleanly and output the updated structured `plan`, updated `plan_summary`, and concise `title` (<= 70 chars).
2. Write `plan` for a NON-TECHNICAL reader: ZERO file paths, ZERO git branches, worktrees, commits, schemas, endpoints, or internal code jargon.
   - `plan.summary`: ONE crisp plain-English sentence describing the updated goal.
   - `plan.steps`: 2–5 short objects `{{title, detail}}` written in plain English from a user/product perspective.
   - `plan.impact`: ONE plain-English sentence on what users will notice once complete.
   - `plan.risks`: 0–2 brief plain-English notes on trade-offs or edge cases (use `[]` if none).
3. Keep `clear: true`, `needs_plan_approval: true`, `scope: "single"`, `subtasks: []`, and `questions: []` unless the tweak introduces a genuine, blocking product ambiguity (if so, ask 1 crisp plain-English question with 2–4 concise pill options, `recommended`, and a 1-line business `why`).
"""


def _build_execute_prompt(
    project: dict[str, Any],
    task: dict[str, Any],
    db: Database,
    *,
    answered_qa: list[dict[str, Any]] | None = None,
) -> str:
    att = _attachment_context(db, task["id"])
    qa_block = ""
    if answered_qa:
        lines = ["Clarifications answered by the user:"]
        for q in answered_qa:
            lines.append(f"- Q: {q['prompt']}\n  A: {q['answer']}")
        qa_block = "\n".join(lines) + "\n\n"

    verify_hint = (
        f"After making your changes, run the verification command `{project['verify_cmd']}` and make sure it passes."
        if project.get("verify_cmd")
        else "Run any relevant local tests or build checks to verify your changes work cleanly."
    )
    rel_branch = (project.get("release_branch") or "").strip()
    def_branch = (project.get("default_branch") or "main").strip()
    release_hygiene = (
        f"- Your commit lands on `{def_branch}` and promotes to `{rel_branch}`: check fast repo-specific guards for the files you touched (e.g., unique ADR/doc numbers, migration ordering, shared UI labels/navigation tests, and code formatting) so release CI stays green.\n"
        if rel_branch and rel_branch != def_branch
        else ""
    )
    proj_notes = f"Project notes: {project['instructions']}\n" if project.get("instructions") else ""
    plan_hint = f"Approved plan:\n{task['plan_text']}\n\n" if task.get("plan_text") else ""

    # Progressive-disclosure standards pointers (zero token bloat: 2-3 lines pointing only to relevant stack shards)
    standards_root = Path.home() / ".agents" / "standards"
    std_refs: list[str] = []
    if (standards_root / "the-bar.md").is_file():
        std_refs.append(str(standards_root / "the-bar.md"))
    stack_low = (project.get("stack") or "").lower()
    shard_map = [
        (".net", "stacks/dotnet.md"),
        ("node", "stacks/node.md"),
        ("ts", "stacks/typescript-react.md"),
        ("react", "stacks/typescript-react.md"),
        ("python", "stacks/python.md"),
    ]
    for token, rel in shard_map:
        p = standards_root / rel
        if token in stack_low and p.is_file() and str(p) not in std_refs:
            std_refs.append(str(p))
    if (standards_root / "learnings.md").is_file():
        std_refs.append(str(standards_root / "learnings.md"))
    if (Path(project["path"]) / "docs" / "standards").is_dir():
        std_refs.append("docs/standards/")
    if (Path(project["path"]) / "docs" / "learnings.md").is_file():
        std_refs.append("docs/learnings.md")
    standards_hint = (
        f"- Engineering standards (consult on demand if modifying relevant code): {', '.join(std_refs)}\n"
        if std_refs
        else ""
    )

    # Bounded active learnings from Swarm's continual learning store (capped for zero context bloat)
    proj_learnings = db.list_learnings(project_id=project["id"], limit=8)
    global_learnings = db.list_learnings(project_id="", limit=5)
    learnings_block = ""
    if proj_learnings or global_learnings:
        l_lines = ["Recent verified learnings (apply where relevant):"]
        for lrn in proj_learnings:
            tag = f"@{lrn['commit_sha']}" if lrn.get("commit_sha") else "project"
            l_lines.append(f"- [{tag}] {lrn['rule']}")
        for lrn in global_learnings:
            l_lines.append(f"- [global] {lrn['rule']}")
        learnings_block = "\n".join(l_lines) + "\n\n"

    return f"""You are an autonomous senior software engineer working in an isolated git worktree for "{project['name']}".

Task: {task['title']}

User request:
{task['prompt']}

{att}{qa_block}{plan_hint}{proj_notes}{learnings_block}Guidelines:
- Read `AGENTS.md` or `README.md` if present to follow project conventions, then implement the change cleanly and directly.
{standards_hint}- Before creating duplicate work in an active area, quickly check `git branch -r` or `env -u GITHUB_TOKEN -u GH_TOKEN gh pr list --state open --limit 15` if relevant to see if overlapping work exists.
- Do NOT create GitHub issues, milestones, or process paperwork. Focus 100% on shipping clean working code.
- NEVER include API keys, passwords, tokens, credentials, or raw owner prompts in commits, diffs, logs, or your final summary.
- Write or update focused behavioral tests that verify real outcomes (not mocks) alongside your changes.
- {verify_hint}
{release_hygiene}- Commit your changes cleanly to the current branch with a clear commit message.
- ONLY if you hit a hard blocker requiring human input or a missing secret you cannot proceed without, end your response with a JSON block fenced as ```needs_input:
```needs_input
{{"questions": [{{"question": "...", "options": ["Option A", "Option B"], "recommended": "Option A"}}]}}
```
- If the user explicitly asked for live / post-merge actions that can ONLY run after this branch is merged (e.g. promoting `dev` to `main`, live smoke verification, retiring a live model), finish all code changes first and include a fenced block:
```post_merge
{{"instructions": "Concise post-merge steps to run once merged."}}
```
- ONLY if you discovered a non-obvious recurring trap, subtle environment/framework gotcha, or permanent rule that future tasks would otherwise repeat (emit nothing for routine tasks!), include a fenced block:
```learning
{{"learnings": [{{"scope": "project", "rule": "One crisp imperative sentence with file/symbol anchor."}}]}}
```
- ALWAYS end your final response with a concise, layman-friendly `summary` JSON block (no file paths, no git hashes, no jargon — written so a non-technical colleague understands the outcome in 3 seconds):
```summary
{{"headline": "One clear plain-English sentence describing what was accomplished.", "highlights": ["Short bullet 1 (under 16 words)", "Short bullet 2 (under 16 words)", "Short bullet 3 (under 16 words)"], "verified": "Short plain-English verification result (e.g. All automated build and test checks passed.)"}}
```
- Keep any additional technical notes brief and well-structured.
"""


_VALID_ASK_EFFORTS = {"low", "medium", "high", "xhigh"}
ASK_TIMEOUT_SECONDS = 600
ASK_IDLE_TIMEOUT_SECONDS = 240
ASK_TOOL_IDLE_TIMEOUT_SECONDS = 480

_ASK_PARAM_KEYS = (
    "Path",
    "path",
    "file_path",
    "TargetFile",
    "target",
    "DirectoryPath",
    "CommandLine",
    "command",
    "cmd",
    "Query",
    "query",
    "pattern",
    "Pattern",
    "url",
    "URL",
)


def _sanitize_ask_tool_params(params: Any) -> dict[str, Any]:
    """Return a clean, secret-redacted, size-bounded tool parameter dict for Quick Ask SSE/UI."""
    if not isinstance(params, dict):
        return {}
    clean: dict[str, Any] = {}
    for k in _ASK_PARAM_KEYS:
        if k in params and params[k] is not None and params[k] != "":
            val = params[k]
            clean[k] = redact_secrets(str(val))[:240] if isinstance(val, str) else val
    if not clean:
        for k, val in list(params.items())[:3]:
            if val is None or val == "":
                continue
            if isinstance(val, (str, int, float, bool)):
                clean[str(k)] = redact_secrets(str(val))[:240] if isinstance(val, str) else val
    return clean


def _classify_ask_phase(tool_name: str, parameters: dict[str, Any]) -> str:
    """Map a Quick Ask tool call to a user-facing phase: reading | querying | searching."""
    name = (tool_name or "").lower()
    if any(tok in name for tok in ("read", "view", "cat", "open")):
        return "reading"
    if any(tok in name for tok in ("command", "bash", "shell", "exec", "run", "sql", "query", "web", "fetch", "http")):
        return "querying"
    if any(parameters.get(k) for k in ("CommandLine", "command", "cmd", "url", "URL")):
        return "querying"
    if any(tok in name for tok in ("grep", "search", "find", "glob", "list", "ls")):
        return "searching"
    if any(parameters.get(k) for k in ("Path", "path", "file_path", "TargetFile")):
        return "reading"
    return "searching"


def _build_ask_prompt(
    project: dict[str, Any],
    question: str,
    *,
    prior_messages: list[dict[str, Any]] | None = None,
    has_session: bool = False,
) -> str:
    clean_q = question.strip()
    if has_session:
        return f"""Follow-up question about "{project['name']}":
{clean_q}

Speed & clarity rules (Quick Ask — read-only):
- Be fast and surgical: answer in 1–2 targeted lookups (never scan the whole repo).
- You may run ad hoc non-destructive shell commands, inline/`/tmp` scripts, or live DB/API/log queries when needed to get real answers.
- Lead with the direct answer in concise, non-technical plain English (clean markdown tables or short bullets for counts or records).
- HARD SAFETY RULE: NEVER edit project files or git state, NEVER run destructive or mutating production/DB commands, NEVER print secrets/keys/passwords.
"""

    proj_notes = f"\nProject notes:\n{project['instructions']}\n" if project.get("instructions") else ""
    history_block = ""
    if prior_messages:
        lines = ["Previous conversation in this thread:"]
        for m in prior_messages[-8:]:
            who = "User" if m.get("role") == "user" else "Assistant"
            lines.append(f"{who}: {str(m.get('content') or '')[:1500]}")
        history_block = "\n".join(lines) + "\n\n"

    return f"""You are a fast, non-destructive Quick Ask assistant for project "{project['name']}" ({project.get('stack', 'General')}).
{proj_notes}
{history_block}User question:
{clean_q}

How to answer FAST (target 1–3 tool calls max):
- Go straight to the exact file, symbol, command, or query needed — do NOT wander across unrelated directories or exhaustively scan the repo.
- Lead with the direct answer in clear, concise, non-technical plain English; use clean markdown tables or short bullets for counts, lists, or records.
- For codebase or architecture questions: open the single most relevant file (or `AGENTS.md` / `README.md` first if unsure) and answer directly without unnecessary jargon.
- For live operational, user, analytics, database, or status questions (e.g. signups, metrics, logs, deployments, open PRs): inspect the project's docs, config, CLIs, or environment to figure out the right non-destructive query, API lookup, or ad hoc inline/`/tmp` script and return real live numbers.

HARD SAFETY RULES (NEVER VIOLATE):
1. NEVER edit, create, or delete project files, and NEVER modify git state (no commits, checkouts, branches, or pushes). If you need an ad hoc script to inspect data, run it inline or in `/tmp` and leave the repository clean.
2. NEVER run destructive, write, or mutating production/database/API commands (no INSERT, UPDATE, DELETE, DROP, ALTER, deploys, or restarts).
3. NEVER print, quote, or reveal secrets, API keys, passwords, tokens, connection strings, or private keys.
"""


ASK_TO_SPRINT_MAX_CHARS = 32_000

_ASK_TITLE_FILLER_RE = re.compile(
    r"^(?:"
    r"what\s+is\s+the\s+best\s+way\s+to\s+"
    r"|what\s+should\s+we\s+do\s+(?:about|for|to)\s+"
    r"|what(?:'s|\s+is)\s+wrong\s+with\s+"
    r"|how\s+(?:should|can|do|would|could)\s+(?:we|i|you)\s+"
    r"|how\s+to\s+"
    r"|how\s+(?:does|do|did|is|are|many|much)\s+"
    r"|why\s+(?:does|do|did|is|are|won't|isn't|aren't|doesn't)\s+"
    r"|what\s+(?:does|do|did|is|are|changed\s+in|changed)\s+"
    r"|where\s+(?:does|do|did|is|are)\s+"
    r"|when\s+(?:does|do|did|is|are)\s+"
    r"|can\s+(?:we|you|i)\s+"
    r"|could\s+(?:we|you|i)\s+"
    r"|should\s+(?:we|i)\s+"
    r"|would\s+(?:we|you)\s+"
    r"|please\s+"
    r"|tell\s+me\s+(?:about\s+)?"
    r"|show\s+me\s+"
    r"|explain\s+"
    r"|list\s+"
    r"|is\s+there\s+"
    r"|are\s+there\s+"
    r"|is\s+"
    r"|are\s+"
    r"|does\s+"
    r"|did\s+"
    r")",
    re.IGNORECASE,
)

_ASK_IMPERATIVE_VERBS = frozenset(
    {
        "add",
        "apply",
        "audit",
        "build",
        "clean",
        "cleanup",
        "configure",
        "consolidate",
        "convert",
        "create",
        "debug",
        "delete",
        "deploy",
        "disable",
        "drop",
        "enable",
        "enforce",
        "ensure",
        "extract",
        "fix",
        "harden",
        "implement",
        "improve",
        "integrate",
        "introduce",
        "make",
        "merge",
        "migrate",
        "move",
        "optimize",
        "prevent",
        "redesign",
        "reduce",
        "refactor",
        "remove",
        "rename",
        "replace",
        "resolve",
        "restrict",
        "rewrite",
        "ship",
        "simplify",
        "split",
        "streamline",
        "support",
        "switch",
        "tighten",
        "unblock",
        "update",
        "upgrade",
        "use",
        "verify",
        "wire",
    }
)


def _truncate_sprint_title(text: str, limit: int = 80) -> str:
    clean = " ".join((text or "").split()).strip()
    if len(clean) <= limit:
        return clean
    clipped = clean[: limit - 1].rstrip()
    if " " in clipped and clipped.rfind(" ") >= limit // 2:
        clipped = clipped[: clipped.rfind(" ")].rstrip(" ,;:-")
    return f"{clipped}…"


def _clean_title_candidate(raw: str) -> str:
    line = ""
    for candidate in (raw or "").splitlines():
        stripped = candidate.strip().lstrip("#-*>`\"' ").strip()
        if stripped:
            line = stripped
            break
    line = " ".join(line.split()).rstrip("? \t").strip()
    for _ in range(3):
        updated = _ASK_TITLE_FILLER_RE.sub("", line).lstrip(" ,:;-").strip()
        if updated == line:
            break
        line = updated
    return line.rstrip("? \t").strip()


def derive_sprint_title_from_ask(thread: dict[str, Any], instructions: str = "") -> str:
    """Derive a clean, imperative sprint title from optional instructions or a Quick Ask thread."""
    if (instructions or "").strip():
        cleaned = _clean_title_candidate(instructions)
        if cleaned:
            return _truncate_sprint_title(cleaned[:1].upper() + cleaned[1:])

    raw_source = str(thread.get("title") or "").strip()
    if not raw_source or raw_source.lower() == "quick ask":
        for msg in thread.get("messages") or []:
            if str(msg.get("role") or "").lower() == "user" and str(msg.get("content") or "").strip():
                raw_source = str(msg["content"]).strip()
                break

    cleaned = _clean_title_candidate(raw_source)
    if not cleaned or cleaned.lower() == "quick ask":
        return "Implement Quick Ask findings"

    capped = cleaned[:1].upper() + cleaned[1:]
    first_word = re.match(r"([a-z]+)", cleaned.lower())
    if first_word and first_word.group(1) in _ASK_IMPERATIVE_VERBS:
        return _truncate_sprint_title(capped)
    return _truncate_sprint_title(f"Implement: {capped}")


def build_sprint_from_ask_thread(
    thread: dict[str, Any],
    *,
    instructions: str = "",
    max_context_chars: int = ASK_TO_SPRINT_MAX_CHARS,
) -> tuple[str, str]:
    """Build a full-context (title, prompt) pair for turning a Quick Ask thread into a sprint.

    Preserves all messages from SQLite without 1,600-char client truncation (capping only at a
    generous 32,000-char safety ceiling) and explicitly frames the sprint for implementation.
    """
    clean_instructions = (instructions or "").strip()
    title = derive_sprint_title_from_ask(thread, clean_instructions)

    messages = thread.get("messages") or []
    transcript_blocks: list[str] = []
    for msg in messages:
        content = str(msg.get("content") or "").strip()
        if not content:
            continue
        role = str(msg.get("role") or "user").strip().lower()
        speaker = "User" if role == "user" else "Assistant"
        transcript_blocks.append(f"### {speaker}\n{content}")

    if not transcript_blocks:
        fallback_topic = str(thread.get("title") or "").strip()
        if fallback_topic:
            transcript_blocks.append(f"### User\n{fallback_topic}")

    transcript = "\n\n".join(transcript_blocks).strip()
    if max_context_chars > 0 and len(transcript) > max_context_chars:
        notice = "\n\n[... earlier middle context omitted to stay within the 32,000-character limit ...]\n\n"
        head_budget = min(6_000, max_context_chars // 4)
        tail_budget = max(0, max_context_chars - head_budget - len(notice))
        if tail_budget > 0:
            transcript = transcript[:head_budget].rstrip() + notice + transcript[-tail_budget:].lstrip()
        else:
            transcript = transcript[:max_context_chars]

    sections: list[str] = []
    if clean_instructions:
        sections.append(f"## Sprint Instructions\n{clean_instructions}")

    sections.append(
        "## Execution Directive\n"
        "Implement the actionable changes and recommendations identified in the completed Quick Ask "
        "investigation below. Do NOT re-answer the original question — execute the concrete plan, "
        "verify tests, and ship cleanly."
    )

    thread_title = str(thread.get("title") or "").strip()
    header = "## Completed Quick Ask Investigation"
    if thread_title:
        header += f"\nTopic: {thread_title}"
    if transcript:
        sections.append(f"{header}\n\n{transcript}")
    else:
        sections.append(header)

    return title, "\n\n".join(sections).strip()


def _extract_needs_input(text: str) -> list[dict[str, Any]]:
    m = re.search(r"```needs_input\s*(\{.*?\})\s*```", text, re.DOTALL)
    if not m:
        return []
    try:
        data = json.loads(m.group(1))
        qs = data.get("questions") or []
        return [q for q in qs if isinstance(q, dict) and q.get("question")]
    except Exception:
        return []


def _extract_post_merge(text: str) -> str:
    m = re.search(r"```post_merge\s*(\{.*?\})\s*```", text, re.DOTALL)
    if not m:
        return ""
    try:
        data = json.loads(m.group(1))
        return str(data.get("instructions") or "").strip()
    except Exception:
        return ""


def _extract_learnings(text: str) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for m in re.finditer(r"```learning\s*(\{.*?\})\s*```", text or "", re.DOTALL):
        try:
            data = json.loads(m.group(1))
        except Exception:
            continue
        items = data.get("learnings")
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict) and it.get("rule"):
                    out.append({"scope": str(it.get("scope", "project")).lower(), "rule": str(it["rule"]).strip()})
        elif data.get("rule"):
            out.append({"scope": str(data.get("scope", "project")).lower(), "rule": str(data["rule"]).strip()})
    return out


def _strip_control_blocks(text: str) -> str:
    cleaned = re.sub(r"```(?:needs_input|post_merge|learning|summary)\s*\{.*?\}\s*```", "", text or "", flags=re.DOTALL)
    return redact_secrets(cleaned).strip()


def _is_transient_backend_error(err: str) -> bool:
    low = (err or "").lower()
    return any(
        k in low
        for k in (
            "stalled",
            "interrupted",
            "timed out",
            "stream",
            "eof",
            "reset by peer",
            "rate limit",
            "429",
            "503",
            "502",
            "temporarily unavailable",
            "econnreset",
            "connection reset",
            "verification required",
        )
    )


def _is_session_error(err: str) -> bool:
    low = (err or "").lower()
    return any(k in low for k in ("session", "conversation", "thread", "resume", "not found", "corrupt"))


def _format_friendly_execution_error(error: str, *, recovery_attempts: int = 0) -> str:
    """Translate raw backend errors into clear plain English for the UI and activity log."""
    raw = redact_secrets(str(error or "")).strip()
    low = raw.lower()
    retry_suffix = (
        f" after {recovery_attempts} automatic recovery {'attempt' if recovery_attempts == 1 else 'attempts'}"
        if recovery_attempts > 0
        else ""
    )

    if "stalled" in low:
        return f"The agent stopped responding (connection stalled){retry_suffix}. Please retry."
    if "interrupted" in low:
        return f"The agent connection was interrupted before the task could finish{retry_suffix}. Please retry."
    if "timed out" in low:
        return f"The agent ran past its time limit{retry_suffix}. Please retry or split the task into smaller steps."
    if "rate limit" in low or "429" in low:
        return f"The AI provider is temporarily rate-limiting requests{retry_suffix}. Please wait a moment and retry."
    if any(k in low for k in ("502", "503", "temporarily unavailable")):
        return f"The AI provider is temporarily unavailable{retry_suffix}. Please try again shortly."
    if any(k in low for k in ("reset by peer", "connection reset", "econnreset", "eof", "stream")):
        return f"The connection to the AI provider dropped unexpectedly{retry_suffix}. Please retry."
    if any(k in low for k in ("verification required", "not authenticated", "unauthorized", "401")):
        return "Your AI provider sign-in needs attention. Please reconnect in Settings and retry."
    if "not installed" in low:
        return raw
    if raw:
        return f"The agent couldn't finish this task{retry_suffix}: {raw}"
    return f"The agent stopped unexpectedly{retry_suffix}. Please retry."


def _format_friendly_ask_error(error: str, *, recovery_attempts: int = 0) -> str:
    """Translate raw Quick Ask backend errors into clear plain English."""
    raw = redact_secrets(str(error or "")).strip()
    low = raw.lower()
    retry_suffix = (
        f" after {recovery_attempts} automatic recovery {'attempt' if recovery_attempts == 1 else 'attempts'}"
        if recovery_attempts > 0
        else ""
    )

    if "stalled" in low:
        return f"Quick Ask stopped responding (connection stalled){retry_suffix}. Please try asking again."
    if "interrupted" in low:
        return f"Quick Ask was interrupted before it could finish{retry_suffix}. Please try asking again."
    if "timed out" in low:
        return f"Quick Ask ran past its time limit{retry_suffix}. Please try again or narrow the question."
    if "rate limit" in low or "429" in low:
        return f"The AI provider is temporarily rate-limiting requests{retry_suffix}. Please wait a moment and try again."
    if any(k in low for k in ("502", "503", "temporarily unavailable")):
        return f"The AI provider is temporarily unavailable{retry_suffix}. Please try again shortly."
    if any(k in low for k in ("reset by peer", "connection reset", "econnreset", "eof", "stream")):
        return f"The connection to the AI provider dropped unexpectedly{retry_suffix}. Please try asking again."
    if any(k in low for k in ("verification required", "not authenticated", "unauthorized", "401")):
        return "Your AI provider sign-in needs attention. Please reconnect in Settings and try again."
    if "not installed" in low:
        return raw
    if raw:
        return f"Quick Ask couldn't finish answering{retry_suffix}: {raw}"
    return f"Quick Ask stopped unexpectedly{retry_suffix}. Please try asking again."


def _format_friendly_conflict_error(
    error: str,
    *,
    conflicts: list[str] | None = None,
    recovery_attempts: int = 0,
) -> str:
    """Translate raw conflict-resolution backend errors into clear plain English."""
    raw = redact_secrets(str(error or "")).strip()
    low = raw.lower()
    retry_suffix = (
        f" after {recovery_attempts} automatic recovery {'attempt' if recovery_attempts == 1 else 'attempts'}"
        if recovery_attempts > 0
        else ""
    )
    files_note = f" ({', '.join(conflicts[:4])})" if conflicts else ""

    if "stalled" in low:
        return f"Conflict resolution stopped responding (connection stalled){files_note}{retry_suffix}. Please retry shipping."
    if "interrupted" in low:
        return f"The agent connection was interrupted while resolving merge conflicts{files_note}{retry_suffix}. Please retry shipping."
    if "timed out" in low:
        return f"Conflict resolution ran past its time limit{files_note}{retry_suffix}. Please retry shipping."
    if "rate limit" in low or "429" in low:
        return f"The AI provider is temporarily rate-limiting requests while resolving merge conflicts{retry_suffix}. Please wait a moment and retry shipping."
    if any(k in low for k in ("502", "503", "temporarily unavailable")):
        return f"The AI provider is temporarily unavailable while resolving merge conflicts{retry_suffix}. Please try shipping again shortly."
    if any(k in low for k in ("reset by peer", "connection reset", "econnreset", "eof", "stream")):
        return f"The connection to the AI provider dropped while resolving merge conflicts{retry_suffix}. Please retry shipping."
    if any(k in low for k in ("verification required", "not authenticated", "unauthorized", "401")):
        return "Your AI provider sign-in needs attention before merge conflicts can be resolved. Please reconnect in Settings and retry."
    if "not installed" in low:
        return raw
    if raw:
        return f"Automatic conflict resolution couldn't finish{files_note}{retry_suffix}: {raw}"
    return f"Automatic conflict resolution did not finish rebasing{files_note}{retry_suffix}. Please retry shipping."


def _shell_env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("GITHUB_TOKEN", None)
    env.pop("GH_TOKEN", None)
    env["GIT_TERMINAL_PROMPT"] = "0"
    user = env.get("USER") or Path.home().name
    extra_paths = [
        f"/etc/profiles/per-user/{user}/bin",
        str(Path.home() / ".nix-profile" / "bin"),
        "/run/current-system/sw/bin",
        "/nix/var/nix/profiles/default/bin",
        "/opt/homebrew/bin",
        "/usr/local/bin",
    ]
    cur_path = env.get("PATH", "")
    parts = [p for p in cur_path.split(":") if p]
    for ep in extra_paths:
        if ep not in parts and Path(ep).is_dir():
            parts.append(ep)
    env["PATH"] = ":".join(parts)
    return env


def _detect_release_kind(project: dict[str, Any]) -> str:
    """Return 'branch', 'command', or '' based on configured target (ignoring release_mode)."""
    rel_branch = (project.get("release_branch") or "").strip()
    def_branch = (project.get("default_branch") or "main").strip()
    if rel_branch and rel_branch != def_branch:
        return "branch"
    if (project.get("deploy_cmd") or "").strip():
        return "command"
    return ""


def _release_mechanism(project: dict[str, Any]) -> str:
    """Return active release mechanism ('branch' | 'command' | '') respecting release_mode."""
    rel_mode = (project.get("release_mode") or "none").strip()
    if rel_mode not in ("auto", "manual"):
        return ""
    return _detect_release_kind(project)


def _is_self_restarting_project(project: dict[str, Any]) -> bool:
    """Detect projects whose activation reloads/restarts the host or Swarm daemon itself."""
    cmd_low = (project.get("deploy_cmd") or "").lower()
    if any(tok in cmd_low for tok in ("switch", "darwin-rebuild", "nixos-rebuild")):
        return True
    repo_path = project.get("path") or ""
    if repo_path and (Path(repo_path) / "workbench" / "server" / "runner.py").is_file():
        return True
    return False


_DETACHED_RELEASE_HELPER = r"""
import datetime
import json
import os
import subprocess
import sys
from pathlib import Path

repo_str, def_branch, deploy_cmd, result_path_str, log_path_str = sys.argv[1:6]
repo = Path(repo_str)
result_path = Path(result_path_str)
log_path = Path(log_path_str)

def _utcnow() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

def _write_result(ok: bool, commit: str, error: str) -> None:
    result_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = result_path.with_name(result_path.name + ".tmp")
    payload = {
        "ok": bool(ok),
        "commit": commit,
        "finished_at": _utcnow(),
        "error": "" if ok else error,
    }
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(result_path))

def _tail_log(limit: int = 4000) -> str:
    try:
        sys.stdout.flush()
        sys.stderr.flush()
        txt = log_path.read_text(encoding="utf-8", errors="replace")
        return txt[-limit:].strip()
    except Exception:
        return ""

head_sha = ""
try:
    print(f"[{_utcnow()}] Starting detached release in {repo}: {deploy_cmd}", flush=True)
    has_origin = subprocess.run(
        ["git", "-C", str(repo), "remote", "get-url", "origin"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).returncode == 0
    if has_origin:
        print(f"[{_utcnow()}] Updating checkout from origin/{def_branch}...", flush=True)
        f_rc = subprocess.run(["git", "-C", str(repo), "fetch", "origin", def_branch], text=True, timeout=60).returncode
        if f_rc != 0:
            raise RuntimeError(f"git fetch origin {def_branch} failed with exit code {f_rc}")
        cur_br = subprocess.run(
            ["git", "-C", str(repo), "branch", "--show-current"],
            capture_output=True,
            text=True,
        ).stdout.strip()
        if cur_br and cur_br != def_branch:
            dirty = subprocess.run(
                ["git", "-C", str(repo), "status", "--porcelain"],
                capture_output=True,
                text=True,
            ).stdout.strip()
            if not dirty:
                subprocess.run(["git", "-C", str(repo), "checkout", def_branch], text=True, timeout=30)
        p_rc = subprocess.run(
            ["git", "-C", str(repo), "pull", "--rebase", "--autostash", "origin", def_branch],
            text=True,
            timeout=120,
        ).returncode
        if p_rc != 0:
            raise RuntimeError(f"git pull --rebase --autostash origin {def_branch} failed with exit code {p_rc}")

    hr = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True)
    if hr.returncode == 0:
        head_sha = hr.stdout.strip()

    print(f"[{_utcnow()}] Executing deploy command at {head_sha[:12]}: {deploy_cmd}", flush=True)
    cmd_res = subprocess.run(["/bin/sh", "-lc", deploy_cmd], cwd=str(repo))
    if cmd_res.returncode != 0:
        print(f"[{_utcnow()}] Deploy command failed with exit code {cmd_res.returncode}", flush=True)
        _write_result(False, head_sha, _tail_log() or f"Command exited with code {cmd_res.returncode}")
        sys.exit(cmd_res.returncode)

    hr2 = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True)
    if hr2.returncode == 0 and hr2.stdout.strip():
        head_sha = hr2.stdout.strip()

    print(f"[{_utcnow()}] Release succeeded at {head_sha[:12]}", flush=True)
    _write_result(True, head_sha, "")
except Exception as exc:
    print(f"[{_utcnow()}] Release error: {exc}", flush=True)
    tail = _tail_log()
    err_msg = tail if tail else str(exc)
    if str(exc) not in err_msg:
        err_msg = (err_msg + "\n" + str(exc)).strip()
    _write_result(False, head_sha, err_msg[-4000:])
    sys.exit(1)
"""


_SHUTDOWN_CHECKPOINT_MSG = "Paused cleanly for system update — will resume automatically on startup."
_RESUME_CONTINUATION_PROMPT = (
    "Swarm restarted cleanly after a system update. "
    "Inspect your current worktree (`git status`) and continue right where you left off "
    "without redoing completed work."
)
_STALL_RESUME_PROMPT = (
    "The previous turn stalled due to a transient connection hang. "
    "Inspect git status and continue cleanly from where you left off without redoing completed work."
)
_CONFLICT_STALL_RESUME_PROMPT = (
    "The previous git rebase conflict resolution turn was interrupted by a transient connection issue. "
    "Inspect `git status`, finish resolving any remaining conflict markers, stage the resolved files (`git add`), "
    "and complete `GIT_EDITOR=true git rebase --continue`. "
    "Do NOT run full test suites during this conflict-resolution turn — Swarm automatically runs post-rebase verification right after."
)


class TaskRunner:
    """Concurrent background task executor with bounded parallelism, MergeQueue, and autonomous CIWatcher."""

    def __init__(
        self,
        db: Database,
        backends: BackendRegistry,
        data_dir: Path,
        *,
        ci_poll_interval: float = 25.0,
    ) -> None:
        self.db = db
        self.backends = backends
        self.data_dir = Path(data_dir)
        self.worktrees_root = self.data_dir / "worktrees"
        self.worktrees_root.mkdir(parents=True, exist_ok=True)
        self._pool = ThreadPoolExecutor(max_workers=16, thread_name_prefix="wb-task")
        self._ask_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="wb-ask")
        self._lock = threading.Lock()
        self._shutting_down = threading.Event()
        self._shutdown_notified: set[str] = set()
        self._cancels: dict[str, threading.Event] = {}
        self._procs: dict[str, dict[str, Any]] = {}
        self._active: set[str] = set()
        self._shipping_active: set[str] = set()
        self._ask_lock = threading.Lock()
        self._ask_cancels: dict[str, threading.Event] = {}
        self._ask_procs: dict[str, dict[str, Any]] = {}
        self._ask_active: set[str] = set()
        self._pending: deque[tuple[str, bool, str, bool]] = deque()
        self._pending_ids: set[str] = set()
        self._merge_locks: dict[str, threading.Lock] = {}
        # Autonomous CI watcher & ReleaseManager state
        self._ci_poll_interval = max(0.5, ci_poll_interval)
        self._release_debounce_seconds = 45.0
        self._release_stuck_timeout_seconds = 1200.0
        self._self_release_max_wait_seconds = 600.0
        self._recovery_backoff_seconds = 3.0
        self._ci_stop = threading.Event()
        self._ci_wake = threading.Event()
        self._ci_fix_attempts: dict[str, int] = {}
        self._ci_rebase_attempts: dict[str, int] = {}
        self._ci_handled_head: dict[str, str] = {}
        self._ci_remediating: set[str] = set()
        self._post_merge_done: set[str] = set()
        self._release_last_ship_ts: dict[str, float] = {}
        self._release_wait_since: dict[str, float] = {}
        self._release_busy: set[str] = set()
        self._release_procs: dict[str, subprocess.Popen[Any]] = {}
        self._release_fixed_heads: dict[str, str] = {}
        self._release_fix_attempts: dict[str, int] = {}
        self._release_updated_heads: dict[str, str] = {}
        self._release_last_poll_ts: float = 0.0
        self._ci_thread = threading.Thread(target=self._ci_watch_loop, name="wb-ci-watch", daemon=True)
        self._ci_thread.start()

    def _merge_lock_for(self, project_id: str) -> threading.Lock:
        with self._lock:
            lk = self._merge_locks.get(project_id)
            if lk is None:
                lk = threading.Lock()
                self._merge_locks[project_id] = lk
            return lk

    def _max_parallel(self) -> int:
        try:
            n = int(self.db.get_setting("max_parallel_tasks", 6))
            return max(1, min(16, n))
        except Exception:
            return 6

    def _record_shutdown_checkpoint(self, task_id: str) -> None:
        """Post a single quiet checkpoint note during graceful shutdown without altering task status."""
        with self._lock:
            if task_id in self._shutdown_notified:
                return
            self._shutdown_notified.add(task_id)
        try:
            task = self.db.get_task(task_id)
            if task and task["status"] in ("queued", "triaging", "planning", "running", "verifying", "shipping"):
                self.db.add_message(
                    task_id,
                    "system",
                    _SHUTDOWN_CHECKPOINT_MSG,
                    project_id=task["project_id"],
                )
        except Exception:
            pass

    def shutdown(self) -> None:
        self._shutting_down.set()
        self._ci_stop.set()
        self._ci_wake.set()
        procs_to_wait: list[subprocess.Popen[Any]] = []
        with self._lock:
            self._pending.clear()
            self._pending_ids.clear()
            active_task_ids = list(self._active | self._shipping_active)
            for ev in self._cancels.values():
                ev.set()
            for holder in self._procs.values():
                proc = holder.get("proc")
                if proc and proc.poll() is None:
                    procs_to_wait.append(proc)
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                    except Exception:
                        try:
                            proc.terminate()
                        except Exception:
                            pass
        with self._ask_lock:
            for ev in self._ask_cancels.values():
                ev.set()
            for holder in self._ask_procs.values():
                proc = holder.get("proc")
                if proc and proc.poll() is None:
                    procs_to_wait.append(proc)
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                    except Exception:
                        try:
                            proc.terminate()
                        except Exception:
                            pass

        # Record quiet pause checkpoints while SQLite is still open; never mark tasks cancelled/failed.
        for tid in active_task_ids:
            self._record_shutdown_checkpoint(tid)

        # Wait briefly (up to 2s) for child processes to terminate cleanly on SIGTERM
        # and active worker turns to unwind before the database closes.
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            procs_alive = any(p.poll() is None for p in procs_to_wait)
            with self._lock:
                workers_alive = bool(self._active or self._shipping_active)
            if not procs_alive and not workers_alive:
                break
            time.sleep(0.05)

        self._pool.shutdown(wait=False)
        self._ask_pool.shutdown(wait=False)

    def _clear_active_and_dispatch(self, task_id: str) -> None:
        next_job: tuple[str, bool, str, bool, threading.Event, dict[str, Any]] | None = None
        with self._lock:
            self._active.discard(task_id)
            self._cancels.pop(task_id, None)
            self._procs.pop(task_id, None)
            next_job = self._pop_next_locked()
        if next_job is not None:
            nid, sc, fu, rp, ev, holder = next_job
            self._pool.submit(self._run_safe, nid, ev, holder, sc, fu, rp)

    def _pop_next_locked(self) -> tuple[str, bool, str, bool, threading.Event, dict[str, Any]] | None:
        if self._shutting_down.is_set() or len(self._active) >= self._max_parallel():
            return None
        while self._pending:
            tid, sc, fu, rp = self._pending.popleft()
            self._pending_ids.discard(tid)
            if tid in self._active:
                continue
            self._active.add(tid)
            ev = threading.Event()
            holder: dict[str, Any] = {}
            self._cancels[tid] = ev
            self._procs[tid] = holder
            return tid, sc, fu, rp, ev, holder
        return None

    def is_running(self, task_id: str) -> bool:
        with self._lock:
            return task_id in self._active or task_id in self._shipping_active

    def _resume_ship_safe(self, task_id: str) -> None:
        try:
            if self._shutting_down.is_set():
                self._record_shutdown_checkpoint(task_id)
                return
            self.ship_task_sync(task_id, push=True)
        except Exception as exc:
            if self._shutting_down.is_set():
                self._record_shutdown_checkpoint(task_id)
                return
            task = self.db.get_task(task_id)
            pid = task["project_id"] if task else ""
            self.db.update_task(task_id, {"status": "ready", "error": f"Resume ship error: {exc}"})
            self.db.add_message(task_id, "system", f"Resume ship failed: {exc}", project_id=pid)
        finally:
            with self._lock:
                self._shipping_active.discard(task_id)
            if not self._shutting_down.is_set():
                self._sync_parent_mission(task_id)

    def resume_interrupted(self) -> list[str]:
        """Reconcile detached releases and losslessly recover all tasks interrupted by a restart/switch."""
        try:
            upgrade_weak_verify_commands(self.db)
        except Exception:
            pass
        try:
            self.reconcile_command_releases()
        except Exception:
            pass
        resumed: list[str] = []
        seen: set[str] = set()

        for status in ("shipping", "running", "verifying", "triaging", "queued"):
            for t in self.db.list_tasks(status=status, limit=500):
                tid = t["id"]
                if tid in seen:
                    continue
                seen.add(tid)
                wt_str = (t.get("worktree_path") or "").strip()
                wt_path = Path(wt_str) if wt_str else None
                has_worktree = bool(wt_path and wt_path.is_dir())
                has_session = bool((t.get("session_id") or "").strip())

                if status == "shipping":
                    if has_worktree and wt_path is not None:
                        cleanup_interrupted_git_state(wt_path)
                        with self._lock:
                            if tid in self._active or tid in self._pending_ids or tid in self._shipping_active:
                                continue
                            self._shipping_active.add(tid)
                        self._pool.submit(self._resume_ship_safe, tid)
                        resumed.append(tid)
                    elif t.get("pr_url"):
                        self.db.update_task(tid, {"status": "watching_ci", "error": ""})
                        self._ci_wake.set()
                        resumed.append(tid)
                    else:
                        project = self.db.get_project(t["project_id"])
                        head = (t.get("head_commit") or "").strip()
                        if project and head:
                            repo = Path(project["path"])
                            def_head = get_branch_head(repo, project["default_branch"], fetch=False)
                            if def_head and is_commit_ancestor_or_equal(repo, head, def_head):
                                self._finalize_shipped(tid, project, head, run_deploy=True)
                                resumed.append(tid)
                                continue
                        self.db.update_task(
                            tid,
                            {
                                "status": "ready",
                                "error": "Worktree missing after restart while shipping — please review or retry.",
                            },
                        )
                        self._sync_parent_mission(tid)
                elif status in ("running", "verifying"):
                    if has_worktree and wt_path is not None:
                        cleanup_interrupted_git_state(wt_path)
                    if has_session and has_worktree:
                        if self.enqueue(tid, skip_clarify=True, follow_up_prompt=_RESUME_CONTINUATION_PROMPT):
                            resumed.append(tid)
                    else:
                        if self.enqueue(tid, skip_clarify=has_session):
                            resumed.append(tid)
                else:
                    # queued / triaging
                    if self.enqueue(tid, skip_clarify=has_session):
                        resumed.append(tid)

        # Re-sync parent mission rollup for any swarming parent tasks once children recover.
        for parent in self.db.list_tasks(status="swarming", limit=500):
            self._sync_parent_mission_by_id(parent["id"])

        return resumed

    def stop_task(self, task_id: str) -> bool:
        with self._lock:
            if task_id in self._pending_ids:
                self._pending = deque(x for x in self._pending if x[0] != task_id)
                self._pending_ids.discard(task_id)
            ev = self._cancels.get(task_id)
            holder = self._procs.get(task_id)
            if ev:
                ev.set()
            if holder and holder.get("proc") and holder["proc"].poll() is None:
                try:
                    os.killpg(holder["proc"].pid, 15)
                except Exception:
                    try:
                        holder["proc"].terminate()
                    except Exception:
                        pass
        task = self.db.get_task(task_id)
        if task and task["status"] in ("queued", "triaging", "planning", "running", "verifying", "watching_ci", "shipping"):
            self.db.update_task(task_id, {"status": "stopped", "error": "Stopped by user", "finished_at": utcnow()})
            self.db.add_message(task_id, "system", "Task stopped by user.", project_id=task["project_id"])
            return True
        return False

    def enqueue(
        self,
        task_id: str,
        *,
        skip_clarify: bool = False,
        follow_up_prompt: str = "",
        revise_plan: bool = False,
    ) -> bool:
        """Schedule a task on the bounded concurrent pool; excess tasks wait cleanly in FIFO order."""
        job: tuple[str, bool, str, bool, threading.Event, dict[str, Any]] | None = None
        with self._lock:
            if self._shutting_down.is_set():
                return False
            if task_id in self._active or task_id in self._pending_ids:
                return False
            self._pending.append((task_id, skip_clarify, follow_up_prompt, revise_plan))
            self._pending_ids.add(task_id)
            job = self._pop_next_locked()
        if job is not None:
            tid, sc, fu, rp, ev, holder = job
            self._pool.submit(self._run_safe, tid, ev, holder, sc, fu, rp)
        return True

    def _run_safe(
        self,
        task_id: str,
        cancel_ev: threading.Event,
        proc_holder: dict[str, Any],
        skip_clarify: bool,
        follow_up_prompt: str,
        revise_plan: bool = False,
    ) -> None:
        try:
            self._execute_pipeline(task_id, cancel_ev, proc_holder, skip_clarify, follow_up_prompt, revise_plan)
        except Exception as exc:
            if self._shutting_down.is_set():
                self._record_shutdown_checkpoint(task_id)
                return
            task = self.db.get_task(task_id)
            pid = task["project_id"] if task else ""
            self.db.update_task(task_id, {"status": "failed", "error": str(exc), "finished_at": utcnow()})
            self.db.add_message(task_id, "system", f"Unexpected runner error: {exc}", project_id=pid)
        finally:
            self._clear_active_and_dispatch(task_id)
            if not self._shutting_down.is_set():
                self._sync_parent_mission(task_id)

    def _sync_parent_mission(self, child_task_id: str) -> None:
        """Roll up child worker status onto parent Swarm mission automatically."""
        child = self.db.get_task(child_task_id)
        if not child or not child.get("parent_task_id"):
            return
        self._sync_parent_mission_by_id(child["parent_task_id"])

    def _sync_parent_mission_by_id(self, parent_id: str) -> None:
        parent = self.db.get_task(parent_id)
        if not parent:
            return
        children = self.db.list_child_tasks(parent_id)
        if not children:
            return
        statuses = [c["status"] for c in children]
        total = len(children)
        shipped = sum(1 for s in statuses if s == "shipped")
        ready = sum(1 for s in statuses if s == "ready")
        failed = sum(1 for s in statuses if s == "failed")
        needs = sum(1 for s in statuses if s in ("needs_input", "awaiting_approval"))
        active = sum(1 for s in statuses if s in ("queued", "triaging", "planning", "running", "verifying", "watching_ci", "shipping"))

        summary = f"{shipped + ready}/{total} workers done"
        if shipped == total:
            new_status = "shipped"
        elif active > 0:
            new_status = "swarming"
        elif needs > 0:
            new_status = "needs_input"
        elif failed > 0 and (shipped + ready) == 0:
            new_status = "failed"
        elif (shipped + ready) > 0:
            new_status = "ready"
        else:
            new_status = "stopped"

        patch: dict[str, Any] = {"status": new_status, "diff_summary": summary}
        if new_status in ("shipped", "ready", "failed", "stopped"):
            patch["finished_at"] = utcnow()
        self.db.update_task(parent_id, patch)

    def _resolve_backend_model(self, project: dict[str, Any], task: dict[str, Any]) -> tuple[str, str, str]:
        backend_id = task.get("backend") or project.get("default_backend") or self.db.get_setting("default_backend", "agy")
        model = task.get("model") or project.get("default_model") or self.db.get_setting("default_model", "")
        effort = task.get("effort") or project.get("default_effort") or self.db.get_setting("default_effort", "high")
        return backend_id, model, effort

    def _stream_handler(self, task_id: str, project_id: str, *, save_session: bool = True):
        def _on_event(ev: dict[str, Any]) -> None:
            etype = ev.get("type")
            if etype == "text_delta":
                self.db.emit("stream.delta", ev, task_id=task_id, project_id=project_id, persist=False)
            elif etype == "tool":
                # Persist completed tool calls for replay; stream active ones live
                persist = ev.get("state") == "DONE"
                self.db.emit("stream.tool", ev, task_id=task_id, project_id=project_id, persist=persist)
            elif etype == "subagent":
                self.db.emit("stream.subagent", ev, task_id=task_id, project_id=project_id, persist=True)
            elif etype == "init" and save_session:
                sid = ev.get("session_id")
                if sid:
                    self.db.update_task(task_id, {"session_id": sid}, emit_event=False)
        return _on_event

    def _record_usage(self, task_id: str, res: TurnResult) -> None:
        u = res.usage
        if any((u.input_tokens, u.output_tokens, u.cache_read_tokens, u.thinking_tokens, u.cost_usd)):
            self.db.add_usage(
                task_id,
                input_tokens=u.input_tokens,
                output_tokens=u.output_tokens,
                cache_read_tokens=u.cache_read_tokens,
                thinking_tokens=u.thinking_tokens,
                cost_usd=u.cost_usd,
            )

    def _run_turn_with_recovery(
        self,
        *,
        task_id: str,
        project_id: str,
        backend: Any,
        cwd: Path,
        prompt: str,
        session_id: str,
        model: str,
        effort: str,
        timeout_seconds: int,
        cancel_ev: threading.Event,
        proc_holder: dict[str, Any],
        preserve_rebase: bool = False,
        early_done_check: Callable[[], bool] | None = None,
    ) -> tuple[TurnResult, int]:
        """Run an execution turn with up to 2 automatic recovery attempts on stall/interrupt/transient errors.

        Attempt 1 resumes the same session_id in the existing worktree.
        Attempt 2 falls back to a fresh session (session_id='') in the same worktree so a wedged session
        never permanently fails a task.
        When `preserve_rebase=True`, stale git lock files are cleared without aborting the active rebase.
        When `early_done_check` returns True after a failed turn, recovery short-circuits immediately.
        """

        def _invoke(turn_prompt: str, sid: str) -> TurnResult:
            turn_res = backend.run_turn(
                cwd=cwd,
                prompt=turn_prompt,
                session_id=sid,
                model=model,
                effort=effort,
                timeout_seconds=timeout_seconds,
                on_event=self._stream_handler(task_id, project_id),
                cancel_event=cancel_ev,
                proc_holder=proc_holder,
            )
            self._record_usage(task_id, turn_res)
            if turn_res.session_id:
                try:
                    self.db.update_task(task_id, {"session_id": turn_res.session_id}, emit_event=False)
                except Exception:
                    pass
            return turn_res

        res = _invoke(prompt, session_id)
        if self._shutting_down.is_set() or cancel_ev.is_set():
            return res, 0
        if res.ok or not _is_transient_backend_error(res.error):
            return res, 0
        if early_done_check is not None and early_done_check():
            return res, 0

        # Recovery Attempt 1: keep task running, resume same session_id in existing worktree
        low_err = (res.error or "").lower()
        if "stalled" in low_err:
            note1 = "Connection stalled — resuming automatically from where it left off…"
        elif "interrupted" in low_err:
            note1 = "Connection interrupted — resuming automatically from where it left off…"
        else:
            note1 = "Temporary connection hiccup — resuming automatically from where it left off…"
        self.db.add_message(task_id, "system", note1, project_id=project_id)

        if self._recovery_backoff_seconds > 0 and cancel_ev.wait(self._recovery_backoff_seconds):
            return res, 1
        if self._shutting_down.is_set() or cancel_ev.is_set():
            return res, 1

        cleanup_interrupted_git_state(cwd, abort_in_progress=not preserve_rebase)
        latest_task = self.db.get_task(task_id)
        resume_sid = (
            res.session_id
            or (latest_task.get("session_id") if latest_task else "")
            or session_id
            or ""
        ).strip()
        resume_hint = _CONFLICT_STALL_RESUME_PROMPT if preserve_rebase else _STALL_RESUME_PROMPT
        attempt1_prompt = (
            resume_hint
            if resume_sid
            else f"{prompt}\n\n{resume_hint}"
        )
        res = _invoke(attempt1_prompt, resume_sid)
        if self._shutting_down.is_set() or cancel_ev.is_set() or res.ok:
            return res, 1
        if early_done_check is not None and early_done_check():
            return res, 1

        # Recovery Attempt 2: fallback to a fresh session (session_id="") in the SAME worktree
        if not (_is_transient_backend_error(res.error) or (bool(resume_sid) and _is_session_error(res.error))):
            return res, 1

        self.db.add_message(
            task_id,
            "system",
            "Previous session stopped responding — starting a fresh session in the same workspace to finish…",
            project_id=project_id,
        )
        if self._recovery_backoff_seconds > 0 and cancel_ev.wait(self._recovery_backoff_seconds):
            return res, 2
        if self._shutting_down.is_set() or cancel_ev.is_set():
            return res, 2

        cleanup_interrupted_git_state(cwd, abort_in_progress=not preserve_rebase)
        try:
            self.db.update_task(task_id, {"session_id": ""}, emit_event=False)
        except Exception:
            pass
        if preserve_rebase:
            fresh_prompt = (
                f"{prompt}\n\n"
                "The previous session was interrupted mid-rebase, so you are continuing in a fresh session "
                "inside the same worktree. Inspect `git status`, finish resolving any remaining conflict markers, "
                "and complete `GIT_EDITOR=true git rebase --continue` without running full test suites."
            )
        else:
            fresh_prompt = (
                f"{prompt}\n\n"
                "The previous session stalled due to a transient connection hang, so you are continuing "
                "in a fresh session inside the same worktree. Inspect git status and continue cleanly "
                "from where it left off without redoing completed work."
            )
        res = _invoke(fresh_prompt, "")
        return res, 2

    def _revise_plan_readonly(
        self,
        task_id: str,
        project: dict[str, Any],
        task: dict[str, Any],
        backend: Any,
        model: str,
        effort: str,
        feedback: str,
        cancel_ev: threading.Event,
        proc_holder: dict[str, Any],
    ) -> None:
        """Fast read-only plan revision in place without creating a worktree."""
        repo = Path(project["path"])
        self.db.update_task(task_id, {"status": "planning", "error": ""})
        rev_prompt = _build_plan_revision_prompt(project, task, self.db, feedback)
        rev_res = backend.run_turn(
            cwd=repo,
            prompt=rev_prompt,
            session_id="",
            model=model,
            effort="medium" if effort in ("high", "xhigh", "max", "") else effort,
            json_schema=CLARIFY_SCHEMA,
            read_only=True,
            timeout_seconds=120,
            on_event=self._stream_handler(task_id, project["id"], save_session=False),
            cancel_event=cancel_ev,
            proc_holder=proc_holder,
        )
        self._record_usage(task_id, rev_res)
        if self._shutting_down.is_set():
            self._record_shutdown_checkpoint(task_id)
            return
        if cancel_ev.is_set():
            return

        if rev_res.ok and isinstance(rev_res.structured, dict):
            s = rev_res.structured
            plan = _normalize_plan(s.get("plan"), s.get("plan_summary", ""))
            plan_text = _format_plan_text(plan, s.get("plan_summary", ""))
            patch: dict[str, Any] = {"error": ""}
            if s.get("title"):
                patch["title"] = str(s["title"])[:100]
            if plan:
                patch["plan_json"] = json.dumps(plan)
            if plan_text:
                patch["plan_text"] = plan_text

            questions = _normalize_questions(s.get("questions"))
            if not s.get("clear", True) and questions:
                self.db.update_task(task_id, patch)
                self.db.add_questions(task_id, questions, project_id=project["id"])
                self.db.add_message(
                    task_id,
                    "assistant",
                    "Quick question before finalizing the updated plan:",
                    metadata={"plan_summary": plan_text},
                    project_id=project["id"],
                )
                self.db.update_task(task_id, {"status": "needs_input"})
                return

            patch["status"] = "awaiting_approval"
            self.db.update_task(task_id, patch)
            self.db.add_message(
                task_id,
                "assistant",
                f"### Updated Plan\n\n{plan_text or 'Plan updated and ready for your approval.'}",
                metadata={"plan_updated": True},
                project_id=project["id"],
            )
            return

        # Keep task in awaiting_approval with prior plan intact if revision failed
        err = rev_res.error or "Could not update the plan — please try again."
        self.db.update_task(task_id, {"status": "awaiting_approval", "error": err})
        self.db.add_message(task_id, "system", f"Plan update failed: {err}", project_id=project["id"])

    def _execute_pipeline(
        self,
        task_id: str,
        cancel_ev: threading.Event,
        proc_holder: dict[str, Any],
        skip_clarify: bool,
        follow_up_prompt: str,
        revise_plan: bool = False,
    ) -> None:
        task = self.db.get_task(task_id)
        if not task:
            return
        project = self.db.get_project(task["project_id"])
        if not project:
            return
        repo = Path(project["path"])
        backend_id, model, effort = self._resolve_backend_model(project, task)
        backend = self.backends.get(backend_id)

        if not task.get("started_at"):
            self.db.update_task(task_id, {"started_at": utcnow()})

        # Fast read-only plan iteration: never spin up a worktree while awaiting approval
        if revise_plan:
            self._revise_plan_readonly(
                task_id, project, task, backend, model, effort, follow_up_prompt, cancel_ev, proc_holder
            )
            return

        # --- Stage 1: Fast Read-Only Clarify / Plan / Adaptive Swarm Fan-Out ---
        auto_clarify = bool(self.db.get_setting("auto_clarify", True))
        auto_decompose = bool(self.db.get_setting("auto_decompose", True))
        is_child = bool(task.get("parent_task_id"))
        should_triage = (
            not skip_clarify
            and not follow_up_prompt
            and not task.get("session_id")
            and not is_child
            and (auto_clarify or task["mode"] in ("plan", "swarm"))
        )

        if should_triage:
            self.db.update_task(task_id, {"status": "triaging", "error": ""})
            allow_swarm = auto_decompose or task["mode"] == "swarm"
            triage_prompt = _build_clarify_prompt(project, task, self.db, allow_swarm=allow_swarm)
            triage_res = backend.run_turn(
                cwd=repo,
                prompt=triage_prompt,
                model=model,
                effort="medium" if effort in ("high", "xhigh", "max") else effort,
                json_schema=CLARIFY_SCHEMA,
                read_only=True,
                timeout_seconds=180,
                on_event=self._stream_handler(task_id, project["id"]),
                cancel_event=cancel_ev,
                proc_holder=proc_holder,
            )
            self._record_usage(task_id, triage_res)
            if self._shutting_down.is_set():
                self._record_shutdown_checkpoint(task_id)
                return
            if cancel_ev.is_set():
                return

            triage_recovered = 0
            if not triage_res.ok and _is_transient_backend_error(triage_res.error):
                triage_recovered = 1
                self.db.add_message(
                    task_id,
                    "system",
                    "Connection hiccup while reviewing the request — retrying automatically…",
                    project_id=project["id"],
                )
                if self._recovery_backoff_seconds > 0 and cancel_ev.wait(self._recovery_backoff_seconds):
                    if self._shutting_down.is_set():
                        self._record_shutdown_checkpoint(task_id)
                    return
                if self._shutting_down.is_set():
                    self._record_shutdown_checkpoint(task_id)
                    return
                triage_res = backend.run_turn(
                    cwd=repo,
                    prompt=triage_prompt,
                    model=model,
                    effort="medium" if effort in ("high", "xhigh", "max") else effort,
                    json_schema=CLARIFY_SCHEMA,
                    read_only=True,
                    timeout_seconds=180,
                    on_event=self._stream_handler(task_id, project["id"]),
                    cancel_event=cancel_ev,
                    proc_holder=proc_holder,
                )
                self._record_usage(task_id, triage_res)
                if self._shutting_down.is_set():
                    self._record_shutdown_checkpoint(task_id)
                    return
                if cancel_ev.is_set():
                    return

            if triage_res.ok and isinstance(triage_res.structured, dict):
                s = triage_res.structured
                plan = _normalize_plan(s.get("plan"), s.get("plan_summary", ""))
                plan_text = _format_plan_text(plan, s.get("plan_summary", ""))
                patch: dict[str, Any] = {}
                if s.get("title"):
                    patch["title"] = str(s["title"])[:100]
                if plan:
                    patch["plan_json"] = json.dumps(plan)
                if plan_text:
                    patch["plan_text"] = plan_text
                if patch:
                    task = self.db.update_task(task_id, patch) or task

                questions = _normalize_questions(s.get("questions"))
                if not s.get("clear", True) and questions:
                    self.db.add_questions(task_id, questions, project_id=project["id"])
                    self.db.add_message(
                        task_id,
                        "assistant",
                        "Quick clarification needed before getting started:",
                        metadata={"plan_summary": plan_text},
                        project_id=project["id"],
                    )
                    self.db.update_task(task_id, {"status": "needs_input"})
                    return

                if task["mode"] == "plan" or bool(s.get("needs_plan_approval", False)):
                    self.db.add_message(
                        task_id,
                        "assistant",
                        f"### Proposed Plan\n\n{plan_text or 'Ready to implement.'}",
                        project_id=project["id"],
                    )
                    self.db.update_task(task_id, {"status": "awaiting_approval"})
                    return

                # Adaptive Flat 1-Level Swarm Fan-Out (2..5 parallel workers in isolated worktrees!)
                raw_subs = [
                    sub
                    for sub in (s.get("subtasks") or [])
                    if isinstance(sub, dict) and sub.get("title") and sub.get("prompt")
                ][:5]
                if allow_swarm and s.get("scope") == "swarm" and len(raw_subs) >= 2:
                    self.db.update_task(
                        task_id,
                        {"status": "swarming", "diff_summary": f"0/{len(raw_subs)} workers done"},
                    )
                    bullet_list = "\n".join(f"- **{sub['title']}**" for sub in raw_subs)
                    self.db.add_message(
                        task_id,
                        "assistant",
                        f"Swarming **{len(raw_subs)} parallel worker agents** in isolated worktrees:\n\n{bullet_list}",
                        project_id=project["id"],
                    )
                    for sub in raw_subs:
                        child = self.db.create_task(
                            project_id=project["id"],
                            parent_task_id=task_id,
                            title=str(sub["title"])[:100],
                            prompt=str(sub["prompt"]),
                            mode="ship",
                            backend=backend_id,
                            model=model,
                            effort=effort,
                            created_by=task.get("created_by", "owner"),
                        )
                        self.enqueue(child["id"], skip_clarify=True)
                    return
            elif not triage_res.ok:
                # If backend failed on triage (e.g. auth error), surface it clearly in plain English!
                friendly_err = _format_friendly_execution_error(triage_res.error, recovery_attempts=triage_recovered)
                self.db.update_task(
                    task_id,
                    {"status": "failed", "error": friendly_err, "finished_at": utcnow()},
                )
                self.db.add_message(task_id, "system", friendly_err, project_id=project["id"])
                return

        if self._shutting_down.is_set():
            self._record_shutdown_checkpoint(task_id)
            return
        if cancel_ev.is_set():
            return

        # --- Stage 2: Isolated Worktree Execution ---
        self.db.update_task(task_id, {"status": "running", "error": ""})
        task = self.db.get_task(task_id) or task

        with self._merge_lock_for(project["id"]):
            existing_wt = Path(task["worktree_path"]) if task.get("worktree_path") else None
            if existing_wt and existing_wt.is_dir() and (existing_wt / ".git").exists():
                wt_dir = existing_wt
                cur_br = subprocess.run(
                    ["git", "-C", str(wt_dir), "branch", "--show-current"],
                    capture_output=True,
                    text=True,
                ).stdout.strip()
                branch = cur_br or task.get("branch") or ""
                base_commit = task.get("base_commit") or get_branch_head(repo, project["default_branch"], fetch=False)
            else:
                wt_dir, branch, base_commit = ensure_worktree(
                    repo=repo,
                    worktrees_root=self.worktrees_root,
                    project_id=project["id"],
                    task_id=task_id,
                    title=task["title"],
                    default_branch=project["default_branch"],
                )
        task = (
            self.db.update_task(
                task_id,
                {
                    "worktree_path": str(wt_dir),
                    "branch": branch,
                    "base_commit": task.get("base_commit") or base_commit,
                },
            )
            or task
        )

        answered_qa = [q for q in self.db.list_questions(task_id) if q.get("answer")]
        if follow_up_prompt:
            exec_prompt = follow_up_prompt
        else:
            exec_prompt = _build_execute_prompt(project, task, self.db, answered_qa=answered_qa)

        res, recovery_attempts = self._run_turn_with_recovery(
            task_id=task_id,
            project_id=project["id"],
            backend=backend,
            cwd=wt_dir,
            prompt=exec_prompt,
            session_id=task.get("session_id", ""),
            model=model,
            effort=effort,
            timeout_seconds=1800,
            cancel_ev=cancel_ev,
            proc_holder=proc_holder,
        )
        if self._shutting_down.is_set():
            self._record_shutdown_checkpoint(task_id)
            return
        if cancel_ev.is_set():
            return

        if not res.ok:
            friendly_err = _format_friendly_execution_error(res.error, recovery_attempts=recovery_attempts)
            self.db.update_task(task_id, {"status": "failed", "error": friendly_err, "finished_at": utcnow()})
            self.db.add_message(task_id, "system", friendly_err, project_id=project["id"])
            return

        if res.text:
            self.db.add_message(
                task_id,
                "assistant",
                res.text,
                metadata={"duration_seconds": round(res.duration_seconds, 1), "backend": backend_id},
                project_id=project["id"],
            )
            self._capture_learnings(res.text, project_id=project["id"], task_id=task_id, wt_dir=wt_dir)

        # Did the agent ask for human input mid-run?
        mid_questions = _extract_needs_input(res.text)
        if mid_questions:
            self.db.add_questions(task_id, mid_questions, project_id=project["id"])
            self.db.update_task(task_id, {"status": "needs_input"})
            return

        # --- Stage 3: Fast Local Verification Sensor (devenv-aware, up to 2 auto-fix retries) ---
        verify_cmd = (project.get("verify_cmd") or "").strip()
        if verify_cmd:
            self.db.update_task(task_id, {"status": "verifying"})
            ok_v, v_err, v_interrupted = self._verify_worktree_with_autofix(
                task_id=task_id,
                project=project,
                task=task,
                wt_dir=wt_dir,
                verify_cmd=verify_cmd,
                cancel_ev=cancel_ev,
                proc_holder=proc_holder,
                label="verify",
                max_fix_attempts=2,
                update_task_status=True,
            )
            if v_interrupted:
                return
            if not ok_v:
                head = commit_wip_if_dirty(wt_dir, task["title"])
                diff = get_diff_info(wt_dir, task.get("base_commit") or base_commit)
                self.db.update_task(
                    task_id,
                    {
                        "status": "ready",
                        "head_commit": head,
                        "diff_summary": f"+{diff['additions']} -{diff['deletions']} ({len(diff['files'])} files) · verify failed",
                        "error": v_err or f"Verification command failed: {verify_cmd}",
                        "finished_at": utcnow(),
                    },
                )
                return

        if self._shutting_down.is_set():
            self._record_shutdown_checkpoint(task_id)
            return
        if cancel_ev.is_set():
            return

        # --- Stage 4: Finalize Diff & Autonomous End-to-End Delivery ---
        head = commit_wip_if_dirty(wt_dir, task["title"])
        diff = get_diff_info(wt_dir, task.get("base_commit") or base_commit)
        diff_summary = f"+{diff['additions']} -{diff['deletions']} ({len(diff['files'])} files)"
        self.db.update_task(task_id, {"head_commit": head, "diff_summary": diff_summary})

        ship_mode = project.get("ship_mode", "auto_merge")
        pr_body = _strip_control_blocks(res.text)
        if ship_mode == "auto_merge" and diff["files"]:
            self.ship_task_sync(task_id, push=True, run_deploy=True, pr_body=pr_body)
        elif ship_mode == "auto_pr" and diff["files"]:
            self._enter_auto_pr_mode(task_id, pr_body=pr_body)
        elif ship_mode == "pr" and diff["files"]:
            pr_res = create_pull_request(
                repo=repo,
                wt_dir=wt_dir,
                branch=branch,
                default_branch=project["default_branch"],
                title=task["title"],
                body=pr_body,
            )
            if pr_res.get("ok"):
                self.db.update_task(
                    task_id,
                    {"status": "ready", "pr_url": pr_res["pr_url"], "finished_at": utcnow()},
                )
                self.db.add_message(task_id, "system", f"Opened PR: {pr_res['pr_url']}", project_id=project["id"])
            else:
                self.db.update_task(
                    task_id,
                    {"status": "ready", "error": pr_res.get("error", ""), "finished_at": utcnow()},
                )
        else:
            self.db.update_task(task_id, {"status": "ready", "finished_at": utcnow()})
            self._schedule_layman_summary(task_id, res.text)

    def _verify_worktree_with_autofix(
        self,
        *,
        task_id: str,
        project: dict[str, Any],
        task: dict[str, Any],
        wt_dir: Path,
        verify_cmd: str,
        cancel_ev: threading.Event,
        proc_holder: dict[str, Any],
        label: str = "verify",
        max_fix_attempts: int = 2,
        context_note: str = "",
        update_task_status: bool = False,
        timeout_seconds: int = 600,
    ) -> tuple[bool, str, bool]:
        """Run `verify_cmd` in `wt_dir`, auto-wrapping `devenv shell` and letting the agent auto-fix failures.

        Returns `(ok, error_message, interrupted_or_cancelled)`.
        """
        effective_verify = verify_cmd
        backend_id, model, effort = self._resolve_backend_model(project, task)
        backend = self.backends.get(backend_id)
        max_rounds = max(1, max_fix_attempts + 1)

        for attempt in range(1, max_rounds + 1):
            if self._shutting_down.is_set():
                self._record_shutdown_checkpoint(task_id)
                return False, "Paused for system update", True
            if cancel_ev.is_set():
                return False, "Stopped by user", True
            ok_v, v_out, v_rc = self._run_shell_step(
                task_id,
                project["id"],
                wt_dir,
                effective_verify,
                label,
                cancel_ev,
                proc_holder,
                timeout_seconds=timeout_seconds,
            )
            if self._shutting_down.is_set():
                self._record_shutdown_checkpoint(task_id)
                return False, "Paused for system update", True
            if cancel_ev.is_set():
                return False, "Stopped by user", True
            # Auto-wrap in `devenv shell --` on exit 127 (command not found) in devenv.nix repos
            if (
                not ok_v
                and (v_rc == 127 or "command not found" in v_out.lower())
                and (wt_dir / "devenv.nix").is_file()
                and not effective_verify.lstrip().startswith("devenv")
            ):
                effective_verify = f"devenv shell -- {effective_verify}"
                self.db.add_message(
                    task_id,
                    "system",
                    "Detected `devenv.nix` after `command not found` — retrying verification inside `devenv shell`...",
                    project_id=project["id"],
                )
                ok_v, v_out, v_rc = self._run_shell_step(
                    task_id,
                    project["id"],
                    wt_dir,
                    effective_verify,
                    label,
                    cancel_ev,
                    proc_holder,
                    timeout_seconds=timeout_seconds,
                )
                if self._shutting_down.is_set():
                    self._record_shutdown_checkpoint(task_id)
                    return False, "Paused for system update", True
                if cancel_ev.is_set():
                    return False, "Stopped by user", True
            if ok_v:
                commit_wip_if_dirty(wt_dir, task["title"])
                passed_prefix = "Post-rebase verification passed" if label == "verify-after-rebase" else "Verification passed"
                self.db.add_message(
                    task_id,
                    "system",
                    f"{passed_prefix} (`{effective_verify}`).",
                    metadata={"verify_output": v_out[-3000:]},
                    project_id=project["id"],
                )
                return True, "", False
            if attempt == max_rounds:
                fail_prefix = (
                    "Post-rebase verification failed"
                    if label == "verify-after-rebase"
                    else "Verification failed"
                )
                self.db.add_message(
                    task_id,
                    "system",
                    f"{fail_prefix} after {max_fix_attempts} auto-fix attempts (`{effective_verify}`):\n```\n{v_out[-3000:]}\n```",
                    project_id=project["id"],
                )
                return False, f"{fail_prefix}: {effective_verify}", False

            retry_prefix = (
                "Post-rebase verification failed"
                if label == "verify-after-rebase"
                else "Verification failed"
            )
            self.db.add_message(
                task_id,
                "system",
                f"{retry_prefix} (attempt {attempt}), asking agent to fix...",
                metadata={"verify_output": v_out[-2000:]},
                project_id=project["id"],
            )
            if update_task_status:
                self.db.update_task(task_id, {"status": "running"})
            ctx_line = f"{context_note}\n\n" if context_note else ""
            fix_prompt = (
                f"{ctx_line}"
                f"The verification command `{effective_verify}` failed with this output:\n\n"
                f"```\n{v_out[-6000:]}\n```\n\n"
                "Please fix the failure cleanly, verify it passes, and commit your fix."
            )
            task = self.db.get_task(task_id) or task
            fix_res, _ = self._run_turn_with_recovery(
                task_id=task_id,
                project_id=project["id"],
                backend=backend,
                cwd=wt_dir,
                prompt=fix_prompt,
                session_id=task.get("session_id", ""),
                model=model,
                effort=effort,
                timeout_seconds=900,
                cancel_ev=cancel_ev,
                proc_holder=proc_holder,
            )
            if self._shutting_down.is_set():
                self._record_shutdown_checkpoint(task_id)
                return False, "Paused for system update", True
            if cancel_ev.is_set():
                return False, "Stopped by user", True
            if fix_res.text:
                self.db.add_message(task_id, "assistant", fix_res.text, project_id=project["id"])
                self._capture_learnings(fix_res.text, project_id=project["id"], task_id=task_id, wt_dir=wt_dir)
            commit_wip_if_dirty(wt_dir, task["title"])
            if update_task_status:
                self.db.update_task(task_id, {"status": "verifying"})
        return False, f"Verification command failed: {effective_verify}", False

    def _fetch_prioritized_failure_logs(self, repo: Path, failed: list[dict[str, str]]) -> str:
        """Fetch failed run logs from up to 2 distinct root-cause checks (concrete jobs first)."""
        prioritized = prioritize_failed_checks(failed)
        seen_runs: set[str] = set()
        parts: list[str] = []
        for chk in prioritized:
            run_id = (chk.get("run_id") or "").strip()
            if not run_id or run_id in seen_runs:
                continue
            seen_runs.add(run_id)
            log_txt = fetch_failed_run_logs(repo, run_id)
            if log_txt:
                parts.append(f"### Check `{chk['name']}` (run {run_id})\n{log_txt}")
            if len(seen_runs) >= 2:
                break
        return "\n\n".join(parts)

    def _run_shell_step(
        self,
        task_id: str,
        project_id: str,
        cwd: Path,
        command: str,
        label: str,
        cancel_ev: threading.Event,
        proc_holder: dict[str, Any],
        timeout_seconds: int = 300,
    ) -> tuple[bool, str, int]:
        self.db.emit(
            "stream.tool",
            {"type": "tool", "state": "ACTIVE", "name": label, "parameters": {"command": command}, "output": ""},
            task_id=task_id,
            project_id=project_id,
            persist=False,
        )
        t0 = time.monotonic()
        proc = subprocess.Popen(
            ["/bin/sh", "-lc", command],
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=_shell_env(),
            start_new_session=True,
        )
        proc_holder["proc"] = proc
        lines: list[str] = []
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                lines.append(line)
                if cancel_ev.is_set() or (time.monotonic() - t0) > timeout_seconds:
                    try:
                        os.killpg(proc.pid, 15)
                    except Exception:
                        pass
                    break
            proc.wait(timeout=5)
        except Exception:
            try:
                os.killpg(proc.pid, 9)
            except Exception:
                pass
        finally:
            try:
                if proc.stdout:
                    proc.stdout.close()
            except Exception:
                pass
            proc_holder.pop("proc", None)

        rc = proc.returncode if proc.returncode is not None else -1
        out = "".join(lines)
        ok = rc == 0 and not cancel_ev.is_set() and not self._shutting_down.is_set()
        if not self._shutting_down.is_set():
            self.db.emit(
                "stream.tool",
                {
                    "type": "tool",
                    "state": "DONE",
                    "name": label,
                    "parameters": {"command": command},
                    "output": out[-4000:],
                    "duration_seconds": round(time.monotonic() - t0, 1),
                    "error": None if ok else {"message": f"exit code {rc}"},
                },
                task_id=task_id,
                project_id=project_id,
                persist=True,
            )
        return ok, out, rc

    def _capture_learnings(self, text: str, *, project_id: str, task_id: str, wt_dir: Path | None = None) -> None:
        items = _extract_learnings(text)
        if not items:
            return
        sha = ""
        if wt_dir and wt_dir.is_dir():
            r = subprocess.run(["git", "-C", str(wt_dir), "rev-parse", "--short", "HEAD"], capture_output=True, text=True)
            if r.returncode == 0:
                sha = r.stdout.strip()
        for it in items[:3]:
            scope_pid = "" if it.get("scope") == "global" else project_id
            saved = self.db.add_learning(
                rule=redact_secrets(it["rule"]),
                project_id=scope_pid,
                commit_sha=sha,
                source_task_id=task_id,
            )
            if saved:
                label = "global" if not scope_pid else "project"
                self.db.add_message(
                    task_id,
                    "system",
                    f"Captured {label} learning: {saved['rule']}",
                    project_id=project_id,
                )

    def _latest_public_summary(self, task_id: str) -> str:
        msgs = self.db.list_messages(task_id)
        for m in reversed(msgs):
            if m.get("role") == "assistant" and m.get("content"):
                cleaned = _strip_control_blocks(m["content"])
                if cleaned:
                    return cleaned
        return ""

    def _latest_post_merge_instructions(self, task_id: str) -> str:
        msgs = self.db.list_messages(task_id)
        for m in reversed(msgs):
            if m.get("role") == "assistant" and m.get("content"):
                inst = _extract_post_merge(m["content"])
                if inst:
                    return inst
        return ""

    def _run_post_merge_if_needed(self, task_id: str, project: dict[str, Any], repo: Path) -> None:
        if task_id in self._post_merge_done:
            return
        inst = self._latest_post_merge_instructions(task_id)
        if not inst:
            return
        self._post_merge_done.add(task_id)
        task = self.db.get_task(task_id)
        if not task:
            return
        self.db.add_message(
            task_id,
            "system",
            f"Running post-merge completion steps:\n{inst}",
            project_id=project["id"],
        )
        backend_id, model, effort = self._resolve_backend_model(project, task)
        backend = self.backends.get(backend_id)
        res = backend.run_turn(
            cwd=repo,
            prompt=(
                f"Your code changes for '{task['title']}' are now merged into `{project['default_branch']}`.\n\n"
                f"Complete these post-merge steps cleanly and report concise verification results:\n{inst}"
            ),
            session_id=task.get("session_id", ""),
            model=model,
            effort=effort,
            timeout_seconds=600,
            on_event=self._stream_handler(task_id, project["id"]),
        )
        self._record_usage(task_id, res)
        if res.text:
            self.db.add_message(task_id, "assistant", res.text, project_id=project["id"])
        if not res.ok:
            self.db.add_message(
                task_id,
                "system",
                f"Post-merge step hit an issue: {res.error}",
                project_id=project["id"],
            )

    def _finalize_shipped(
        self,
        task_id: str,
        project: dict[str, Any],
        head: str,
        *,
        run_deploy: bool = True,
        via_pr: str = "",
    ) -> dict[str, Any]:
        task = self.db.get_task(task_id)
        if not task:
            return {"ok": False, "error": "Task not found"}
        repo = Path(project["path"])
        wt = Path(task["worktree_path"]) if task.get("worktree_path") else None

        deploy_cmd = (project.get("deploy_cmd") or "").strip()
        rel_mode = (project.get("release_mode") or "none").strip()
        if run_deploy and deploy_cmd and rel_mode == "none":
            ev = threading.Event()
            ok_d, d_out, _ = self._run_shell_step(task_id, project["id"], repo, deploy_cmd, "deploy", ev, {})
            if not ok_d:
                self.db.update_task(
                    task_id,
                    {
                        "status": "shipped",
                        "head_commit": head,
                        "error": f"Merged, but deploy failed: {d_out[-500:]}",
                        "finished_at": utcnow(),
                    },
                )
                self.db.add_message(
                    task_id,
                    "system",
                    f"Merged (`{head[:8]}`), but deploy command failed:\n```\n{d_out[-2000:]}\n```",
                    project_id=project["id"],
                )
                return {"ok": True, "head": head, "deploy_ok": False, "deploy_output": d_out[-2000:]}
            self.db.add_message(task_id, "system", f"Deployed via `{deploy_cmd}`.", project_id=project["id"])

        self._run_post_merge_if_needed(task_id, project, repo)

        if wt:
            remove_worktree(repo, wt, task.get("branch", ""))
        self._ci_fix_attempts.pop(task_id, None)
        self._ci_rebase_attempts.pop(task_id, None)
        self._ci_handled_head.pop(task_id, None)
        self.db.update_task(
            task_id,
            {
                "status": "shipped",
                "head_commit": head,
                "worktree_path": "",
                "error": "",
                "finished_at": utcnow(),
            },
        )
        suffix = f" via {via_pr}" if via_pr else ""
        self.db.add_message(
            task_id,
            "system",
            f"Shipped cleanly to `{project['default_branch']}` (`{head[:8]}`){suffix}.",
            project_id=project["id"],
        )
        self._sync_parent_mission(task_id)
        self._schedule_layman_summary(task_id, "")
        # Notify unified ReleaseManager (Branch Promotion or Command Activation)
        fresh_proj = self.db.get_project(project["id"]) or project
        mech = _release_mechanism(fresh_proj)
        if mech:
            self._release_last_ship_ts[project["id"]] = time.monotonic()
            rel_patch: dict[str, Any] = {}
            if mech == "command" and not (fresh_proj.get("release_last_commit") or "").strip():
                base_c = (task.get("base_commit") or "").strip()
                if base_c and base_c != head:
                    rel_patch["release_last_commit"] = base_c
                elif head:
                    prev_r = subprocess.run(
                        ["git", "-C", str(repo), "rev-parse", "--verify", f"{head}~1"],
                        capture_output=True,
                        text=True,
                    )
                    if prev_r.returncode == 0 and prev_r.stdout.strip():
                        rel_patch["release_last_commit"] = prev_r.stdout.strip()
            if fresh_proj.get("release_mode") == "auto" and fresh_proj.get("release_status") in ("healing", "needs_attention"):
                next_st = "watching_ci" if (mech == "branch" and fresh_proj.get("release_pr_url")) else "batching"
                rel_patch["release_status"] = next_st
                rel_patch["release_error"] = ""
                rel_patch["release_detail"] = "Waiting for checks to start…" if next_st == "watching_ci" else ""
            if rel_patch:
                self.db.update_project(project["id"], rel_patch)
            self._ci_wake.set()
        else:
            # Even if this project has no release, finishing a sprint may unblock a fleet-draining release
            self._ci_wake.set()
        return {"ok": True, "head": head}

    # --- Layman Executive Summary Translator ---

    def _schedule_layman_summary(self, task_id: str, latest_text: str = "") -> None:
        raw = _extract_raw_summary_block(latest_text)
        if _is_clean_layman_summary(raw):
            self.db.update_task(task_id, {"summary_json": json.dumps(raw)})
            return
        self._pool.submit(self.summarize_task_sync, task_id, False)

    def summarize_task_sync(self, task_id: str, force: bool = False) -> dict[str, Any]:
        """Generate a crystal-clear, zero-jargon Executive Summary for non-technical readers."""
        task = self.db.get_task(task_id)
        if not task:
            return {"ok": False, "error": "Task not found"}
        if not force and task.get("summary_json"):
            try:
                existing = json.loads(task["summary_json"])
                if _is_clean_layman_summary(existing):
                    return {"ok": True, "summary": existing}
            except Exception:
                pass
        project = self.db.get_project(task["project_id"])
        if not project:
            return {"ok": False, "error": "Project not found"}

        msgs = self.db.list_messages(task_id)
        user_req = redact_secrets(task.get("prompt") or "")[:1500]
        assistant_notes = "\n\n---\n\n".join(
            _strip_control_blocks(m["content"])[:1800]
            for m in msgs
            if m.get("role") == "assistant" and m.get("content")
        )[-4500:]
        if not assistant_notes:
            return {"ok": False, "error": "No assistant output to summarize yet"}

        # Check if the latest assistant message already contains a clean structured summary
        if not force:
            for m in reversed(msgs):
                if m.get("role") == "assistant":
                    raw = _extract_raw_summary_block(m.get("content", ""))
                    if _is_clean_layman_summary(raw):
                        self.db.update_task(task_id, {"summary_json": json.dumps(raw)})
                        return {"ok": True, "summary": raw}

        repo = Path(project["path"])
        backend_id, model, _ = self._resolve_backend_model(project, task)
        backend = self.backends.get(backend_id)

        stage_label = (
            "Published to staging"
            if (task.get("status") == "shipped" and project.get("release_branch"))
            else "Published"
            if task.get("status") == "shipped"
            else "Ready to publish"
            if task.get("status") == "ready"
            else task.get("status", "")
        )
        prompt = f"""You are writing a concise, standalone product update for a NON-TECHNICAL business colleague who knows NOTHING about software engineering, git, branches, commits, worktrees, or CI.

Project: {project['name']}
Task title: {task['title']}
Current state: {stage_label}

Original request:
{user_req}

Engineer's notes:
{assistant_notes}

Write a crystal-clear JSON summary that makes complete sense on its own:
- `headline`: ONE crisp plain-English sentence stating what was built, fixed, or improved (e.g. "Added Wokey.ai as a new AI provider so JarBird can route requests through it.").
- `what_changed`: 2 to 4 short, easy-to-scan plain-English bullets explaining the concrete user-facing or operational changes (under 18 words each).
- `why_it_matters`: ONE short plain sentence explaining why this helps the business, users, or team.
- `status_note`: ONE short plain phrase on verification & readiness (e.g. "All automated tests passed — ready for production release.").

STRICT RULES (never violate):
- ZERO commit hashes (never write 7-character hex codes).
- ZERO git/branch/worktree jargon (never mention `wb/...`, `dev`, `HEAD`, `worktree`, `rebase`, `diff`, `PR #...`, `local-only merge`, or file paths like `Foo.cs`).
- ZERO raw secrets, API keys, or passwords.
- Focus ONLY on what was actually built/accomplished and why — ignore any meta-chatter about rechecks or environment quirks.
"""
        res = backend.run_turn(
            cwd=repo if repo.is_dir() else self.data_dir,
            prompt=prompt,
            model=model,
            effort="low",
            json_schema=SUMMARY_SCHEMA,
            read_only=True,
            timeout_seconds=90,
        )
        self._record_usage(task_id, res)
        if res.ok and isinstance(res.structured, dict) and res.structured.get("headline"):
            clean = {
                "headline": redact_secrets(str(res.structured["headline"])).strip(),
                "what_changed": [
                    redact_secrets(str(x)).strip()
                    for x in (res.structured.get("what_changed") or [])
                    if str(x).strip()
                ][:4],
                "why_it_matters": redact_secrets(str(res.structured.get("why_it_matters") or "")).strip(),
                "status_note": redact_secrets(str(res.structured.get("status_note") or "")).strip(),
            }
            self.db.update_task(task_id, {"summary_json": json.dumps(clean)})
            return {"ok": True, "summary": clean}
        return {"ok": False, "error": res.error or "Summary generation failed"}

    # --- Unified Production Release Manager (Branch Promotion OR Command Activation) ---

    def trigger_release_sync(self, project_id: str, *, force: bool = False) -> dict[str, Any]:
        """Execute a production release via Branch Promotion (release_branch) or detached Command Activation (deploy_cmd)."""
        project = self.db.get_project(project_id)
        if not project:
            return {"ok": False, "error": "Project not found"}
        kind = _detect_release_kind(project)
        if not kind:
            return {"ok": False, "error": "No production release branch or deploy command configured for this project"}

        with self._lock:
            if project_id in self._release_busy:
                return {"ok": False, "error": "Release is already in progress"}
            self._release_busy.add(project_id)

        try:
            if kind == "command":
                return self._trigger_command_release_locked(project, force=force)
            return self._trigger_branch_release_locked(project)
        finally:
            with self._lock:
                self._release_busy.discard(project_id)

    def _trigger_command_release_locked(self, project: dict[str, Any], *, force: bool = False) -> dict[str, Any]:
        project_id = project["id"]
        deploy_cmd = (project.get("deploy_cmd") or "").strip()
        def_branch = (project.get("default_branch") or "main").strip()
        repo = Path(project["path"])
        if not repo.is_dir():
            return {"ok": False, "error": f"Project directory does not exist: {repo}"}

        if not force and (project.get("release_status") or "") == "releasing":
            return {"ok": False, "error": "Release is already in progress"}

        last_commit = (project.get("release_last_commit") or "").strip()
        cnt, _, head_sha = count_commits_since(repo, def_branch, last_commit, fetch=True)
        if not force and last_commit and cnt == 0:
            self.db.update_project(
                project_id,
                {
                    "release_pending_count": 0,
                    "release_status": "",
                    "release_error": "",
                    "release_detail": "",
                    "release_started_at": "",
                },
            )
            return {"ok": True, "already_up_to_date": True, "pending_count": 0}

        log_dir = self.data_dir / "release-logs"
        res_dir = self.data_dir / "release-results"
        log_dir.mkdir(parents=True, exist_ok=True)
        res_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f"{project_id}.log"
        result_path = res_dir / f"{project_id}.json"
        result_path.unlink(missing_ok=True)

        self.db.update_project(
            project_id,
            {
                "release_pending_count": cnt if cnt > 0 else int(project.get("release_pending_count") or 0),
                "release_status": "releasing",
                "release_error": "",
                "release_detail": "Activating update…",
                "release_started_at": utcnow(),
            },
        )

        try:
            with open(log_path, "wb") as log_f:
                proc = subprocess.Popen(
                    [
                        sys.executable,
                        "-c",
                        _DETACHED_RELEASE_HELPER,
                        str(repo),
                        def_branch,
                        deploy_cmd,
                        str(result_path),
                        str(log_path),
                    ],
                    cwd=str(repo),
                    stdin=subprocess.DEVNULL,
                    stdout=log_f,
                    stderr=subprocess.STDOUT,
                    env=_shell_env(),
                    start_new_session=True,
                    close_fds=True,
                )
            with self._lock:
                self._release_procs[project_id] = proc
        except Exception as exc:
            err = f"Failed to launch release command: {exc}"
            self.db.update_project(
                project_id,
                {"release_status": "needs_attention", "release_error": err, "release_detail": "", "release_started_at": ""},
            )
            return {"ok": False, "error": err}

        self._ci_wake.set()
        return {
            "ok": True,
            "releasing": True,
            "mechanism": "command",
            "pending_count": cnt,
            "commit": head_sha,
            "log_path": str(log_path),
            "result_path": str(result_path),
        }

    def _trigger_branch_release_locked(self, project: dict[str, Any]) -> dict[str, Any]:
        project_id = project["id"]
        rel_branch = (project.get("release_branch") or "").strip()
        def_branch = (project.get("default_branch") or "main").strip()
        repo = Path(project["path"])

        cnt, subjects = count_unreleased_commits(repo, def_branch, rel_branch)
        if cnt == 0:
            self.db.update_project(
                project_id,
                {
                    "release_pending_count": 0,
                    "release_status": "",
                    "release_error": "",
                    "release_detail": "",
                    "release_started_at": "",
                },
            )
            return {"ok": True, "already_up_to_date": True, "pending_count": 0}

        started_at = (project.get("release_started_at") or "").strip() or utcnow()
        self.db.update_project(
            project_id,
            {
                "release_pending_count": cnt,
                "release_status": "releasing",
                "release_error": "",
                "release_detail": f"Preparing release to {rel_branch}…",
                "release_started_at": started_at,
            },
        )

        protected = is_branch_protected(project.get("repo_slug", ""), rel_branch)
        if not protected:
            dr = release_direct_push(repo, def_branch, rel_branch)
            if dr.get("ok"):
                self.db.update_project(
                    project_id,
                    {
                        "release_pending_count": 0,
                        "release_status": "released",
                        "release_pr_url": "",
                        "release_last_at": utcnow(),
                        "release_error": "",
                        "release_detail": "",
                        "release_started_at": "",
                    },
                )
                return {"ok": True, "released": True, "count": cnt}
            if not dr.get("protected"):
                err = dr.get("error", "Release push failed")
                self.db.update_project(
                    project_id,
                    {"release_status": "needs_attention", "release_error": err, "release_detail": "", "release_started_at": ""},
                )
                return {"ok": False, "error": err}

        # Protected production branch (e.g. jarbird/main, nodocom/main): open/reuse release PR and watch CI!
        bullets = "\n".join(f"- {s}" for s in subjects[:15])
        title = f"Release to {rel_branch} ({cnt} {'update' if cnt == 1 else 'updates'})"
        body = f"### Changes included in this release ({cnt})\n\n{bullets}"
        pr = ensure_release_pr(
            repo=repo,
            default_branch=def_branch,
            release_branch=rel_branch,
            title=title,
            body=body,
        )
        if not pr.get("ok"):
            err = pr.get("error", "Could not create release PR")
            self.db.update_project(
                project_id,
                {"release_status": "needs_attention", "release_error": err, "release_detail": "", "release_started_at": ""},
            )
            return {"ok": False, "error": err}

        self.db.update_project(
            project_id,
            {
                "release_pending_count": cnt,
                "release_status": "watching_ci",
                "release_pr_url": pr["pr_url"],
                "release_error": "",
                "release_detail": "Waiting for checks to start…",
                "release_started_at": started_at,
            },
        )
        self._ci_wake.set()
        return {"ok": True, "watching_ci": True, "pr_url": pr["pr_url"], "count": cnt}

    def _has_active_release_fix(self, project_id: str) -> bool:
        """Return True if an autonomous swarm-release fix task is already queued or running for this project."""
        active_states = {"queued", "triaging", "planning", "swarming", "running", "verifying", "watching_ci", "shipping"}
        for t in self.db.list_tasks(project_id=project_id, limit=30):
            if t.get("created_by") == "swarm-release" and t.get("status") in active_states:
                return True
        return False

    def _handle_command_release_failure(
        self,
        proj: dict[str, Any],
        *,
        commit: str,
        err_tail: str,
        rel_mode: str,
        deploy_cmd: str,
        def_branch: str,
    ) -> None:
        pid = proj["id"]
        repo = Path(proj["path"])
        clean_err = err_tail[-3000:] if err_tail else f"Release command `{deploy_cmd}` failed."
        summary_line = clean_err.splitlines()[-1][:200] if clean_err else deploy_cmd

        if rel_mode != "auto":
            self.db.update_project(
                pid,
                {
                    "release_status": "needs_attention",
                    "release_error": clean_err[-500:],
                    "release_detail": "",
                    "release_started_at": "",
                },
            )
            return

        if self._has_active_release_fix(pid):
            if (proj.get("release_status") or "") != "healing":
                self.db.update_project(
                    pid,
                    {
                        "release_status": "healing",
                        "release_error": f"Auto-fixing release failure: {summary_line}",
                        "release_detail": "Auto-fixing release…",
                    },
                )
            return

        head_sha = commit or get_branch_head(repo, def_branch, fetch=False)
        attempts = self._release_fix_attempts.get(pid, 0)
        if attempts < 3 and (not head_sha or self._release_fixed_heads.get(pid) != head_sha):
            if head_sha:
                self._release_fixed_heads[pid] = head_sha
            self._release_fix_attempts[pid] = attempts + 1
            fix_task = self.db.create_task(
                project_id=pid,
                title=f"Fix release failure ({deploy_cmd[:48]})",
                prompt=(
                    f"Production release command `{deploy_cmd}` failed for project `{proj['name']}` on `{def_branch}`.\n\n"
                    f"Failure log tail:\n```\n{clean_err}\n```\n\n"
                    "Diagnose and fix the root cause cleanly, verify locally, and commit so the next automated release succeeds."
                ),
                mode="ship",
                created_by="swarm-release",
            )
            self.enqueue(fix_task["id"], skip_clarify=True)
            self.db.update_project(
                pid,
                {
                    "release_status": "healing",
                    "release_error": f"Auto-fixing release failure ({attempts + 1}/3): {summary_line}",
                    "release_detail": f"Auto-fixing release ({attempts + 1}/3)…",
                },
            )
            return

        self.db.update_project(
            pid,
            {
                "release_status": "needs_attention",
                "release_error": f"Release command failed after {attempts} auto-fix attempt(s): {clean_err[-500:]}",
                "release_detail": "",
                "release_started_at": "",
            },
        )

    def reconcile_command_releases(self) -> None:
        """Consume completed detached command-release result files and guard against stuck releasing states."""
        res_dir = self.data_dir / "release-results"
        projects = self.db.list_projects()
        now_dt = datetime.now(timezone.utc)
        for proj in projects:
            pid = proj["id"]
            if _detect_release_kind(proj) != "command":
                continue
            repo = Path(proj["path"])
            def_branch = (proj.get("default_branch") or "main").strip()
            deploy_cmd = (proj.get("deploy_cmd") or "").strip()
            rel_mode = (proj.get("release_mode") or "none").strip()
            result_path = res_dir / f"{pid}.json"

            if result_path.is_file():
                with self._lock:
                    proc = self._release_procs.pop(pid, None)
                if proc is not None:
                    try:
                        proc.wait(timeout=2.0)
                    except Exception:
                        pass
                try:
                    raw = json.loads(result_path.read_text(encoding="utf-8"))
                except Exception:
                    raw = {"ok": False, "error": "Malformed release result JSON"}
                finally:
                    result_path.unlink(missing_ok=True)

                ok = bool(raw.get("ok"))
                commit = str(raw.get("commit") or "").strip()
                finished_at = str(raw.get("finished_at") or utcnow()).strip()
                err_raw = redact_secrets(str(raw.get("error") or "").strip())

                if ok:
                    last_c = (proj.get("release_last_commit") or "").strip()
                    advances = (
                        not last_c
                        or not commit
                        or commit == last_c
                        or (repo.is_dir() and is_commit_ancestor_or_equal(repo, last_c, commit))
                    )
                    if advances:
                        self._release_fix_attempts.pop(pid, None)
                        self._release_fixed_heads.pop(pid, None)
                        patch: dict[str, Any] = {
                            "release_status": "released",
                            "release_pending_count": 0,
                            "release_last_at": finished_at,
                            "release_error": "",
                            "release_detail": "",
                            "release_started_at": "",
                        }
                        if commit:
                            patch["release_last_commit"] = commit
                        self.db.update_project(pid, patch)
                else:
                    self._handle_command_release_failure(
                        proj,
                        commit=commit,
                        err_tail=err_raw,
                        rel_mode=rel_mode,
                        deploy_cmd=deploy_cmd,
                        def_branch=def_branch,
                    )
                continue

            # Guard against stuck "releasing" state (e.g. detached process died without writing result JSON)
            if (proj.get("release_status") or "") == "releasing":
                updated_raw = (proj.get("updated_at") or "").strip()
                if updated_raw:
                    try:
                        clean = updated_raw[:-1] + "+00:00" if updated_raw.endswith("Z") else updated_raw
                        age_s = (now_dt - datetime.fromisoformat(clean)).total_seconds()
                        if age_s > self._release_stuck_timeout_seconds:
                            self.db.update_project(
                                pid,
                                {
                                    "release_status": "needs_attention",
                                    "release_error": f"Release command `{deploy_cmd}` timed out after {int(self._release_stuck_timeout_seconds // 60)}m without writing a result.",
                                    "release_detail": "",
                                    "release_started_at": "",
                                },
                            )
                    except Exception:
                        pass

    def _update_release_fields_if_changed(self, proj: dict[str, Any], updates: dict[str, Any]) -> None:
        """Persist only changed release fields so polling doesn't emit noisy SSE updates."""
        diff = {k: v for k, v in updates.items() if proj.get(k) != v}
        if diff:
            self.db.update_project(proj["id"], diff)

    @staticmethod
    def _format_branch_release_detail(
        info: dict[str, Any],
        *,
        rel_branch: str,
        fallback: str = "",
    ) -> str:
        pending = info.get("checks_pending") or []
        passed = info.get("checks_passed") or []
        failed = info.get("checks_failed") or []
        merge_state = info.get("merge_state", "UNKNOWN")

        if pending:
            rem = len(pending)
            return f"Running checks ({rem} remaining)"
        if failed:
            names = ", ".join(f["name"] for f in failed[:2])
            return f"Checks failed: {names}"
        if merge_state == "BEHIND":
            return f"Syncing branch with {rel_branch}…"
        if merge_state == "DIRTY":
            return f"Merge conflict with {rel_branch}"
        if info.get("is_draft"):
            return "Release PR is a draft"
        if merge_state in ("CLEAN", "HAS_HOOKS"):
            return "Merging to production…"
        if not passed:
            return fallback or "Waiting for checks to start…"
        if merge_state == "BLOCKED":
            return "Waiting on branch protection…"
        return fallback or "Checking release status…"

    def poll_releases_once(self) -> None:
        """Poll all release-enabled projects (Branch Promotion OR Command Activation): reconcile results, batch, drain, self-heal, and release."""
        self.reconcile_command_releases()
        projects = self.db.list_projects()
        total_active = self.db.count_active_tasks()
        shipping_active = self.db.count_shipping_tasks()
        with self._lock:
            in_mem_active = len(self._active | self._pending_ids | self._shipping_active)
            total_active = max(total_active, in_mem_active)
            shipping_active = max(shipping_active, len(self._shipping_active))
        now_m = time.monotonic()

        for proj in projects:
            if self._ci_stop.is_set():
                return
            pid = proj["id"]
            mech = _release_mechanism(proj)
            if not mech:
                continue
            with self._lock:
                if pid in self._release_busy:
                    continue
            repo = Path(proj["path"])
            if not repo.is_dir():
                continue

            rel_mode = (proj.get("release_mode") or "none").strip()
            def_branch = (proj.get("default_branch") or "main").strip()
            cur_status = proj.get("release_status") or ""
            active_on_proj = int(proj.get("active_count") or 0)

            # --- Mechanism B: Command Activation (detached self-safe deploy_cmd) ---
            if mech == "command":
                if cur_status == "releasing":
                    self._release_wait_since.pop(pid, None)
                    continue

                last_commit = (proj.get("release_last_commit") or "").strip()
                cnt, _, head_sha = count_commits_since(repo, def_branch, last_commit, fetch=True)

                # First initialization on an untouched repo: anchor baseline to current HEAD so no surprise deploy runs
                if not last_commit:
                    if head_sha:
                        init_patch: dict[str, Any] = {"release_last_commit": head_sha, "release_pending_count": 0}
                        if cur_status == "batching":
                            init_patch["release_status"] = ""
                            init_patch["release_error"] = ""
                        self.db.update_project(pid, init_patch)
                    continue

                patch: dict[str, Any] = {}
                if cnt != int(proj.get("release_pending_count") or 0):
                    patch["release_pending_count"] = cnt

                if cnt == 0:
                    if cur_status in ("batching", "healing", "needs_attention"):
                        patch.update(
                            {
                                "release_status": "released" if cur_status == "healing" else "",
                                "release_error": "",
                                "release_detail": "",
                                "release_started_at": "",
                            }
                        )
                    self._release_fix_attempts.pop(pid, None)
                    self._release_fixed_heads.pop(pid, None)
                    self._release_wait_since.pop(pid, None)
                    if patch:
                        self.db.update_project(pid, patch)
                    continue

                if patch:
                    self.db.update_project(pid, patch)

                if cur_status == "healing":
                    self._release_wait_since.pop(pid, None)
                    if self._has_active_release_fix(pid):
                        continue
                    if head_sha and self._release_fixed_heads.get(pid) != head_sha:
                        self.db.update_project(
                            pid,
                            {"release_status": "batching", "release_error": "", "release_detail": ""},
                        )
                        cur_status = "batching"
                    else:
                        self.db.update_project(
                            pid,
                            {
                                "release_status": "needs_attention",
                                "release_error": proj.get("release_error") or "Auto-fix sprint ended without resolving the release failure.",
                                "release_detail": "",
                                "release_started_at": "",
                            },
                        )
                        continue

                if rel_mode == "auto" and cur_status not in ("releasing", "healing", "needs_attention"):
                    self_restarting = _is_self_restarting_project(proj)
                    last_ship = self._release_last_ship_ts.get(pid, 0.0)
                    in_debounce = last_ship > 0 and (now_m - last_ship) < self._release_debounce_seconds

                    if not self_restarting:
                        if active_on_proj > 0 or in_debounce:
                            if cur_status != "batching":
                                self.db.update_project(pid, {"release_status": "batching"})
                        else:
                            self._pool.submit(self.trigger_release_sync, pid)
                        continue

                    # Self-restarting project: prefer clean fleet-wide drain, NEVER interrupt own tasks or any shipping task,
                    # and proceed safely after max wait expires once shipping == 0 and active_on_proj == 0.
                    if active_on_proj > 0 or in_debounce:
                        self._release_wait_since.pop(pid, None)
                        wait_msg = (
                            "Waiting for active sprints on this project to finish before applying update."
                            if active_on_proj > 0
                            else "Batching recent updates before applying system update."
                        )
                        if cur_status != "batching" or (proj.get("release_error") or "") != wait_msg:
                            self.db.update_project(pid, {"release_status": "batching", "release_error": wait_msg})
                        continue

                    if shipping_active > 0:
                        self._release_wait_since.setdefault(pid, now_m)
                        wait_msg = "Waiting for an in-flight git ship to complete before applying system update."
                        if cur_status != "batching" or (proj.get("release_error") or "") != wait_msg:
                            self.db.update_project(pid, {"release_status": "batching", "release_error": wait_msg})
                        continue

                    if total_active > 0:
                        wait_since = self._release_wait_since.setdefault(pid, now_m)
                        waited = now_m - wait_since
                        if waited < self._self_release_max_wait_seconds:
                            rem_s = max(1, int(round(self._self_release_max_wait_seconds - waited)))
                            rem_label = f"{(rem_s + 59) // 60}m" if rem_s >= 60 else f"{rem_s}s"
                            other_label = "1 active sprint" if total_active == 1 else f"{total_active} active sprints"
                            wait_msg = (
                                f"Waiting for {other_label} on other projects to finish cleanly "
                                f"(will safely pause & auto-resume after {rem_label})."
                            )
                            if cur_status != "batching" or (proj.get("release_error") or "") != wait_msg:
                                self.db.update_project(pid, {"release_status": "batching", "release_error": wait_msg})
                            continue

                    # Either fleet drained to 0, or max wait elapsed with 0 shipping tasks and 0 tasks on this project
                    self._release_wait_since.pop(pid, None)
                    self._pool.submit(self.trigger_release_sync, pid)
                continue

            # --- Mechanism A: Branch Promotion (default_branch -> release_branch) ---
            rel_branch = (proj.get("release_branch") or "").strip()
            cnt, _ = count_unreleased_commits(repo, def_branch, rel_branch)
            patch = {}
            if cnt != int(proj.get("release_pending_count") or 0):
                patch["release_pending_count"] = cnt

            pr_url = proj.get("release_pr_url") or ""

            if cnt == 0:
                if cur_status in ("batching", "watching_ci", "healing", "needs_attention") or pr_url:
                    patch.update(
                        {
                            "release_status": "released" if cur_status in ("watching_ci", "healing") else "",
                            "release_pr_url": "",
                            "release_error": "",
                            "release_detail": "",
                            "release_started_at": "",
                        }
                    )
                self._release_fix_attempts.pop(pid, None)
                self._release_fixed_heads.pop(pid, None)
                self._release_updated_heads.pop(pid, None)
                if patch:
                    self.db.update_project(pid, patch)
                continue

            if patch:
                self.db.update_project(pid, patch)

            # 1. Watch an active release PR -> auto-sync BEHIND, auto-merge when green, auto-heal on failure in auto mode!
            if pr_url and cur_status in ("watching_ci", "healing", "needs_attention"):
                # In manual mode, don't auto-heal a failed PR; still detect if user/CI turned it green or merged it.
                info = inspect_pull_request(repo, pr_url)
                if not info.get("ok"):
                    continue
                st = info.get("state", "")
                if st == "MERGED":
                    self._release_fix_attempts.pop(pid, None)
                    self._release_fixed_heads.pop(pid, None)
                    self._release_updated_heads.pop(pid, None)
                    try:
                        sync_release_back_to_default(repo, def_branch, rel_branch)
                    except Exception:
                        pass
                    self.db.update_project(
                        pid,
                        {
                            "release_status": "released",
                            "release_pending_count": 0,
                            "release_pr_url": "",
                            "release_last_at": utcnow(),
                            "release_error": "",
                            "release_detail": "",
                            "release_started_at": "",
                        },
                    )
                    continue
                if st == "CLOSED":
                    self._release_fix_attempts.pop(pid, None)
                    self._release_fixed_heads.pop(pid, None)
                    self._release_updated_heads.pop(pid, None)
                    self.db.update_project(
                        pid,
                        {
                            "release_status": "",
                            "release_pr_url": "",
                            "release_error": "",
                            "release_detail": "",
                            "release_started_at": "",
                        },
                    )
                    continue

                pending = info.get("checks_pending") or []
                failed = info.get("checks_failed") or []
                merge_state = info.get("merge_state", "UNKNOWN")
                head_sha = (info.get("head_sha") or "").strip() or get_branch_head(repo, def_branch, fetch=False)
                started_at = (
                    (proj.get("release_started_at") or "").strip()
                    or (info.get("created_at") or "").strip()
                    or utcnow()
                )

                if not pending and not failed and not info.get("is_draft") and merge_state in ("CLEAN", "HAS_HOOKS"):
                    mres = merge_pull_request(repo, pr_url, delete_branch=False)
                    if mres.get("ok"):
                        self._release_fix_attempts.pop(pid, None)
                        self._release_fixed_heads.pop(pid, None)
                        self._release_updated_heads.pop(pid, None)
                        try:
                            sync_release_back_to_default(repo, def_branch, rel_branch)
                        except Exception:
                            pass
                        self.db.update_project(
                            pid,
                            {
                                "release_status": "released",
                                "release_pending_count": 0,
                                "release_pr_url": "",
                                "release_last_at": utcnow(),
                                "release_error": "",
                                "release_detail": "",
                                "release_started_at": "",
                            },
                        )
                    else:
                        self._update_release_fields_if_changed(
                            proj,
                            {
                                "release_status": "watching_ci",
                                "release_error": "",
                                "release_detail": "Waiting to merge release…",
                                "release_started_at": started_at,
                            },
                        )
                    continue

                # Strict branch protection BEHIND check: auto-sync base branch into head branch (once per head SHA)
                if (
                    merge_state == "BEHIND"
                    and not failed
                    and not info.get("is_draft")
                    and (rel_mode == "auto" or not pending)
                ):
                    sync_detail = f"Syncing branch with {rel_branch}…"
                    sha_key = head_sha or pr_url
                    if self._release_updated_heads.get(pid) != sha_key:
                        self._release_updated_heads[pid] = sha_key
                        upd = update_pull_request_branch(repo, pr_url)
                        if upd.get("ok"):
                            self._update_release_fields_if_changed(
                                proj,
                                {
                                    "release_status": "watching_ci",
                                    "release_error": "",
                                    "release_detail": sync_detail,
                                    "release_started_at": started_at,
                                },
                            )
                        else:
                            err_txt = redact_secrets(str(upd.get("error") or "Could not update release branch"))
                            low_err = err_txt.lower()
                            if "conflict" in low_err or "not mergeable" in low_err:
                                self._update_release_fields_if_changed(
                                    proj,
                                    {
                                        "release_status": "needs_attention",
                                        "release_error": f"Branch sync conflict with {rel_branch}: {err_txt[:300]}",
                                        "release_detail": f"Merge conflict with {rel_branch}",
                                        "release_started_at": started_at,
                                    },
                                )
                            else:
                                self._update_release_fields_if_changed(
                                    proj,
                                    {
                                        "release_status": "watching_ci",
                                        "release_error": "",
                                        "release_detail": sync_detail,
                                        "release_started_at": started_at,
                                    },
                                )
                    else:
                        detail = self._format_branch_release_detail(info, rel_branch=rel_branch, fallback=sync_detail)
                        self._update_release_fields_if_changed(
                            proj,
                            {
                                "release_status": "watching_ci",
                                "release_error": "",
                                "release_detail": detail,
                                "release_started_at": started_at,
                            },
                        )
                    continue

                # Checks are actively running again (e.g. after an auto-fix or branch sync pushed to dev) -> watching_ci!
                if pending:
                    detail = self._format_branch_release_detail(info, rel_branch=rel_branch)
                    updates: dict[str, Any] = {
                        "release_detail": detail,
                        "release_started_at": started_at,
                    }
                    if cur_status in ("healing", "needs_attention") and rel_mode == "auto":
                        updates["release_status"] = "watching_ci"
                        updates["release_error"] = ""
                    self._update_release_fields_if_changed(proj, updates)
                    continue

                if failed and not pending:
                    prioritized = prioritize_failed_checks(failed)
                    names = ", ".join(f["name"] for f in prioritized[:3])
                    if rel_mode != "auto":
                        self._update_release_fields_if_changed(
                            proj,
                            {
                                "release_status": "needs_attention",
                                "release_error": f"Release check failed: {names}",
                                "release_detail": f"Check failed: {names}",
                                "release_started_at": started_at,
                            },
                        )
                        continue

                    # Auto mode: NEVER leave the user with a manual Retry while we can self-heal!
                    if self._has_active_release_fix(pid):
                        self._update_release_fields_if_changed(
                            proj,
                            {
                                "release_status": "healing",
                                "release_error": f"Auto-fixing release checks: {names}",
                                "release_detail": "Auto-fixing failing checks…",
                                "release_started_at": started_at,
                            },
                        )
                        continue

                    # Grace window right after a fix ships to default_branch while GitHub queues fresh CI checks
                    last_ship = self._release_last_ship_ts.get(pid, 0.0)
                    if last_ship > 0 and (now_m - last_ship) < 45.0:
                        self._update_release_fields_if_changed(
                            proj,
                            {
                                "release_status": "watching_ci",
                                "release_error": "",
                                "release_detail": "Waiting for new checks…",
                                "release_started_at": started_at,
                            },
                        )
                        continue

                    attempts = self._release_fix_attempts.get(pid, 0)

                    # Spawn an autonomous fix sprint (up to 3 consecutive attempts per release cycle, once per failing head SHA)
                    if head_sha and self._release_fixed_heads.get(pid) != head_sha and attempts < 3:
                        self._release_fixed_heads[pid] = head_sha
                        self._release_fix_attempts[pid] = attempts + 1
                        log_txt = self._fetch_prioritized_failure_logs(repo, prioritized)
                        fix_task = self.db.create_task(
                            project_id=pid,
                            title=f"Fix release check failure ({names})",
                            prompt=(
                                f"Production release PR ({pr_url}) from `{def_branch}` to `{rel_branch}` failed CI checks ({names}).\n\n"
                                f"Failed log excerpt:\n```\n{log_txt or '(inspect failing workflow run via gh)'}\n```\n\n"
                                "Fix the root cause cleanly, verify locally (including lint and affected tests), and commit so the release PR turns green and deploys automatically."
                            ),
                            mode="ship",
                            created_by="swarm-release",
                        )
                        self.enqueue(fix_task["id"], skip_clarify=True)
                        self.db.update_project(
                            pid,
                            {
                                "release_status": "healing",
                                "release_error": f"Auto-fixing release checks: {names}",
                                "release_detail": "Auto-fixing failing checks…",
                                "release_started_at": started_at,
                            },
                        )
                    elif cur_status != "needs_attention":
                        # Only escalate after retries are exhausted or a fix finished without advancing default_branch
                        self.db.update_project(
                            pid,
                            {
                                "release_status": "needs_attention",
                                "release_error": f"Release check still failing after {attempts} auto-fix attempt(s): {names}",
                                "release_detail": f"Check failed: {names}",
                                "release_started_at": started_at,
                            },
                        )
                    continue

                # Non-pending, non-failed, non-mergeable intermediate state (e.g. UNKNOWN / BLOCKED / DIRTY / draft)
                detail = self._format_branch_release_detail(info, rel_branch=rel_branch)
                self._update_release_fields_if_changed(
                    proj,
                    {
                        "release_detail": detail,
                        "release_started_at": started_at,
                    },
                )
                continue

            # 1b. If a pre-release default_branch auto-fix finished without opening a PR, recover or escalate cleanly
            if not pr_url and cur_status == "healing":
                if self._has_active_release_fix(pid):
                    continue
                head_sha = get_branch_head(repo, def_branch, fetch=False)
                if head_sha and self._release_fixed_heads.get(pid) != head_sha:
                    self.db.update_project(pid, {"release_status": "batching", "release_error": ""})
                    cur_status = "batching"
                else:
                    self.db.update_project(
                        pid,
                        {
                            "release_status": "needs_attention",
                            "release_error": proj.get("release_error")
                            or f"Auto-fix sprint ended without resolving `{def_branch}` check failures.",
                        },
                    )
                    continue

            # 2. Smart Auto-Release with Batching + Integration-Branch CI Readiness Gate
            if rel_mode == "auto" and cur_status not in ("releasing", "watching_ci", "healing", "needs_attention"):
                last_ship = self._release_last_ship_ts.get(pid, 0.0)
                if active_on_proj > 0 or (last_ship > 0 and (now_m - last_ship) < self._release_debounce_seconds):
                    if cur_status != "batching":
                        self.db.update_project(pid, {"release_status": "batching"})
                else:
                    # Check default_branch push CI before opening a release PR:
                    # - pending -> wait cleanly (avoids double runner load & Dev tip green churn)
                    # - failed  -> self-heal default_branch before opening a doomed release PR
                    # - success/none -> open/promote the release PR immediately!
                    bchk = inspect_branch_checks(repo, def_branch)
                    bstate = bchk.get("state", "none") if bchk.get("ok") else "none"
                    if bstate == "pending":
                        wait_msg = f"Waiting for `{def_branch}` checks to pass before releasing."
                        if cur_status != "batching" or (proj.get("release_error") or "") != wait_msg:
                            self.db.update_project(pid, {"release_status": "batching", "release_error": wait_msg})
                        continue
                    if bstate == "failed":
                        prioritized = prioritize_failed_checks(bchk.get("checks_failed") or [])
                        names = ", ".join(f["name"] for f in prioritized[:3]) or "CI"
                        if self._has_active_release_fix(pid):
                            self.db.update_project(
                                pid,
                                {"release_status": "healing", "release_error": f"Fixing `{def_branch}` checks before release: {names}"},
                            )
                            continue
                        head_sha = (bchk.get("sha") or "").strip() or get_branch_head(repo, def_branch, fetch=False)
                        attempts = self._release_fix_attempts.get(pid, 0)
                        if head_sha and self._release_fixed_heads.get(pid) != head_sha and attempts < 3:
                            self._release_fixed_heads[pid] = head_sha
                            self._release_fix_attempts[pid] = attempts + 1
                            log_txt = self._fetch_prioritized_failure_logs(repo, prioritized)
                            fix_task = self.db.create_task(
                                project_id=pid,
                                title=f"Fix {def_branch} check failure ({names})",
                                prompt=(
                                    f"Integration branch `{def_branch}` failed CI checks ({names}) before promotion to `{rel_branch}`.\n\n"
                                    f"Failed log excerpt:\n```\n{log_txt or '(inspect failing workflow run via gh)'}\n```\n\n"
                                    f"Fix the root cause cleanly on `{def_branch}`, verify locally, and commit so `{def_branch}` turns green and releases cleanly."
                                ),
                                mode="ship",
                                created_by="swarm-release",
                            )
                            self.enqueue(fix_task["id"], skip_clarify=True)
                            self.db.update_project(
                                pid,
                                {"release_status": "healing", "release_error": f"Fixing `{def_branch}` checks before release: {names}"},
                            )
                        else:
                            self.db.update_project(
                                pid,
                                {
                                    "release_status": "needs_attention",
                                    "release_error": f"`{def_branch}` check still failing after {attempts} auto-fix attempt(s): {names}",
                                },
                            )
                        continue
                    self._pool.submit(self.trigger_release_sync, pid)

    def _enter_auto_pr_mode(self, task_id: str, *, pr_body: str = "") -> dict[str, Any]:
        """Push branch, create/update secret-safe PR, and hand off to zero-slot-cost CIWatcher."""
        task = self.db.get_task(task_id)
        if not task:
            return {"ok": False, "error": "Task not found"}
        project = self.db.get_project(task["project_id"])
        if not project:
            return {"ok": False, "error": "Project not found"}
        wt = Path(task["worktree_path"]) if task.get("worktree_path") else None
        if not wt or not wt.is_dir():
            return {"ok": False, "error": "Task has no active worktree"}
        repo = Path(project["path"])

        body_text = pr_body or self._latest_public_summary(task_id)
        pr_res = create_pull_request(
            repo=repo,
            wt_dir=wt,
            branch=task["branch"],
            default_branch=project["default_branch"],
            title=task["title"],
            body=body_text,
        )
        if not pr_res.get("ok"):
            err = pr_res.get("error", "PR creation failed")
            self.db.update_task(task_id, {"status": "ready", "error": err, "finished_at": utcnow()})
            self.db.add_message(task_id, "system", f"PR creation failed: {err}", project_id=project["id"])
            return {"ok": False, "error": err}

        head = commit_wip_if_dirty(wt, task["title"])
        self.db.update_task(
            task_id,
            {
                "status": "watching_ci",
                "pr_url": pr_res["pr_url"],
                "head_commit": head,
                "error": "",
            },
        )
        self.db.add_message(
            task_id,
            "system",
            f"PR ready ({pr_res['pr_url']}) — watching CI and will auto-rebase, self-heal, and merge automatically.",
            project_id=project["id"],
        )
        self._ci_wake.set()
        return {"ok": True, "pr_url": pr_res["pr_url"], "watching_ci": True}

    def _ci_watch_loop(self) -> None:
        while not self._ci_stop.is_set():
            try:
                self.poll_ci_once()
                if (time.monotonic() - self._release_last_poll_ts) >= max(self._ci_poll_interval, 20.0):
                    self._release_last_poll_ts = time.monotonic()
                    self.poll_releases_once()
            except Exception:
                pass
            self._ci_wake.wait(timeout=self._ci_poll_interval)
            self._ci_wake.clear()

    def poll_ci_once(self) -> None:
        """Single deterministic pass over all `watching_ci` tasks (also callable directly from tests)."""
        watching = self.db.list_tasks(status="watching_ci", limit=100)
        for task in watching:
            if self._ci_stop.is_set():
                return
            tid = task["id"]
            with self._lock:
                if tid in self._active or tid in self._pending_ids or tid in self._ci_remediating:
                    continue
            project = self.db.get_project(task["project_id"])
            if not project:
                continue
            repo = Path(project["path"])
            wt = Path(task["worktree_path"]) if task.get("worktree_path") else None
            cwd = wt if (wt and wt.is_dir()) else repo
            pr_ref = task.get("pr_url") or task.get("branch")
            if not pr_ref or not cwd.is_dir():
                continue

            info = inspect_pull_request(cwd, pr_ref)
            if not info.get("ok"):
                continue

            state = info.get("state", "")
            merge_state = info.get("merge_state", "UNKNOWN")
            pending = info.get("checks_pending") or []
            failed = info.get("checks_failed") or []
            summary = info.get("summary") or ""
            head = task.get("head_commit") or ""

            if state == "MERGED":
                sync_local_default_branch(repo, project["default_branch"])
                self._finalize_shipped(tid, project, head, run_deploy=True, via_pr=info.get("url") or pr_ref)
                continue

            if state == "CLOSED":
                self.db.update_task(tid, {"status": "stopped", "error": "PR closed externally", "finished_at": utcnow()})
                self.db.add_message(tid, "system", "PR was closed externally — stopped watching CI.", project_id=project["id"])
                self._sync_parent_mission(tid)
                continue

            # Update live CI summary suffix on diff_summary when it changes
            base_diff = (task.get("diff_summary") or "").split(" · CI")[0].strip()
            new_summary = f"{base_diff} · {summary}" if base_diff else summary
            if summary and new_summary != task.get("diff_summary"):
                self.db.update_task(tid, {"diff_summary": new_summary})

            # 1. Failed CI check -> self-heal automatically (up to 3 rounds)
            if failed and self._ci_handled_head.get(tid) != head:
                attempts = self._ci_fix_attempts.get(tid, 0) + 1
                if attempts > 3:
                    names = ", ".join(f["name"] for f in failed[:4])
                    err = f"CI failed after 3 auto-fix attempts ({names})"
                    self.db.update_task(tid, {"status": "ready", "error": err, "finished_at": utcnow()})
                    self.db.add_message(
                        tid,
                        "system",
                        f"{err}. PR: {info.get('url') or pr_ref}",
                        project_id=project["id"],
                    )
                    self._sync_parent_mission(tid)
                    continue

                self._ci_fix_attempts[tid] = attempts
                self._ci_handled_head[tid] = head
                logs_parts: list[str] = []
                for f in failed[:2]:
                    run_id = f.get("run_id") or ""
                    log_txt = fetch_failed_run_logs(cwd, run_id) if run_id else ""
                    header = f"Check `{f['name']}` failed ({f.get('details_url', '')})"
                    logs_parts.append(f"{header}\n```\n{log_txt or '(no log output available)'}\n```")
                joined_logs = "\n\n".join(logs_parts)
                self.db.add_message(
                    tid,
                    "system",
                    f"CI check failed (auto-fix {attempts}/3): {', '.join(f['name'] for f in failed[:3])} — resuming agent to fix...",
                    project_id=project["id"],
                )
                fix_prompt = (
                    f"GitHub CI failed on PR {info.get('url') or pr_ref} (attempt {attempts}/3).\n\n"
                    f"{joined_logs}\n\n"
                    "Please diagnose and fix the failure cleanly, verify locally, and commit your fix so Swarm can push and re-run CI."
                )
                self.enqueue(tid, skip_clarify=True, follow_up_prompt=fix_prompt)
                continue

            # 2. Branch BEHIND or DIRTY -> auto-rebase (with AI conflict resolution) + push
            if merge_state in ("BEHIND", "DIRTY") and (merge_state == "DIRTY" or not pending):
                rb_attempts = self._ci_rebase_attempts.get(tid, 0) + 1
                if rb_attempts > 5:
                    err = f"PR remained {merge_state} after 5 automatic rebase attempts"
                    self.db.update_task(tid, {"status": "ready", "error": err, "finished_at": utcnow()})
                    self.db.add_message(tid, "system", err, project_id=project["id"])
                    self._sync_parent_mission(tid)
                    continue
                self._ci_rebase_attempts[tid] = rb_attempts
                with self._lock:
                    self._ci_remediating.add(tid)
                self._pool.submit(self._remediate_pr_rebase, tid, project)
                continue

            # 3. All green & mergeable -> serialized auto-merge!
            if not pending and not failed and not info.get("is_draft") and merge_state in ("CLEAN", "HAS_HOOKS"):
                with self._lock:
                    self._ci_remediating.add(tid)
                self._pool.submit(self._merge_green_pr, tid, project, info.get("url") or pr_ref)

    def _remediate_pr_rebase(self, task_id: str, project: dict[str, Any]) -> None:
        try:
            task = self.db.get_task(task_id)
            if not task or task.get("status") != "watching_ci":
                return
            wt = Path(task["worktree_path"]) if task.get("worktree_path") else None
            if not wt or not wt.is_dir():
                return
            repo = Path(project["path"])
            self.db.add_message(
                task_id,
                "system",
                f"PR branch is behind `{project['default_branch']}` — rebasing automatically...",
                project_id=project["id"],
            )
            rb = start_rebase_onto_target(
                repo=repo,
                wt_dir=wt,
                default_branch=project["default_branch"],
                title=task["title"],
            )
            if not rb["ok"]:
                conflicts = rb.get("conflicts") or []
                if conflicts:
                    backend_id, model, effort = self._resolve_backend_model(project, task)
                    backend = self.backends.get(backend_id)
                    pr_proc: dict[str, Any] = {}
                    pr_resolve_prompt = (
                        f"Rebasing your PR onto `{rb['target_ref']}` hit a git rebase conflict in: {', '.join(conflicts)}.\n\n"
                        "Keep this turn strictly focused and fast:\n"
                        "1. Resolve the conflict markers cleanly, preserving both sets of changes.\n"
                        "2. Ensure no conflict markers remain (`git diff --check`) and the working tree is clean.\n"
                        "3. Stage the resolved files (`git add`) and finish `GIT_EDITOR=true git rebase --continue`.\n"
                        "4. Do NOT run full test suites during this conflict-resolution turn."
                    )
                    res_fix, conflict_recovery_attempts = self._run_turn_with_recovery(
                        task_id=task_id,
                        project_id=project["id"],
                        backend=backend,
                        cwd=wt,
                        prompt=pr_resolve_prompt,
                        session_id=task.get("session_id", ""),
                        model=model,
                        effort=effort,
                        timeout_seconds=1200,
                        cancel_ev=self._shutting_down,
                        proc_holder=pr_proc,
                        preserve_rebase=True,
                        early_done_check=lambda: is_rebase_cleanly_completed(
                            wt,
                            rb["target_ref"],
                            conflict_files=conflicts,
                        ),
                    )
                    if self._shutting_down.is_set():
                        self._record_shutdown_checkpoint(task_id)
                        return
                    if res_fix.text:
                        self.db.add_message(task_id, "assistant", res_fix.text, project_id=project["id"])
                    if not res_fix.ok:
                        if is_rebase_cleanly_completed(wt, rb["target_ref"], conflict_files=conflicts):
                            self.db.add_message(
                                task_id,
                                "system",
                                f"Conflict-resolution turn ended after `git rebase --continue` already completed cleanly onto `{rb['target_ref']}` — pushing updated PR branch.",
                                project_id=project["id"],
                            )
                        else:
                            abort_rebase(wt)
                            err = _format_friendly_conflict_error(
                                res_fix.error,
                                conflicts=conflicts,
                                recovery_attempts=conflict_recovery_attempts,
                            )
                            self.db.update_task(task_id, {"status": "ready", "error": err, "finished_at": utcnow()})
                            self.db.add_message(task_id, "system", err, project_id=project["id"])
                            return
                    elif is_rebase_in_progress(wt):
                        abort_rebase(wt)
                        err = _format_friendly_conflict_error(
                            "",
                            conflicts=conflicts,
                            recovery_attempts=conflict_recovery_attempts,
                        )
                        self.db.update_task(task_id, {"status": "ready", "error": err, "finished_at": utcnow()})
                        self.db.add_message(task_id, "system", err, project_id=project["id"])
                        return
                else:
                    abort_rebase(wt)
                    return

            # Push updated branch back to the open PR
            pr_res = create_pull_request(
                repo=repo,
                wt_dir=wt,
                branch=task["branch"],
                default_branch=project["default_branch"],
                title=task["title"],
                body=self._latest_public_summary(task_id),
            )
            if pr_res.get("ok"):
                head = commit_wip_if_dirty(wt, task["title"])
                self.db.update_task(task_id, {"head_commit": head, "status": "watching_ci", "error": ""})
                self.db.add_message(
                    task_id,
                    "system",
                    f"Rebased onto `{project['default_branch']}` and pushed `{head[:8]}` — waiting for CI.",
                    project_id=project["id"],
                )
        finally:
            with self._lock:
                self._ci_remediating.discard(task_id)

    def _merge_green_pr(self, task_id: str, project: dict[str, Any], pr_ref: str) -> None:
        try:
            merge_lock = self._merge_lock_for(project["id"])
            with merge_lock:
                task = self.db.get_task(task_id)
                if not task or task.get("status") != "watching_ci":
                    return
                repo = Path(project["path"])
                wt = Path(task["worktree_path"]) if task.get("worktree_path") else None
                cwd = wt if (wt and wt.is_dir()) else repo

                # Re-check right inside MergeQueue lock in case a sibling PR just merged
                recheck = inspect_pull_request(cwd, pr_ref)
                if not recheck.get("ok"):
                    return
                if recheck.get("state") == "MERGED":
                    sync_local_default_branch(repo, project["default_branch"])
                    self._finalize_shipped(task_id, project, task.get("head_commit", ""), run_deploy=True, via_pr=pr_ref)
                    return
                if recheck.get("merge_state") in ("BEHIND", "DIRTY") or recheck.get("checks_pending") or recheck.get("checks_failed"):
                    return

                self.db.update_task(task_id, {"status": "shipping", "error": ""})
                mres = merge_pull_request(cwd, pr_ref)
                if self._shutting_down.is_set():
                    self._record_shutdown_checkpoint(task_id)
                    return
                if not mres.get("ok"):
                    # Might have raced with another merge; return to watching_ci so next tick rebases cleanly
                    self.db.update_task(task_id, {"status": "watching_ci"})
                    self.db.add_message(
                        task_id,
                        "system",
                        f"Auto-merge deferred ({mres.get('error', 'retry next tick')}) — continuing to watch PR.",
                        project_id=project["id"],
                    )
                    return

                sync_local_default_branch(repo, project["default_branch"])
                self._finalize_shipped(task_id, project, task.get("head_commit", ""), run_deploy=True, via_pr=pr_ref)
        finally:
            with self._lock:
                self._ci_remediating.discard(task_id)

    def ship_task_sync(
        self,
        task_id: str,
        *,
        push: bool = True,
        run_deploy: bool = True,
        pr_body: str = "",
    ) -> dict[str, Any]:
        """Serialize per-project landing via MergeQueue, with AI conflict resolution and protected-branch PR fallback."""
        if self._shutting_down.is_set():
            self._record_shutdown_checkpoint(task_id)
            return {"ok": False, "interrupted": True, "error": "Paused for system update"}
        task = self.db.get_task(task_id)
        if not task:
            return {"ok": False, "error": "Task not found"}
        project = self.db.get_project(task["project_id"])
        if not project:
            return {"ok": False, "error": "Project not found"}
        wt = Path(task["worktree_path"]) if task.get("worktree_path") else None
        if not wt or not wt.is_dir():
            return {"ok": False, "error": "Task has no active worktree to ship"}

        added_shipping = False
        created_cancel = False
        created_proc = False
        with self._lock:
            if task_id not in self._shipping_active:
                self._shipping_active.add(task_id)
                added_shipping = True
            ship_cancel = self._cancels.get(task_id)
            if ship_cancel is None:
                ship_cancel = threading.Event()
                self._cancels[task_id] = ship_cancel
                created_cancel = True
            ship_proc = self._procs.get(task_id)
            if ship_proc is None:
                ship_proc = {}
                self._procs[task_id] = ship_proc
                created_proc = True

        try:
            self.db.update_task(task_id, {"status": "shipping", "error": ""})
            repo = Path(project["path"])
            merge_lock = self._merge_lock_for(project["id"])

            with merge_lock:
                if self._shutting_down.is_set():
                    self._record_shutdown_checkpoint(task_id)
                    return {"ok": False, "interrupted": True, "error": "Paused for system update"}

                rb = start_rebase_onto_target(
                    repo=repo,
                    wt_dir=wt,
                    default_branch=project["default_branch"],
                    title=task["title"],
                )
                if self._shutting_down.is_set():
                    self._record_shutdown_checkpoint(task_id)
                    return {"ok": False, "interrupted": True, "error": "Paused for system update"}

                verify_cmd = (project.get("verify_cmd") or "").strip()
                had_conflicts = False
                if not rb["ok"]:
                    conflicts = rb.get("conflicts") or []
                    if conflicts:
                        had_conflicts = True
                        # Automatic AI-assisted conflict resolution inside the isolated worktree!
                        self.db.add_message(
                            task_id,
                            "system",
                            f"Rebase onto `{rb['target_ref']}` hit conflicts in {', '.join(conflicts)} — auto-resolving with agent...",
                            project_id=project["id"],
                        )
                        backend_id, model, effort = self._resolve_backend_model(project, task)
                        backend = self.backends.get(backend_id)
                        resolve_prompt = (
                            f"Another concurrent task merged onto `{rb['target_ref']}` while you worked, "
                            f"causing a git rebase conflict in: {', '.join(conflicts)}.\n\n"
                            "Keep this turn strictly focused and fast:\n"
                            "1. Inspect the conflict markers in those files and resolve them cleanly, preserving BOTH the newly merged changes AND your task's changes.\n"
                            "2. Ensure no conflict markers remain (`git diff --check`) and the working tree is clean.\n"
                            "3. Stage the resolved files (`git add <files>`) and complete the rebase (`GIT_EDITOR=true git rebase --continue`).\n"
                            "4. Do NOT run full test suites or slow builds during this conflict-resolution turn — "
                            "Swarm automatically runs post-rebase verification (`_verify_worktree_with_autofix`) right after the rebase finishes.\n"
                            "Keep your response concise."
                        )
                        res_fix, conflict_recovery_attempts = self._run_turn_with_recovery(
                            task_id=task_id,
                            project_id=project["id"],
                            backend=backend,
                            cwd=wt,
                            prompt=resolve_prompt,
                            session_id=task.get("session_id", ""),
                            model=model,
                            effort=effort,
                            timeout_seconds=1200,
                            cancel_ev=ship_cancel,
                            proc_holder=ship_proc,
                            preserve_rebase=True,
                            early_done_check=lambda: is_rebase_cleanly_completed(
                                wt,
                                rb["target_ref"],
                                conflict_files=conflicts,
                            ),
                        )
                        if self._shutting_down.is_set():
                            self._record_shutdown_checkpoint(task_id)
                            return {"ok": False, "interrupted": True, "error": "Paused for system update"}
                        if ship_cancel.is_set():
                            abort_rebase(wt)
                            return {"ok": False, "error": "Stopped by user"}
                        if res_fix.text:
                            self.db.add_message(task_id, "assistant", res_fix.text, project_id=project["id"])
                        if not res_fix.ok:
                            if is_rebase_cleanly_completed(wt, rb["target_ref"], conflict_files=conflicts):
                                self.db.add_message(
                                    task_id,
                                    "system",
                                    f"Conflict-resolution turn ended after `git rebase --continue` already completed cleanly onto `{rb['target_ref']}` — proceeding with post-rebase verification.",
                                    project_id=project["id"],
                                )
                            else:
                                abort_rebase(wt)
                                err = _format_friendly_conflict_error(
                                    res_fix.error,
                                    conflicts=conflicts,
                                    recovery_attempts=conflict_recovery_attempts,
                                )
                                self.db.update_task(task_id, {"status": "ready", "error": err})
                                self.db.add_message(task_id, "system", f"Ship paused: {err}", project_id=project["id"])
                                return {"ok": False, "error": err}
                        elif is_rebase_in_progress(wt):
                            abort_rebase(wt)
                            err = _format_friendly_conflict_error(
                                "",
                                conflicts=conflicts,
                                recovery_attempts=conflict_recovery_attempts,
                            )
                            self.db.update_task(task_id, {"status": "ready", "error": err})
                            self.db.add_message(task_id, "system", f"Ship paused: {err}", project_id=project["id"])
                            return {"ok": False, "error": err}
                    else:
                        abort_rebase(wt)
                        err = f"Rebase onto {rb['target_ref']} failed: {rb.get('error', '')}"
                        self.db.update_task(task_id, {"status": "ready", "error": err})
                        self.db.add_message(task_id, "system", f"Ship failed: {err}", project_id=project["id"])
                        return {"ok": False, "error": err}

                # Post-rebase verification guard: whenever rebase actually replayed commits onto a
                # newer target (even with zero git text conflicts), re-verify the integrated tree
                # and auto-fix semantic mismatches (e.g. sibling UI label or migration changes)
                # inside the isolated worktree BEFORE pushing to default_branch!
                if verify_cmd and (rb.get("rebased") or had_conflicts):
                    reverify_msg = (
                        f"Conflicts resolved on `{rb['target_ref']}` — verifying integrated changes before landing..."
                        if had_conflicts
                        else f"Rebased onto newer `{rb['target_ref']}` — re-verifying integrated changes before landing..."
                    )
                    self.db.add_message(task_id, "system", reverify_msg, project_id=project["id"])
                    ok_v, v_err, v_interrupted = self._verify_worktree_with_autofix(
                        task_id=task_id,
                        project=project,
                        task=task,
                        wt_dir=wt,
                        verify_cmd=verify_cmd,
                        cancel_ev=ship_cancel,
                        proc_holder=ship_proc,
                        label="verify-after-rebase",
                        max_fix_attempts=2,
                        context_note=(
                            f"Your branch was rebased onto the latest `{rb['target_ref']}` (another concurrent task landed while you worked). "
                            "A semantic integration mismatch was detected during post-rebase verification."
                        ),
                        update_task_status=False,
                    )
                    if v_interrupted:
                        if self._shutting_down.is_set():
                            return {"ok": False, "interrupted": True, "error": "Paused for system update"}
                        return {"ok": False, "error": v_err or "Stopped by user"}
                    if not ok_v:
                        self.db.update_task(task_id, {"status": "ready", "error": v_err})
                        return {"ok": False, "error": v_err}

                if self._shutting_down.is_set():
                    self._record_shutdown_checkpoint(task_id)
                    return {"ok": False, "interrupted": True, "error": "Paused for system update"}

                res = complete_merge_and_push(
                    repo=repo,
                    wt_dir=wt,
                    branch=task["branch"],
                    default_branch=project["default_branch"],
                    target_ref=rb["target_ref"],
                    has_origin=rb["has_origin"],
                    push=push,
                )
                if self._shutting_down.is_set() and not res.get("ok"):
                    self._record_shutdown_checkpoint(task_id)
                    return {"ok": False, "interrupted": True, "error": "Paused for system update"}

                if not res.get("ok"):
                    if res.get("protected"):
                        # Branch is protected on GitHub: seamlessly hand off to autonomous PR -> CI -> Auto-Merge!
                        self.db.add_message(
                            task_id,
                            "system",
                            f"`{project['default_branch']}` is branch-protected on GitHub — automatically switching to PR → CI → Auto-Merge.",
                            project_id=project["id"],
                        )
                        return self._enter_auto_pr_mode(task_id, pr_body=pr_body)
                    self.db.update_task(task_id, {"status": "ready", "error": res.get("error", "Merge failed")})
                    self.db.add_message(task_id, "system", f"Ship failed: {res.get('error')}", project_id=project["id"])
                    return res

            return self._finalize_shipped(task_id, project, res["head"], run_deploy=run_deploy)
        finally:
            with self._lock:
                if added_shipping:
                    self._shipping_active.discard(task_id)
                if created_cancel:
                    self._cancels.pop(task_id, None)
                if created_proc:
                    self._procs.pop(task_id, None)

    def open_pr_sync(self, task_id: str) -> dict[str, Any]:
        task = self.db.get_task(task_id)
        if not task:
            return {"ok": False, "error": "Task not found"}
        project = self.db.get_project(task["project_id"])
        if not project:
            return {"ok": False, "error": "Project not found"}
        wt = Path(task["worktree_path"]) if task.get("worktree_path") else None
        if not wt or not wt.is_dir():
            return {"ok": False, "error": "Task has no active worktree"}
        body_text = self._latest_public_summary(task_id) or redact_secrets(task.get("plan_text") or "")
        res = create_pull_request(
            repo=Path(project["path"]),
            wt_dir=wt,
            branch=task["branch"],
            default_branch=project["default_branch"],
            title=task["title"],
            body=body_text,
        )
        if res.get("ok"):
            self.db.update_task(task_id, {"pr_url": res["pr_url"], "error": ""})
            self.db.add_message(task_id, "system", f"Pull request ready: {res['pr_url']}", project_id=project["id"])
        return res

    # --- Fast Read-Only Quick Ask (strictly isolated from tasks & worktrees) ---

    def stop_ask(self, thread_id: str) -> bool:
        with self._ask_lock:
            ev = self._ask_cancels.get(thread_id)
            holder = self._ask_procs.get(thread_id)
            if ev:
                ev.set()
            if holder and holder.get("proc") and holder["proc"].poll() is None:
                try:
                    os.killpg(holder["proc"].pid, 15)
                except Exception:
                    try:
                        holder["proc"].terminate()
                    except Exception:
                        pass
        thread = self.db.get_ask_thread(thread_id, include_messages=False)
        if thread and thread.get("status") == "running":
            self.db.update_ask_thread(thread_id, {"status": "stopped", "error": ""})
            return True
        return bool(ev)

    def start_ask(
        self,
        thread_id: str,
        question: str,
        *,
        is_follow_up: bool = False,
        effort: str = "",
    ) -> bool:
        """Run a read-only Quick Ask turn directly in project['path'] with live SSE streaming."""
        # If an earlier turn on the same thread is still active, stop it cleanly first.
        with self._ask_lock:
            already_active = thread_id in self._ask_active
        if already_active:
            self.stop_ask(thread_id)
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline:
                with self._ask_lock:
                    if thread_id not in self._ask_active:
                        break
                time.sleep(0.05)

        with self._ask_lock:
            if thread_id in self._ask_active:
                return False
            self._ask_active.add(thread_id)
            cancel_ev = threading.Event()
            proc_holder: dict[str, Any] = {}
            self._ask_cancels[thread_id] = cancel_ev
            self._ask_procs[thread_id] = proc_holder

        started_at = utcnow()
        self._ask_pool.submit(
            self._run_ask_safe,
            thread_id,
            question,
            is_follow_up,
            effort,
            started_at,
            cancel_ev,
            proc_holder,
        )
        return True

    def _run_ask_safe(
        self,
        thread_id: str,
        question: str,
        is_follow_up: bool,
        explicit_effort: str,
        started_at: str,
        cancel_ev: threading.Event,
        proc_holder: dict[str, Any],
    ) -> None:
        project_id = ""
        started_mono = time.monotonic()
        try:
            thread = self.db.get_ask_thread(thread_id, include_messages=True)
            if not thread:
                return
            project_id = thread["project_id"]
            project = self.db.get_project(project_id)
            if not project:
                self.db.update_ask_thread(thread_id, {"status": "error", "error": "Project not found"})
                self.db.emit(
                    "ask.done",
                    {
                        "thread_id": thread_id,
                        "status": "error",
                        "error": "Project not found",
                        "message": None,
                        "started_at": started_at,
                        "duration_seconds": round(max(0.0, time.monotonic() - started_mono), 2),
                    },
                    project_id=project_id,
                    persist=False,
                )
                return

            repo = Path(project["path"])
            cwd = repo if repo.is_dir() else self.data_dir
            backend_id = thread.get("backend") or project.get("default_backend") or self.db.get_setting("default_backend", "agy")
            model = thread.get("model") or project.get("default_model") or self.db.get_setting("default_model", "")
            # Default to fast "low" effort for Quick Ask unless caller explicitly requested a higher effort.
            clean_explicit = (explicit_effort or "").strip().lower()
            effort = clean_explicit if clean_explicit in _VALID_ASK_EFFORTS else "low"
            backend = self.backends.get(backend_id)

            existing_sid = str(thread.get("session_id") or "")
            msgs = list(thread.get("messages") or [])
            # Prior turns (everything before the latest user message we just inserted)
            prior_msgs = msgs[:-1] if (is_follow_up and msgs and msgs[-1].get("role") == "user") else []
            prompt = _build_ask_prompt(
                project,
                question,
                prior_messages=prior_msgs if not existing_sid else None,
                has_session=bool(is_follow_up and existing_sid),
            )

            recorded_tools: list[dict[str, Any]] = []
            pending_tool_idx: dict[str, int] = {}
            current_phase = "searching"

            def _emit_status(phase: str, status: str = "running") -> None:
                self.db.emit(
                    "ask.status",
                    {
                        "thread_id": thread_id,
                        "status": status,
                        "phase": phase,
                        "started_at": started_at,
                    },
                    project_id=project_id,
                    persist=False,
                )

            # Emit immediate initial status so the UI shows live progress with zero dead silence.
            _emit_status(current_phase)

            def _on_ask_event(ev: dict[str, Any]) -> None:
                nonlocal current_phase
                etype = ev.get("type")
                if etype == "init":
                    sid = ev.get("session_id")
                    if sid:
                        self.db.update_ask_thread(thread_id, {"session_id": sid})
                elif etype == "text_delta":
                    delta = str(ev.get("delta") or "")
                    if delta:
                        if current_phase != "answering":
                            current_phase = "answering"
                            _emit_status("answering")
                        self.db.emit(
                            "ask.delta",
                            {
                                "thread_id": thread_id,
                                "delta": delta,
                                "state": ev.get("state", ""),
                                "started_at": started_at,
                            },
                            project_id=project_id,
                            persist=False,
                        )
                elif etype == "tool":
                    name = str(ev.get("name") or "tool")
                    state = str(ev.get("state") or "ACTIVE")
                    clean_params = _sanitize_ask_tool_params(ev.get("parameters"))
                    phase = _classify_ask_phase(name, clean_params)
                    dur = ev.get("duration_seconds")
                    safe_out = redact_secrets(str(ev.get("output") or "")[:1000])
                    if phase != current_phase:
                        current_phase = phase
                        _emit_status(phase)

                    sig = f"{name}:{json.dumps(clean_params, sort_keys=True)}"
                    if state == "DONE":
                        idx = pending_tool_idx.pop(sig, None)
                        entry = {
                            "name": name,
                            "parameters": clean_params,
                            "phase": phase,
                            "duration_seconds": dur,
                        }
                        if idx is not None and 0 <= idx < len(recorded_tools):
                            recorded_tools[idx] = entry
                        else:
                            recorded_tools.append(entry)
                    else:
                        if sig not in pending_tool_idx:
                            pending_tool_idx[sig] = len(recorded_tools)
                            recorded_tools.append(
                                {
                                    "name": name,
                                    "parameters": clean_params,
                                    "phase": phase,
                                    "duration_seconds": dur,
                                }
                            )

                    self.db.emit(
                        "ask.tool",
                        {
                            "thread_id": thread_id,
                            "name": name,
                            "state": state,
                            "phase": phase,
                            "parameters": clean_params,
                            "output": safe_out,
                            "duration_seconds": dur,
                            "started_at": started_at,
                        },
                        project_id=project_id,
                        persist=False,
                    )

            def _invoke_ask(turn_prompt: str, sid: str) -> TurnResult:
                return backend.run_turn(
                    cwd=cwd,
                    prompt=turn_prompt,
                    session_id=sid,
                    model=model,
                    effort=effort,
                    read_only=True,
                    timeout_seconds=ASK_TIMEOUT_SECONDS,
                    idle_timeout_seconds=ASK_IDLE_TIMEOUT_SECONDS,
                    tool_idle_timeout_seconds=ASK_TOOL_IDLE_TIMEOUT_SECONDS,
                    on_event=_on_ask_event,
                    cancel_event=cancel_ev,
                    proc_holder=proc_holder,
                )

            res = _invoke_ask(prompt, existing_sid)
            recovery_attempts = 0

            if res.session_id and self.db.get_ask_thread(thread_id, include_messages=False):
                self.db.update_ask_thread(thread_id, {"session_id": res.session_id})

            if (
                not self._shutting_down.is_set()
                and not cancel_ev.is_set()
                and not res.ok
                and (
                    _is_transient_backend_error(res.error)
                    or (bool(existing_sid) and _is_session_error(res.error))
                )
            ):
                if not (self._recovery_backoff_seconds > 0 and cancel_ev.wait(self._recovery_backoff_seconds)):
                    if (
                        not self._shutting_down.is_set()
                        and not cancel_ev.is_set()
                        and self.db.get_ask_thread(thread_id, include_messages=False)
                    ):
                        recovery_attempts = 1
                        pending_tool_idx.clear()
                        current_phase = "searching"
                        _emit_status("searching")

                        if existing_sid and _is_session_error(res.error):
                            resume_sid = ""
                            retry_prompt = _build_ask_prompt(
                                project,
                                question,
                                prior_messages=prior_msgs,
                                has_session=False,
                            )
                        else:
                            latest_thread = self.db.get_ask_thread(thread_id, include_messages=False)
                            resume_sid = (
                                res.session_id
                                or (latest_thread.get("session_id") if latest_thread else "")
                                or existing_sid
                                or ""
                            ).strip()
                            retry_prompt = (
                                "Your previous Quick Ask turn was interrupted by a transient connection issue before finishing. "
                                "Pick up where you left off and finish answering the user's question directly and concisely "
                                "(read-only — NEVER edit files or git state):\n\n"
                                f"{question.strip()}"
                                if resume_sid
                                else _build_ask_prompt(
                                    project,
                                    question,
                                    prior_messages=prior_msgs,
                                    has_session=False,
                                )
                            )
                        res = _invoke_ask(retry_prompt, resume_sid)

            if self._shutting_down.is_set():
                return

            if not self.db.get_ask_thread(thread_id, include_messages=False):
                # Thread was deleted while running
                return

            if res.session_id:
                self.db.update_ask_thread(thread_id, {"session_id": res.session_id})

            duration_seconds = round(max(0.0, time.monotonic() - started_mono), 2)

            if cancel_ev.is_set():
                self.db.update_ask_thread(thread_id, {"status": "stopped", "error": ""})
                updated = self.db.get_ask_thread(thread_id, include_messages=True)
                self.db.emit(
                    "ask.done",
                    {
                        "thread_id": thread_id,
                        "status": "stopped",
                        "error": "",
                        "message": None,
                        "thread": updated,
                        "started_at": started_at,
                        "duration_seconds": duration_seconds,
                    },
                    project_id=project_id,
                    persist=False,
                )
                return

            if res.ok:
                answer = redact_secrets((res.text or "").strip()) or "No answer returned."
                msg = self.db.add_ask_message(
                    thread_id,
                    "assistant",
                    answer,
                    tools=recorded_tools,
                    duration_seconds=duration_seconds,
                )
                self.db.update_ask_thread(thread_id, {"status": "done", "error": ""})
                updated = self.db.get_ask_thread(thread_id, include_messages=True)
                self.db.emit(
                    "ask.done",
                    {
                        "thread_id": thread_id,
                        "status": "done",
                        "error": "",
                        "message": msg,
                        "thread": updated,
                        "started_at": started_at,
                        "duration_seconds": duration_seconds,
                    },
                    project_id=project_id,
                    persist=False,
                )
            else:
                err = _format_friendly_ask_error(
                    res.error or f"Backend `{backend_id}` failed",
                    recovery_attempts=recovery_attempts,
                )
                self.db.update_ask_thread(thread_id, {"status": "error", "error": err})
                updated = self.db.get_ask_thread(thread_id, include_messages=True)
                self.db.emit(
                    "ask.done",
                    {
                        "thread_id": thread_id,
                        "status": "error",
                        "error": err,
                        "message": None,
                        "thread": updated,
                        "started_at": started_at,
                        "duration_seconds": duration_seconds,
                    },
                    project_id=project_id,
                    persist=False,
                )
        except Exception as exc:
            if self._shutting_down.is_set():
                return
            err = _format_friendly_ask_error(str(exc))
            if self.db.get_ask_thread(thread_id, include_messages=False):
                self.db.update_ask_thread(thread_id, {"status": "error", "error": err})
            self.db.emit(
                "ask.done",
                {
                    "thread_id": thread_id,
                    "status": "error",
                    "error": err,
                    "message": None,
                    "started_at": started_at,
                    "duration_seconds": round(max(0.0, time.monotonic() - started_mono), 2),
                },
                project_id=project_id,
                persist=False,
            )
        finally:
            with self._ask_lock:
                self._ask_active.discard(thread_id)
                self._ask_cancels.pop(thread_id, None)
                self._ask_procs.pop(thread_id, None)
