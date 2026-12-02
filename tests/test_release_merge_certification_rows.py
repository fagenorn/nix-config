"""Rows d and e of the release merge certification (issue 1999, ADR-release-017), over a stubbed forge.

The certification itself is live-only (`tests/release_merge_certification.py` talks to its sandbox repository). These cases
stub every method that does, and read what the rows and `execute` do with the answers: the protection is put back to
`strict` when a row stops, and row e holds only while the base is still the tip it bound.
"""

from __future__ import annotations

import unittest
from unittest import mock

from tests import release_merge_certification as cert

TIER = "fast"  # nothing is run: every method that reaches GitHub is replaced

REFUSED = {"result": "rejected", "error_class": "precondition_failed", "reference": "protection_floor_unmet: strict"}


def certification() -> cert.Certification:
    run = cert.Certification.__new__(cert.Certification)
    run.rows, run.opened = [], []
    return run


class ProtectionRestoredTest(unittest.TestCase):
    def execute(self, failing: str) -> list[bool]:
        run = certification()
        puts: list[bool] = []
        stopped = cert.Stop("timed out")
        with mock.patch.multiple(run, create=True, login=mock.Mock(return_value="actor"), ensure_sandbox=mock.Mock(),
                                 setup=mock.Mock(), row_a=mock.Mock(return_value=True), row_b=mock.Mock(),
                                 row_c=mock.Mock(), close_open_prs=mock.Mock(),
                                 put_protection=mock.Mock(side_effect=puts.append),
                                 row_d=mock.Mock(side_effect=stopped if failing == "d" else None),
                                 row_e=mock.Mock(side_effect=stopped if failing == "e" else None)):
            run.execute()
        return puts

    def test_a_stop_in_row_d_or_row_e_still_puts_the_protection_back_to_strict(self):
        for failing in ("d", "e", "none"):
            with self.subTest(failing=failing):
                self.assertEqual(self.execute(failing), [False, True])


class RowEBaseTest(unittest.TestCase):
    def row_e(self, moved_to: str) -> dict:
        run = certification()
        after = {"state": "OPEN", "base_tip": moved_to, "merge_commit": None, "parents": None}
        with mock.patch.multiple(run, create=True, open_pr=mock.Mock(return_value=(7, "head", "bound")),
                                 wait_for_merge_state=mock.Mock(),
                                 invoke_in_clone=mock.Mock(return_value=(dict(REFUSED), [])),
                                 after_state=mock.Mock(return_value=after),
                                 main_tip=mock.Mock(return_value=moved_to)):
            run.row_e()
        return run.rows[0]

    def test_row_e_holds_while_main_is_still_the_tip_it_bound(self):
        self.assertEqual(self.row_e("bound")["verdict"], "passed")

    def test_a_base_that_moved_during_the_invoke_fails_row_e_even_when_both_later_reads_agree(self):
        self.assertEqual(self.row_e("moved")["verdict"], "failed")


if __name__ == "__main__":
    unittest.main()
