"""The word a round's loose edits are saved under, per ending (issue 2687, ADR-delivery-032)."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery import cut_save, engine_ledger

TIER = "fast"  # a pure function of four values; a temporary git repository and a one-file ledger


class CutSaveEndingTest(unittest.TestCase):
    def test_every_ending_but_done_names_its_own_word_and_done_names_none(self):
        cases = [
            (("quota-wait", None, False, False), "quota-wait"),
            (("tool-denied", None, False, False), "tool-denied"),
            ((None, "spend", True, False), "spend"),  # the bound wins over no reply
            ((None, "wall-time", False, True), "wall-time"),
            ((None, None, True, False), "no-reply"),
            ((None, None, False, False), "error-exit"),
            ((None, None, False, True), None),
        ]
        for given, word in cases:
            with self.subTest(given=given):
                self.assertEqual(cut_save.ending(*given), word)

    def test_loose_edits_are_saved_only_when_a_session_began_in_the_visit(self):
        step = {"mutates": True}
        with tempfile.TemporaryDirectory() as scratch:
            run, tree = Path(scratch, "run"), Path(scratch, "tree")
            run.mkdir()
            tree.mkdir()
            for args in (["init", "-q"], ["config", "user.email", "t@example.com"], ["config", "user.name", "T"],
                         ["config", "commit.gpgsign", "false"], ["commit", "-q", "--allow-empty", "-m", "base"]):
                subprocess.run(["git", "-C", str(tree), *args], check=True)
            (tree / "loose.txt").write_text("loose\n", encoding="utf-8")
            (run / "events.jsonl").touch()
            for step_id, visit in (("build", 2), ("review", 1)):  # not the visit asked about
                engine_ledger.append_event(run, {"event": "process_started", "at": "2026-01-01T00:00:00Z", "step": step_id,
                                                 "visit": visit, "pid": 7, "started": "2026-01-01T00:00:00Z"})

            before = cut_save.record(step, lambda: str(tree), ("build", 1, "stopped-by-request", run), RuntimeError)
            self.assertEqual(before, {})
            self.assertTrue((tree / "loose.txt").exists())
            self.assertEqual(subprocess.run(["git", "-C", str(tree), "log", "--format=%s"], capture_output=True,
                                            text=True, check=True).stdout.split(), ["base"])

            engine_ledger.append_event(run, {"event": "process_started", "at": "2026-01-01T00:00:00Z", "step": "build",
                                             "visit": 1, "pid": 8, "started": "2026-01-01T00:00:00Z"})
            after = cut_save.record(step, lambda: str(tree), ("build", 1, "stopped-by-request", run), RuntimeError)
            subject = subprocess.run(["git", "-C", str(tree), "log", "-1", "--format=%s"], capture_output=True,
                                     text=True, check=True).stdout.strip()
            self.assertEqual(list(after), ["saved"])
            self.assertEqual(subject, f"unfinished: build visit 1 cut at stopped-by-request (run {run.name})")


if __name__ == "__main__":
    unittest.main()
