"""Lint: the picture fixtures read the owner's view only through `support.published_view` (#2594).

A `.view_bytes` read made right after a write or poll sees the view another thread's pass has not yet drawn; the picture
fixtures wait through `support.published_view(svc)`, which waits for the drawn mark (ADR-console-126), and never read the
attribute themselves.

Run: just agent-workflow-tests
"""
import ast
import unittest
from pathlib import Path

TIER = "fast"

TESTS = Path(__file__).resolve().parent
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


if __name__ == "__main__":
    unittest.main()
