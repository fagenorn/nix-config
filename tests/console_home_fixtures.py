"""The fixture views Home's browser tests load (issue 2801): each is `derive_view` over fixture sprints, never a hand-written
view, so the page reads what the console derives. Each fixture is added by the first test that draws it.

`HOME_PAGE_TEXT` is the page the service serves at `/`: `page.html` with its layout meta set to home and the token slot filled,
which a test serves from a route-fulfilled `http://console.test/` (the page the browser tier loads without a service).
"""
import dataclasses

from agent_tools.console import service
from agent_tools.console.sprints import Manager
from agent_tools.console.view import ReadState, derive_view

from .test_console_view import MIN, R, T0, reported, session, started, state

HOME_PAGE_TEXT = service.HOME_PAGE.replace(b"__CONSOLE_TOKEN__", b"test-token").decode("utf-8")
NOW = R + 10 * MIN  # under ADR-console-042's fifteen minutes, so every sprint below moved a moment ago
READ = ReadState(True, "2026-11-12T10:19:00.000000+00:00")
# Three projects with work, each held by one sprint whose manager moved a moment ago: (project id, folder name, sprint id).
HEALTHY = (("p00", "nix-config", "a" * 16), ("p01", "jarbird", "b" * 16), ("p02", "nodo", "c" * 16))


def healthy_project(project_id: str, folder: str, sprint_id: str, seq: int):
    """The project state, its running sprint and its idle manager session."""
    name = f"{project_id} sprint {sprint_id}"
    running = reported(dataclasses.replace(
        started(sprint_id), project_id=project_id, manager=Manager("started", T0, "work", name)), R)
    project = dataclasses.replace(state(project_id, seq, work=1), root=f"/srv/{folder}")
    return project, running, session(f"s{seq}", "idle", repo=f"/srv/{folder}", seq=seq, name=name)


def home_caught_up() -> dict:
    """Three healthy projects: no card is open and every one reads On track."""
    made = [healthy_project(*each, seq) for seq, each in enumerate(HEALTHY, 1)]
    return derive_view([project for project, _, _ in made], sprints={s.sprint_id: s for _, s, _ in made}, now_ms=NOW,
                       sessions=[session for _, _, session in made], health={p: READ for p, _, _ in HEALTHY})


FIXTURES = {"home-caught-up": home_caught_up}
