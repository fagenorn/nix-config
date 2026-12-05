"""The opened sprint row's report links keep a 24 px target, and the picture run judges them (#1794).

`row_open_misses` is the pure judge over the page reading `ROW_OPEN_LINKS` takes in the picture run's `desk-row-open`
shot: every report issue link, titled or not, is drawn and at least 24 by 24 px. The browser half is that picture run.
"""
import copy
import unittest

from .console_screenshot_desk_rows import row_open_misses

TIER = "fast"

GOOD = {"links": [{"width": 30, "height": 24} for _ in range(5)], "probe": {"width": 26, "height": 24}}


def changed(**changes) -> dict:
    return {**copy.deepcopy(GOOD), **changes}


def one_small_link() -> list[dict]:
    links = copy.deepcopy(GOOD["links"])
    links[2] = {"width": 18, "height": 16}
    return links


class RowOpenMissesTest(unittest.TestCase):
    def test_a_whole_opened_row_has_no_miss(self) -> None:
        self.assertEqual(row_open_misses(GOOD), ())

    def test_each_broken_rule_of_the_opened_row_is_named(self) -> None:
        for name, reading, phrase in (
            ("links-missing", changed(links=GOOD["links"][:4]), "4 report links shown, not 5"),
            ("links-none", changed(links=[]), "0 report links shown, not 5"),
            ("link-small", changed(links=one_small_link()), "report link 18x16 px"),
            ("probe-small", changed(probe={"width": 20, "height": 16}), "untitled report link 20x16 px"),
            ("probe-absent", changed(probe=None), "no report group for an untitled link"),
        ):
            with self.subTest(name):
                self.assertEqual(len([miss for miss in row_open_misses(reading) if phrase in miss]), 1)


if __name__ == "__main__":
    unittest.main()
