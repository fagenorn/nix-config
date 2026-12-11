"""Conformance notes each rule it starts to check in the doing log (issue 2642)."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import bound_doing, lint_time
from agent_tools.delivery.never_rise import Enforcer
from agent_tools.project_contract import conformance

TIER = "fast"


class ConformanceDoingTest(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.log = Path(scratch.name) / "doing.jsonl"
        self.log.touch()

    def test_each_rule_is_noted_as_the_member_before_it_runs(self):
        seen = []

        def find(rule):
            def read(snapshot):
                seen.append((rule, bound_doing.doing(self.log)[bound_doing.MEMBER]))
                return []
            return read

        enforcers = (Enforcer("FX1", find("FX1")), Enforcer("FX2", find("FX2")))
        with mock.patch.dict(os.environ, {bound_doing.ENV: str(self.log)}):
            stopwatch = conformance.rule_stopwatch(False)
            for enforcer in stopwatch.timed(enforcers):
                enforcer.find(None)
        self.assertEqual(seen, [("FX1", "FX1"), ("FX2", "FX2")])

    def test_nothing_is_noted_or_timed_when_the_log_is_unset_and_no_times_are_asked(self):
        with mock.patch.dict(os.environ, clear=False):
            os.environ.pop(bound_doing.ENV, None)
            self.assertIsNone(conformance.rule_stopwatch(False))
            self.assertIsInstance(conformance.rule_stopwatch(True), lint_time.Stopwatch)
        self.assertEqual(self.log.read_text(), "")


if __name__ == "__main__":
    unittest.main()
