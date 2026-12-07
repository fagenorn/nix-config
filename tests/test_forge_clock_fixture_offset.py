"""The stubbed world's forge clock (`forge_clock_at`): an instant with a non-UTC offset is answered as UTC."""
import contextlib
import importlib.util
import io
import unittest
from pathlib import Path

TIER = "fast"

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "engine-stubbed-run" / "gh_pulls.py"


def load():
    spec = importlib.util.spec_from_file_location("stubbed_gh_pulls", FIXTURE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def answer(clock_at: str) -> str:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        handled = load().handle({"slug": "octo/widgets", "clock": True, "clock_at": clock_at},
                                ["api", "--include", "rate_limit"])
    assert handled
    return out.getvalue()


class ForgeClockTest(unittest.TestCase):
    def test_an_instant_with_an_offset_is_answered_as_gmt(self):
        self.assertIn("date: Fri, 06 Nov 2026 10:00:00 GMT\n", answer("2026-11-06T11:00:00+01:00"))

    def test_a_z_instant_is_answered_as_gmt(self):
        self.assertIn("date: Fri, 06 Nov 2026 10:00:00 GMT\n", answer("2026-11-06T10:00:00Z"))


if __name__ == "__main__":
    unittest.main()
