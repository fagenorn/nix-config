"""The two forge reads `issue-setup read` makes: the issue and its comments, each an object (or a list of objects).

A seam of its own so a caller that only needs these reads (`engine batch`) does not import `issue_setup` and the closure
of modules it carries. It imports only `forge_api`; a payload of another shape raises `forge_api.ForgeError`."""

from __future__ import annotations

from agent_tools.system import forge_api


def issue(slug: str, number: int) -> dict:
    payload = forge_api.api_get(f"repos/{slug}/issues/{number}")
    if not isinstance(payload, dict):
        raise forge_api.ForgeError("payload_invalid", "issue is not an object")
    return payload


def comments(slug: str, number: int) -> list[dict]:
    payload = [c for page in forge_api.api_pages(f"repos/{slug}/issues/{number}/comments?per_page=100")
               for c in page]
    if not all(isinstance(c, dict) for c in payload):
        raise forge_api.ForgeError("payload_invalid", "comment is not an object")
    return payload
