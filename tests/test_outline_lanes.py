"""Tests for splitting an outline's slices into lanes (`agent_tools.delivery.outline_lanes`)."""

from __future__ import annotations

import json
import unittest

from agent_tools.delivery import engine_reply, outline_lanes

from tests.engine_procedure_copies import PROCEDURES

TIER = "fast"


def slice_of(n, files, depends=None):
    item = {"n": n, "change": f"c{n}", "files": files, "test": f"t{n}", "assertion": f"a{n}", "carries": ""}
    if depends is not None:
        item["depends"] = depends
    return item


def shape_1996(*, depends=True):
    """Slices 2 and 3 share a file, slice 5 needs 4, and slices 1 and 6 stand alone."""
    return [slice_of(1, ["one.py"], []),
            slice_of(2, ["two.py", "shared.py"], []),
            slice_of(3, ["three.py", "shared.py"], []),
            slice_of(4, ["four.py"], []),
            slice_of(5, ["five.py"], [4] if depends else []),
            slice_of(6, ["six.py"], [])]


def numbers(lanes):
    return [[item["n"] for item in lane] for lane in lanes]


class OutlineLanesTest(unittest.TestCase):
    def test_slices_sharing_a_file_or_a_dependency_share_a_lane_and_the_rest_each_get_their_own(self):
        self.assertEqual(numbers(outline_lanes.lanes(shape_1996())), [[1], [2, 3], [4, 5], [6]])

        without = [{key: value for key, value in item.items() if key != "depends"} for item in shape_1996()]
        self.assertEqual(numbers(outline_lanes.lanes(without)), [[1], [2, 3], [4], [5], [6]])

        unknown = shape_1996()
        unknown[2]["depends"] = [9]
        self.assertEqual(numbers(outline_lanes.lanes(unknown)), [[1, 2, 3, 4, 5, 6]])

    def test_a_dependency_links_the_slices_in_either_direction_and_transitively(self):
        slices = [slice_of(1, ["a.py"], []), slice_of(2, ["b.py"], [3]), slice_of(3, ["c.py"], []),
                  slice_of(4, ["d.py"], [1]), slice_of(5, ["e.py"], [3])]
        self.assertEqual(numbers(outline_lanes.lanes(slices)), [[1, 4], [2, 3, 5]])

    def test_a_self_reference_adds_no_link(self):
        slices = [slice_of(1, ["a.py"], [1]), slice_of(2, ["b.py"], [])]
        self.assertEqual(numbers(outline_lanes.lanes(slices)), [[1], [2]])

    def test_lanes_keep_slice_order_whatever_the_order_of_the_given_slices(self):
        shuffled = list(reversed(shape_1996()))
        self.assertEqual(numbers(outline_lanes.lanes(shuffled)), [[1], [2, 3], [4, 5], [6]])


class OutlineDependsMemberTest(unittest.TestCase):
    def setUp(self):
        self.schema = json.loads((PROCEDURES / "outline.reply.json").read_text("utf-8"))
        self.outline = {"status": "planned", "approach": "a", "rejected": "r", "slices": shape_1996(depends=False),
                        "criteria": [{"id": "AC1", "text": "t", "kind": "code", "slice": 1}],
                        "risks": [], "questions": [], "obsolete_facts": ""}

    def test_depends_is_an_optional_array_of_integers(self):
        slice_schema = self.schema["properties"]["slices"]["items"]
        self.assertEqual(slice_schema["properties"]["depends"], {"type": "array", "items": {"type": "integer"}})
        self.assertNotIn("depends", slice_schema["required"])

    def test_an_outline_reply_with_and_without_depends_validates(self):
        without = json.loads(json.dumps(self.outline))
        for item in without["slices"]:
            del item["depends"]
        self.assertIsNone(engine_reply.reply_problem(self.schema, without))
        self.assertIsNone(engine_reply.reply_problem(self.schema, self.outline))


if __name__ == "__main__":
    unittest.main()
