"""Lint: a started service's view is read only after the drawn mark, never straight off `view_bytes` (#2594).

A `.view_bytes` read made right after a write or poll sees the view another thread's pass has not yet drawn. The picture
fixtures wait through `support.published_view(svc)`, which waits for the drawn mark (ADR-console-126), and never read the
attribute themselves; a `guest_view_bytes(` read in them follows such a wait too. Outside them, a service that is started without `settle_writes` (built straight from `ConsoleService(`
and `.start()`, through `support.service` with its own `rebuild_dispatch`, or by `start_service`) gets the same wait before
each read of its view: the pinned list below names those test functions.

Run: just agent-workflow-tests
"""
import ast
import unittest
from pathlib import Path

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures

TIER = "fast"

TESTS = Path(__file__).resolve().parent
WAITS = ("wait_drawn", "published_view")
# The test functions whose service is started without `settle_writes` and that read its view (the issue's list, #2594).
LISTED = {
    "test_console_host.py": ("test_the_shots_name_one_fixed_host",),  # `start_service`
    "test_console_issue_titles.py": ("test_the_live_several_console_names_each_running_sprints_work",),  # `start_service`
    "test_console_request_timing.py": ("test_a_service_hands_out_no_request_an_empty_view_while_its_first_pass_is_deferred",),
    # `support.service` returns as `start()` does, so a pass another thread carries can land between a snapshot and its compare
    "test_console_peer_service.py": ("unchanged",),
    "test_console_guest_actions.py": ("test_a_peer_neither_root_nor_the_owner_writes_nothing",),
}
# Files whose every test function is scanned, since each starts a service without `settle_writes`; a new test there is held
# to the same wait, not only the pinned ones.
SCANNED = ("test_console_host.py", "test_console_issue_titles.py", "test_console_request_timing.py",
           "test_console_issue_link_touch.py")
# A listed read that stays as it is, with the reason.
EXEMPT = {
    ("test_console_request_timing.py", "test_a_service_hands_out_no_request_an_empty_view_while_its_first_pass_is_deferred"):
        "it is about the seam's own pass timing: the deferred seam is to be handed no job, and a wait would ask it for one",
}
PICTURE_FIXTURE_PATTERNS = (
    "console_screenshot*.py",
    "test_console_screenshot*.py",
    "test_console_screenshots*.py",
    "test_console_*_shots.py",
)


def view_byte_reads(source: str) -> list[int]:
    """The line of every `.view_bytes` attribute read in `source`."""
    return sorted(node.lineno for node in ast.walk(ast.parse(source))
                  if isinstance(node, ast.Attribute) and node.attr == "view_bytes")


def _call_name(call: ast.Call):
    return getattr(call.func, "attr", getattr(call.func, "id", None))


def _unwaited(node: ast.FunctionDef, attrs: tuple[str, ...] = ("view_bytes",)) -> list[int]:
    """The line of each `.view_bytes` (or other `attrs`) read whose latest completed call before it is not a wait.

    A read straight after a wait is the drawn view; a call between them (a poll, a write, an action) may have marked a
    pass the wait did not cover, so the read needs a wait of its own after it.
    """
    calls = [call for call in ast.walk(node) if isinstance(call, ast.Call)]
    unwaited = []
    for read in ast.walk(node):
        if not (isinstance(read, ast.Attribute) and read.attr in attrs):
            continue
        before = [call for call in calls if (call.end_lineno, call.end_col_offset) <= (read.lineno, read.col_offset)]
        last = max(before, key=lambda call: (call.end_lineno, call.end_col_offset), default=None)
        if last is None or _call_name(last) not in WAITS:
            unwaited.append(read.lineno)
    return sorted(unwaited)


def unwaited_view_reads(source: str, function: str) -> list[int]:
    """The line of each `.view_bytes` read in `function` that no earlier `wait_drawn` or `published_view` call precedes."""
    (node,) = [n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.FunctionDef) and n.name == function]
    return _unwaited(node)


def _starts_unsettled(node: ast.FunctionDef) -> bool:
    """True when `node` starts its service with `start_service` or straight from `ConsoleService(` (no `settle_writes`)."""
    return any(isinstance(call, ast.Call) and getattr(call.func, "attr", getattr(call.func, "id", None))
               in ("start_service", "ConsoleService") for call in ast.walk(node))


def unwaited_in_file(source: str) -> dict[str, list[int]]:
    """The unwaited `.view_bytes` reads of each test function in `source` that starts its service unsettled."""
    return {f"{node.name}@{node.lineno}": lines for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.FunctionDef) and node.name.startswith("test_") and _starts_unsettled(node)
            and (lines := _unwaited(node))}


def unwaited_guest_reads(source: str) -> list[int]:
    """The line of each `guest_view_bytes` read in `source` whose latest completed call before it is not a wait."""
    return sorted({line for node in ast.walk(ast.parse(source)) if isinstance(node, ast.FunctionDef)
                   for line in _unwaited(node, ("guest_view_bytes",))})


def picture_fixture_modules() -> list[Path]:
    return sorted({path for pattern in PICTURE_FIXTURE_PATTERNS for path in TESTS.glob(pattern)})


class ViewReadLintTest(unittest.TestCase):
    def test_no_picture_fixture_reads_the_view_unwaited(self) -> None:
        """The scan flags a planted `json.loads(svc.view_bytes)` and finds none in the picture-fixture modules."""
        self.assertEqual(view_byte_reads("import json\ndef f(svc):\n    return json.loads(svc.view_bytes)\n"), [3])
        modules = picture_fixture_modules()
        self.assertIn(TESTS / "console_screenshot_console_faults.py", modules)
        self.assertIn(TESTS / "test_console_screenshots.py", modules)
        reads = {path.name: lines for path in modules if (lines := view_byte_reads(path.read_text(encoding="utf-8")))}
        self.assertEqual(reads, {}, "a picture fixture reads `.view_bytes` directly: read through `support.published_view(svc)`")

    def test_no_picture_fixture_reads_a_guest_view_unwaited(self) -> None:
        """The scan flags a `guest_view_bytes(` read no wait precedes and finds none in the picture-fixture modules."""
        planted = "def f(svc):\n    svc.poll_spend()\n    return svc.guest_view_bytes('login')\n"
        self.assertEqual(unwaited_guest_reads(planted), [3])
        waited = "def f(svc):\n    support.published_view(svc)\n    return json.loads(svc.guest_view_bytes('login'))\n"
        self.assertEqual(unwaited_guest_reads(waited), [])
        late = "def f(svc):\n    support.wait_drawn(svc)\n    svc.poll_spend()\n    return svc.guest_view_bytes('login')\n"
        self.assertEqual(unwaited_guest_reads(late), [4])  # a wait before the poll does not cover the read after it
        reads = {path.name: lines for path in picture_fixture_modules()
                 if (lines := unwaited_guest_reads(path.read_text(encoding="utf-8")))}
        self.assertEqual(reads, {}, "a picture fixture reads `guest_view_bytes(` unwaited: wait through `support.wait_drawn(svc)` first")

    def test_no_listed_test_reads_the_view_unwaited(self) -> None:
        """Each `.view_bytes` read in the pinned started-without-`settle_writes` tests follows a bounded wait, or is named."""
        planted = "def f(svc):\n    svc.poll_spend()\n    return svc.view_bytes\n"
        self.assertEqual(unwaited_view_reads(planted, "f"), [3])
        self.assertEqual(unwaited_view_reads(planted.replace("    return", "    support.wait_drawn(svc)\n    return"), "f"), [])
        late = "def f(svc):\n    support.wait_drawn(svc)\n    svc.poll_spend()\n    return svc.view_bytes\n"
        self.assertEqual(unwaited_view_reads(late, "f"), [4])  # a wait before the poll does not cover the read after it
        self.assertEqual(unwaited_view_reads(late.replace("    return", "    support.wait_drawn(svc)\n    return"), "f"), [])
        unwaited = {}
        for name, functions in LISTED.items():
            source = (TESTS / name).read_text(encoding="utf-8")
            for function in functions:
                if (lines := unwaited_view_reads(source, function)) and (name, function) not in EXEMPT:
                    unwaited[f"{name}::{function}"] = lines
        self.assertEqual(unwaited, {}, "a listed test reads `.view_bytes` unwaited: read through `support.published_view(svc)`")
        for name in SCANNED:  # every function of the files that start services unsettled, not only the pinned ones
            for function, lines in unwaited_in_file((TESTS / name).read_text(encoding="utf-8")).items():
                if (name, function.split("@")[0]) not in EXEMPT:
                    unwaited[f"{name}::{function}"] = lines
        planted = "def test_f(svc):\n    svc = shots.start_service(x)\n    svc.poll_spend()\n    return svc.view_bytes\n"
        self.assertEqual(unwaited_in_file(planted), {"test_f@1": [4]})  # a test the pinned list does not name is caught
        self.assertEqual(unwaited_in_file(planted.replace("start_service", "start")), {})
        self.assertEqual(unwaited, {}, "a test in a started-without-settle file reads `.view_bytes` unwaited")
        for key, reason in EXEMPT.items():
            self.assertIn(key[1], LISTED[key[0]])
            self.assertTrue(reason)


if __name__ == "__main__":
    unittest.main()
