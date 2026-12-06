"""A Coming up decision keeps the focus on the option the owner chose, and the picture run judges it (#2260).

`coming_up_focus_misses` is the pure judge over the reading the picture run's `coming-up` shot takes of
`document.activeElement` after it clicks the second option of a Coming up decision and the page redraws: the key of the
Coming up row holding the focus, the focused control's index among that row's controls and its text, or None when the
focus is in no Coming up row. The browser half is that picture run.
"""
import unittest

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .console_screenshot_coming_up import (CHOSEN_INDEX, CHOSEN_ROW_KEY, CHOSEN_TEXT,
                                           coming_up_focus_misses)

TIER = "fast"

ON_THE_CHOSEN = {"key": CHOSEN_ROW_KEY, "index": CHOSEN_INDEX, "text": CHOSEN_TEXT}


OTHER_ROW = "coming:owner/web#owner/web#99/1"


class ComingUpFocusMissesTest(unittest.TestCase):
    def test_focus_put_back_on_the_first_option_after_the_second_was_chosen_is_a_miss(self) -> None:
        self.assertEqual(CHOSEN_TEXT, "8080")
        (miss,) = coming_up_focus_misses({"key": CHOSEN_ROW_KEY, "index": 0, "text": "80"})
        self.assertIn("8080", miss)
        self.assertEqual(coming_up_focus_misses(ON_THE_CHOSEN), ())

    def test_focus_on_another_text_another_row_or_no_row_is_one_miss_naming_the_chosen_option(self) -> None:
        for reading in ({**ON_THE_CHOSEN, "text": "80"}, {**ON_THE_CHOSEN, "key": OTHER_ROW}, None):
            with self.subTest(reading=reading):
                (miss,) = coming_up_focus_misses(reading)
                self.assertIn("8080", miss)


if __name__ == "__main__":
    unittest.main()
