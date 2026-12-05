"""The opened sprint row's report links keep a 24 px target and its stop controls sit apart from Tell, and the picture run judges both (#1794).

`row_open_misses` is the pure judge over the page reading the picture run's `desk-row-open` shot takes: every report issue
link, titled or not, is drawn and at least 24 by 24 px; after End the sprint opens and again while a stop is asked, the
stop controls sit at or below the row's last part before the End fold, with 12 px of clear space above its rule and none
beside Tell or within 24 px under it; a second tap on the report fold closes the row and hides Tell, a third opens it again.
The browser half is that picture run.
"""
import copy
import unittest
from typing import Callable

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .console_screenshot_desk_rows import row_open_misses

TIER = "fast"


def parts(stops: list[tuple[str, float, float]]) -> dict:
    return {"tell": {"top": 400, "bottom": 440}, "before": {"top": 900, "bottom": 924},
            "more": {"top": 940, "bottom": 1100},
            "stops": [{"cls": cls, "top": top, "bottom": bottom} for cls, top, bottom in stops]}


LAYOUT = {"links": [{"width": 30, "height": 24} for _ in range(5)], "probe": {"width": 26, "height": 24},
          "end": parts([("stop", 960, 990), ("withdraw", 1000, 1030)]),
          "asking": parts([("stop-ask", 960, 990), ("stop-confirm", 1000, 1030), ("stop-cancel", 1040, 1070),
                           ("withdraw", 1080, 1110)])}
SHUT = {"open": False, "tell_shown": False}
OPEN = {"open": True, "tell_shown": True}
GOOD = {**LAYOUT, "narrow": copy.deepcopy(LAYOUT), "shut": dict(SHUT), "reopened": dict(OPEN),
        "head_shut": dict(SHUT), "head_reopened": dict(OPEN)}


def changed(edit: Callable[[dict], None]) -> dict:
    reading = copy.deepcopy(GOOD)
    edit(reading)
    return reading


def one_small_link(reading: dict) -> None:
    reading["links"][2] = {"width": 18, "height": 16}


def drop(phase: str, cls: str) -> Callable[[dict], None]:
    return lambda reading: reading[phase].update(stops=[s for s in reading[phase]["stops"] if s["cls"] != cls])


def set_path(*path, value) -> Callable[[dict], None]:
    def edit(reading: dict) -> None:
        node = reading
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = value
    return edit


class RowOpenMissesTest(unittest.TestCase):
    def test_a_whole_opened_row_has_no_miss(self) -> None:
        self.assertEqual(row_open_misses(GOOD), ())

    def test_each_broken_rule_of_the_opened_row_is_named(self) -> None:
        for name, reading, phrase in (
            ("links-missing", changed(lambda r: r.update(links=r["links"][:4])), "4 report links shown, not 5"),
            ("links-none", changed(lambda r: r.update(links=[])), "0 report links shown, not 5"),
            ("link-small", changed(one_small_link), "report link 18x16 px"),
            ("probe-small", changed(lambda r: r.update(probe={"width": 20, "height": 16})), "untitled report link 20x16 px"),
            ("probe-absent", changed(lambda r: r.update(probe=None)), "no report group for an untitled link"),
            ("end-classes", changed(drop("end", "stop")), "end: stop controls are"),
            ("asking-classes", changed(drop("asking", "stop-cancel")), "asking: stop controls are"),
            ("no-clear-space", changed(set_path("end", "more", "top", value=928)), "end: only 4 px of clear space"),
            ("stop-above-tracker", changed(set_path("asking", "stops", 1, "top", value=914)),
             "asking: stop stop-confirm at 914"),
            ("stop-under-tell", changed(set_path("end", "stops", 0, "top", value=448)), "end: stop stop at 448-990 px is beside or under Tell"),
            ("stop-beside-tell", changed(set_path("end", "stops", 1, "top", value=410)),
             "end: stop withdraw at 410-1030 px is beside or under Tell"),
            ("part-missing", changed(set_path("asking", "before", value=None)), "asking: the row has no before part"),
            ("tap-stays-open", changed(set_path("shut", "open", value=True)), "second tap"),
            ("tap-tell-shown", changed(set_path("shut", "tell_shown", value=True)), "second tap"),
            ("reopen-closed", changed(set_path("reopened", "open", value=False)), "third tap on the report fold"),
            ("head-tap-stays-open", changed(set_path("head_shut", "open", value=True)),
             "second tap on the row's head"),
            ("head-tap-tell-shown", changed(set_path("head_shut", "tell_shown", value=True)),
             "second tap on the row's head"),
            ("head-reopen-closed", changed(set_path("head_reopened", "open", value=False)),
             "third tap on the row's head"),
            ("narrow-absent", changed(lambda r: r.pop("narrow")), "no reading at 390 px"),
            ("narrow-link-small", changed(set_path("narrow", "links", 2, value={"width": 18, "height": 16})),
             "at 390 px: report link 18x16 px"),
            ("narrow-stop-beside-tell", changed(set_path("narrow", "end", "stops", 1, "top", value=410)),
             "at 390 px: end: stop withdraw at 410-1030 px is beside or under Tell"),
            ("narrow-stop-under-tell", changed(set_path("narrow", "asking", "stops", 0, "top", value=448)),
             "at 390 px: asking: stop stop-ask at 448-990 px is beside or under Tell"),
        ):
            with self.subTest(name):
                self.assertEqual(len([miss for miss in row_open_misses(reading) if phrase in miss]), 1)

    def test_a_fault_only_at_390_px_fails_and_the_same_fault_at_the_shot_width_is_named_apart(self) -> None:
        phone = changed(set_path("narrow", "end", "stops", 1, "top", value=410))
        wide = changed(set_path("end", "stops", 1, "top", value=410))
        self.assertTrue(all(miss.startswith("at 390 px: ") for miss in row_open_misses(phone)))
        self.assertTrue(row_open_misses(phone))
        self.assertFalse(any(miss.startswith("at 390 px: ") for miss in row_open_misses(wide)))
        self.assertTrue(row_open_misses(wide))


if __name__ == "__main__":
    unittest.main()
