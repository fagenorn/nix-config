"""Prompt builders, structured output schemas, control-block parsers, and error translators."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from .db import Database
from .git_ops import redact_secrets


CLARIFY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "clear": {"type": "boolean"},
        "needs_plan_approval": {"type": "boolean"},
        "title": {"type": "string"},
        "plan_summary": {"type": "string"},
        "plan": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "summary": {"type": "string"},
                "steps": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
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
                "additionalProperties": False,
                "properties": {
                    "title": {"type": "string"},
                    "prompt": {"type": "string"},
                    "depends_on": {
                        "type": "array",
                        "items": {"type": "integer"},
                    },
                },
                "required": ["title", "prompt", "depends_on"],
            },
        },
        "questions": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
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
    "additionalProperties": False,
    "properties": {
        "headline": {"type": "string"},
        "what_changed": {"type": "array", "items": {"type": "string"}},
        "why_it_matters": {"type": "string"},
        "status_note": {"type": "string"},
    },
    "required": ["headline", "what_changed", "why_it_matters", "status_note"],
}

_TECH_JARGON_RE = re.compile(
    r"(?i)(?:\b(?=[0-9a-f]{7,40}\b)(?=[0-9a-f]*[0-9])(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b|wb/[a-z0-9-]+|file://|/users/|worktree|origin/|(?-i:\bHEAD\b)|rebase|cherry-pick|devenv|commit\s+[0-9a-f]{4,40}\b)"
)


def _iter_fenced_control_blocks(text: str, tag: str) -> list[str]:
    """Return bodies of line-anchored fenced control blocks (` ```<tag> ... ``` `)."""
    if not text:
        return []
    pat = re.compile(
        rf"(?m)^[ \t]*```{re.escape(tag)}[ \t]*(?:\r?\n(.*?)^[ \t]*|[ \t]+(\{{[^\n]*\}})[ \t]*)```[ \t]*\r?$",
        re.DOTALL,
    )
    return [(m.group(1) if m.group(1) is not None else m.group(2) or "").strip() for m in pat.finditer(text)]


def _extract_raw_summary_block(text: str) -> dict[str, Any] | None:
    for block in reversed(_iter_fenced_control_blocks(text or "", "summary")):
        try:
            data = json.loads(block)
        except Exception:
            continue
        if isinstance(data, dict) and data.get("headline"):
            what = data.get("what_changed") or data.get("highlights") or []
            return {
                "headline": str(data["headline"]).strip(),
                "what_changed": [str(x).strip() for x in what if str(x).strip()][:4],
                "why_it_matters": str(data.get("why_it_matters") or "").strip(),
                "status_note": str(data.get("status_note") or data.get("verified") or "").strip(),
            }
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
        fb_lines = redact_secrets(str(fallback_summary)).strip().splitlines()
        if fb_lines:
            summary = fb_lines[0].lstrip("-*• ").strip()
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


def _sanitize_subtask_dag(subtasks: list[dict[str, Any]]) -> list[list[int]]:
    """Validate and sanitize 0-based `depends_on` indices across subtasks, dropping invalid/cyclic edges."""
    n = len(subtasks)
    deps: list[list[int]] = [[] for _ in range(n)]

    def _reaches(start: int, target: int) -> bool:
        stack = [start]
        seen: set[int] = set()
        while stack:
            cur = stack.pop()
            if cur == target:
                return True
            if cur in seen:
                continue
            seen.add(cur)
            stack.extend(deps[cur])
        return False

    for idx, sub in enumerate(subtasks):
        raw_deps = sub.get("depends_on") if isinstance(sub, dict) else None
        if not isinstance(raw_deps, list):
            continue
        for raw_d in raw_deps:
            if isinstance(raw_d, bool):
                continue
            try:
                d = int(raw_d)
            except (TypeError, ValueError):
                continue
            if d < 0 or d >= n or d == idx or d in deps[idx]:
                continue
            # Adding edge idx -> d creates a cycle iff d already reaches idx
            if _reaches(d, idx):
                continue
            deps[idx].append(d)
    return deps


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
            '4. The user requested Swarm mode: decompose into 2–5 cleanly separable `subtasks` '
            '(each with a crisp `title`, self-contained `prompt` covering distinct files/surfaces, and optional `depends_on`: array of 0-based prerequisite indices in `subtasks`) and set `scope: "swarm"`. '
            'Use `depends_on` whenever an integration, wiring, or QA/verification track depends on earlier authoring tracks (e.g. `"depends_on": [0, 1]`) so later waves start only after prerequisites ship. '
            'Avoid splitting tightly coupled repo invariants across parallel tracks — keep them in one track or order them with `depends_on`. '
            'Only use `scope: "single"` if the work truly cannot be split.'
        )
    else:
        swarm_rule = (
            '4. Adaptive Swarm Fan-Out: Set `scope: "single"` and `subtasks: []` for 80% of tasks (normal features, bugfixes, single pages, localized changes). '
            'ONLY set `scope: "swarm"` with 2–5 `subtasks` when the request is genuinely large and cleanly splits into distinct tracks '
            '(e.g. multiple separate pages, independent backend + frontend + docs tracks). '
            'Use optional `depends_on` (0-based indices of prerequisite subtasks in `subtasks`) whenever a wiring, integration, or QA track depends on earlier authoring tracks — '
            'never split tightly coupled repo invariants across parallel tracks without `depends_on`, and never split simple or medium tasks!'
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
        f"Prefer fast, targeted tests for the files you touched while iterating — Stage 3 automatically runs `{project['verify_cmd']}` after your turn. Run `{project['verify_cmd']}` once you are ready if needed to confirm everything passes."
        if project.get("verify_cmd")
        else "Prefer fast, targeted tests while iterating, and run relevant local build or test checks to verify your changes work cleanly."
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
    if (Path(project["path"]) / "docs" / "guides" / "learnings.md").is_file():
        std_refs.append("docs/guides/learnings.md")
    elif (Path(project["path"]) / "docs" / "learnings.md").is_file():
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
- Do not busy-poll long background commands (such as `manage_task`) in tight loops — wait cleanly for completion notifications or use generous intervals.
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
{{"headline": "One clear plain-English sentence describing what was accomplished.", "what_changed": ["Short plain-English bullet 1 (under 16 words)", "Short plain-English bullet 2 (under 16 words)"], "why_it_matters": "One short plain-English sentence explaining why this helps users or the team.", "status_note": "Short plain-English verification result (e.g. All automated build and test checks passed.)"}}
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
    safe_instructions = redact_secrets(instructions or "").strip()
    if safe_instructions:
        cleaned = _clean_title_candidate(safe_instructions)
        if cleaned:
            return _truncate_sprint_title(cleaned[:1].upper() + cleaned[1:])

    raw_source = str(thread.get("title") or "").strip()
    if not raw_source or raw_source.lower() == "quick ask":
        for msg in thread.get("messages") or []:
            if str(msg.get("role") or "").lower() == "user" and str(msg.get("content") or "").strip():
                raw_source = str(msg["content"]).strip()
                break

    safe_source = redact_secrets(raw_source).strip()
    cleaned = _clean_title_candidate(safe_source)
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
    generous safety ceiling) and explicitly frames the sprint for implementation.
    """
    clean_instructions = redact_secrets((instructions or "").strip()).strip()
    title = redact_secrets(derive_sprint_title_from_ask(thread, clean_instructions)).strip()

    messages = thread.get("messages") or []
    transcript_blocks: list[str] = []
    for msg in messages:
        content = redact_secrets(str(msg.get("content") or "")).strip()
        if not content:
            continue
        role = str(msg.get("role") or "user").strip().lower()
        speaker = "User" if role == "user" else "Assistant"
        transcript_blocks.append(f"### {speaker}\n{content}")

    if not transcript_blocks:
        fallback_topic = redact_secrets(str(thread.get("title") or "")).strip()
        if fallback_topic:
            transcript_blocks.append(f"### User\n{fallback_topic}")

    transcript = "\n\n".join(transcript_blocks).strip()
    if max_context_chars > 0 and len(transcript) > max_context_chars:
        notice = f"\n\n[... earlier middle context omitted to stay within the {max_context_chars:,}-character limit ...]\n\n"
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

    thread_title = redact_secrets(str(thread.get("title") or "")).strip()
    header = "## Completed Quick Ask Investigation"
    if thread_title:
        header += f"\nTopic: {thread_title}"
    if transcript:
        sections.append(f"{header}\n\n{transcript}")
    else:
        sections.append(header)

    return title, "\n\n".join(sections).strip()


def _extract_needs_input(text: str) -> list[dict[str, Any]]:
    for block in reversed(_iter_fenced_control_blocks(text or "", "needs_input")):
        try:
            data = json.loads(block)
        except Exception:
            continue
        if isinstance(data, dict):
            qs = data.get("questions") or []
            if isinstance(qs, list):
                valid = [q for q in qs if isinstance(q, dict) and q.get("question")]
                if valid:
                    return valid
    return []


def _extract_post_merge(text: str) -> str:
    for block in reversed(_iter_fenced_control_blocks(text or "", "post_merge")):
        try:
            data = json.loads(block)
        except Exception:
            continue
        if isinstance(data, dict):
            instr = str(data.get("instructions") or "").strip()
            if instr:
                return instr
    return ""


def _extract_learnings(text: str) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for block in _iter_fenced_control_blocks(text or "", "learning"):
        try:
            data = json.loads(block)
        except Exception:
            continue
        if not isinstance(data, dict):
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
    cleaned = re.sub(
        r"(?m)^[ \t]*```(?:needs_input|post_merge|learning|summary)[ \t]*(?:\r?\n.*?^[ \t]*|[ \t]+\{[^\n]*\}[ \t]*)```[ \t]*\r?$",
        "",
        text or "",
        flags=re.DOTALL,
    )
    return redact_secrets(cleaned).strip()


_AUTH_ERROR_RE = re.compile(
    r"(?i)(?:verification\s+required|not\s+authenticated|authentication\s+required|unauthorized|invalid\s+api\s+key|login\s+required|(?:http(?:/[0-9.]+)?\s+|status(?:\s+code)?[\s:=]+|error[\s:]+|code[\s:=]+|response[\s:]+)401\b|\b401\s+unauthorized\b)"
)
_RATE_LIMIT_RE = re.compile(
    r"(?i)(?:rate[\s-]*limit|too\s+many\s+requests|(?:http(?:/[0-9.]+)?\s+|status(?:\s+code)?[\s:=]+|error[\s:]+|code[\s:=]+|response[\s:]+)429\b|\b429\s+too\s+many\s+requests\b)"
)
_UNAVAILABLE_RE = re.compile(
    r"(?i)(?:temporarily\s+unavailable|service\s+unavailable|bad\s+gateway|gateway\s+time(?:-|\s*)out|(?:http(?:/[0-9.]+)?\s+|status(?:\s+code)?[\s:=]+|error[\s:]+|code[\s:=]+|response[\s:]+)(?:502|503|504)\b|\b502\s+bad\s+gateway\b|\b503\s+service\s+unavailable\b|\b504\s+gateway\s+time(?:-|\s*)out\b)"
)
_CONN_DROP_RE = re.compile(
    r"(?i)(?:reset\s+by\s+peer|connection\s+reset|econnreset|\bunexpected\s+eof\b|\bpremature\s+eof\b|stream\s+(?:closed|ended|interrupted|dropped|reset|error|aborted)|broken\s+stream)"
)
_SESSION_ERROR_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:session|conversation)\b.{0,40}\b(?:not\s+found|expired|invalid|missing|unknown|corrupt(?:ed)?|does\s+not\s+exist|closed|unavailable|gone)\b"
    r"|\b(?:invalid|unknown|expired|missing|corrupt(?:ed)?|stale|no\s+such)\s+(?:session|conversation|thread(?:\s+id)?)\b"
    r"|\bno\s+(?:recorded\s+)?(?:session|conversation|thread(?:\s+id)?|rollout)\s+found\b"
    r"|\b(?:cannot|can't|could\s+not|failed\s+to|unable\s+to)\s+find\s+(?:the\s+)?(?:session|conversation|thread(?:\s+id)?|rollout)\b"
    r"|\bthread(?:_id|\s+id)\b.{0,30}\b(?:not\s+found|expired|invalid|missing|unknown|does\s+not\s+exist)\b"
    r"|\bthread\s+[a-z0-9_-]{2,}\s+(?:not\s+found|expired|invalid|missing|unknown|does\s+not\s+exist)\b"
    r"|\b(?:cannot|can't|could\s+not|failed\s+to|unable\s+to)\s+resume\b"
    r"|\bresume\s+(?:failed|error)\b"
    r"|\b(?:session|conversation)\s+resume\b"
    r"|\bcorrupt(?:ed)?\s+(?:session|conversation|transcript|history|state)\b"
    r")"
)


def _is_auth_error(err: str) -> bool:
    return bool(_AUTH_ERROR_RE.search(err or ""))


def _is_transient_backend_error(err: str) -> bool:
    text = err or ""
    if _is_auth_error(text):
        return False
    low = text.lower()
    if any(k in low for k in ("stalled", "interrupted", "timed out")):
        return True
    return bool(
        _RATE_LIMIT_RE.search(text)
        or _UNAVAILABLE_RE.search(text)
        or _CONN_DROP_RE.search(text)
    )


def _is_session_error(err: str) -> bool:
    text = err or ""
    if _is_auth_error(text):
        return False
    return bool(_SESSION_ERROR_RE.search(text))


def _format_friendly_execution_error(error: str, *, recovery_attempts: int = 0) -> str:
    """Translate raw backend errors into clear plain English for the UI and activity log."""
    raw = redact_secrets(str(error or "")).strip()
    low = raw.lower()
    retry_suffix = (
        f" after {recovery_attempts} automatic recovery {'attempt' if recovery_attempts == 1 else 'attempts'}"
        if recovery_attempts > 0
        else ""
    )

    if _is_auth_error(raw):
        return "Your AI provider sign-in needs attention. Please reconnect in Settings and retry."
    if "stalled" in low:
        return f"The agent stopped responding (stalled with no activity){retry_suffix}. Please retry."
    if "timed out" in low:
        return f"The agent ran past its time limit{retry_suffix}. Please retry or split the task into smaller steps."
    if "interrupted" in low:
        return f"The agent connection was interrupted before the task could finish{retry_suffix}. Please retry."
    if _RATE_LIMIT_RE.search(raw):
        return f"The AI provider is temporarily rate-limiting requests{retry_suffix}. Please wait a moment and retry."
    if _UNAVAILABLE_RE.search(raw):
        return f"The AI provider is temporarily unavailable{retry_suffix}. Please try again shortly."
    if _CONN_DROP_RE.search(raw):
        return f"The connection to the AI provider dropped unexpectedly{retry_suffix}. Please retry."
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

    if _is_auth_error(raw):
        return "Your AI provider sign-in needs attention. Please reconnect in Settings and try again."
    if "stalled" in low:
        return f"Quick Ask stopped responding (stalled with no activity){retry_suffix}. Please try asking again."
    if "timed out" in low:
        return f"Quick Ask ran past its time limit{retry_suffix}. Please try again or narrow the question."
    if "interrupted" in low:
        return f"Quick Ask was interrupted before it could finish{retry_suffix}. Please try asking again."
    if _RATE_LIMIT_RE.search(raw):
        return f"The AI provider is temporarily rate-limiting requests{retry_suffix}. Please wait a moment and try again."
    if _UNAVAILABLE_RE.search(raw):
        return f"The AI provider is temporarily unavailable{retry_suffix}. Please try again shortly."
    if _CONN_DROP_RE.search(raw):
        return f"The connection to the AI provider dropped unexpectedly{retry_suffix}. Please try asking again."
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

    if _is_auth_error(raw):
        return "Your AI provider sign-in needs attention before merge conflicts can be resolved. Please reconnect in Settings and retry."
    if "stalled" in low:
        return f"Conflict resolution stopped responding (stalled with no activity){files_note}{retry_suffix}. Please retry shipping."
    if "timed out" in low:
        return f"Conflict resolution ran past its time limit{files_note}{retry_suffix}. Please retry shipping."
    if "interrupted" in low:
        return f"The agent connection was interrupted while resolving merge conflicts{files_note}{retry_suffix}. Please retry shipping."
    if _RATE_LIMIT_RE.search(raw):
        return f"The AI provider is temporarily rate-limiting requests while resolving merge conflicts{retry_suffix}. Please wait a moment and retry shipping."
    if _UNAVAILABLE_RE.search(raw):
        return f"The AI provider is temporarily unavailable while resolving merge conflicts{retry_suffix}. Please try shipping again shortly."
    if _CONN_DROP_RE.search(raw):
        return f"The connection to the AI provider dropped while resolving merge conflicts{retry_suffix}. Please retry shipping."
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
