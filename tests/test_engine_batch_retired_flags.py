"""`engine batch` refuses the two retired options with one sentence that names the option (issue #2644)."""

from __future__ import annotations

import contextlib
import io
import unittest
from unittest import mock

from agent_tools.delivery import engine, engine_batch

TIER = "fast"  # engine.main parses the arguments and refuses before engine_batch.run is reached


class RetiredBatchFlagsTest(unittest.TestCase):
    def test_each_retired_flag_is_refused_with_a_sentence_naming_it(self) -> None:
        cases = (
            (["batch", "--unattended", "41"], "--unattended"),
            (["batch", "--label", "ready"], "--label"),
            (["batch", "--label=ready"], "--label"),
        )
        for argv, flag in cases:
            with self.subTest(argv=argv):
                out, err = io.StringIO(), io.StringIO()
                with mock.patch.object(engine_batch, "run", side_effect=AssertionError("run was reached")) as run, \
                        contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = engine.main(argv)
                self.assertEqual(code, 2)
                self.assertEqual(out.getvalue(), "")
                lines = err.getvalue().splitlines()
                self.assertEqual(len(lines), 1)
                self.assertIn(flag, lines[0])
                self.assertIn("retired", lines[0])
                run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
