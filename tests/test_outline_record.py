"""Tests for reading an outline run's store (`agent_tools.delivery.outline_record`)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery import outline_record
from agent_tools.delivery.outline_record import RecordError

from .outline_runs import RunTree

TIER = "fast"

PLANNER = {"kind": "agent", "role": "planner", "reply": "outline.reply.json"}
STEPS = [
    {"id": "start", "kind": "call"},
    {"id": "plan-preflight", "kind": "command", "command": "issue-setup", "subcommand": "plan-preflight"},
    {"id": "outline", **PLANNER},
    {"id": "outline-fix", **PLANNER},
    {"id": "outline-revise", **PLANNER},
    {"id": "outline-note", "kind": "command", "command": "issue-setup", "subcommand": "outline-note"},
    {"id": "build", "kind": "call"},
]
SLICE_STEPS = [{"id": "slice", "kind": "command", "command": "issue-setup", "subcommand": "outline-slice"},
               {"id": "build", "kind": "command", "command": "issue-setup", "subcommand": "outline-slice"}]
TOGETHER_STEPS = [{"id": "read", "kind": "command", "command": "issue-setup", "subcommand": "outline-together"},
                  {"id": "build-all", "kind": "agent", "role": "implementer", "reply": "outline-together.reply.json"}]


def reply(second: str) -> dict:
    return {"approach": "Do it.", "rejected": "Not that.",
            "slices": [{"n": 1, "change": "first", "files": ["a.py"], "test": "t1", "assertion": "a1", "carries": ""},
                       {"n": 2, "change": second, "files": ["b.py", "c.py"], "test": "t2", "assertion": "a2", "carries": "a cache"}],
            "criteria": [{"id": "AC1", "kind": "code", "slice": 1, "text": "one"}],
            "risks": ["r1"], "questions": ["q1"]}


A = reply("second")
B = reply("second, revised")
INPUTS = {"holder": "host-a/x", "issue": 7}


class OutlineRecordTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.tree = RunTree(self, self.tmp / "runs")
        self.root = self.tree.run("outline", STEPS, issue=7, inputs=INPUTS)

    def test_approved_is_the_posted_note_result_not_a_later_outline_reply(self):
        self.tree.result(self.root, "outline", 1, A)
        self.tree.result(self.root, "outline-note", 1,
                         {"verdict": "posted", "comment_id": 9, "outline": A, "text": "T"})
        self.tree.result(self.root, "outline-revise", 1, B)

        self.assertEqual(outline_record.approved(self.root)["outline"], A)
        self.assertEqual(outline_record.outline(self.root),
                         {member: B[member] for member in outline_record.OUTLINE_MEMBERS})

    def test_outline_is_the_latest_reply_of_any_outline_step(self):
        self.tree.result(self.root, "outline", 1, A)
        self.tree.result(self.root, "outline-fix", 1, B)
        self.assertEqual(outline_record.outline(self.root)["slices"], B["slices"])

        empty = self.tree.run("outline", STEPS, issue=7, inputs=INPUTS)
        with self.assertRaises(RecordError) as caught:
            outline_record.outline(empty)
        self.assertEqual(caught.exception.code, "plan_missing")

    def test_snapshot_reads_the_latest_start_and_plan_preflight_results(self):
        self.tree.result(self.root, "start", 1, {
            "items": [], "merged_refs": [{"closes": False, "number": 5}],
            "branch": "x", "worktree_path": "/x"})
        self.tree.result(self.root, "plan-preflight", 1, {
            "branch": "issue-7-a", "worktree_path": "/w/a", "integration_branch": "main",
            "issue_text": "# t", "routed": True, "route_detail": "d"})
        self.tree.result(self.root, "plan-preflight", 2, {
            "branch": "issue-7-earlier-title", "worktree_path": "/w/earlier", "integration_branch": "main",
            "issue_text": "# t", "routed": True, "route_detail": "d"})

        snapshot = outline_record.snapshot(self.root)

        self.assertEqual(snapshot["branch"], "issue-7-earlier-title")
        self.assertEqual(snapshot["worktree_path"], "/w/earlier")
        self.assertNotIn("details", snapshot)
        self.assertEqual(snapshot["merged_refs"], [{"closes": False, "number": 5}])

    def test_approved_skips_a_note_that_did_not_post(self):
        posted = {"verdict": "posted", "comment_id": 9, "outline": A, "text": "T"}
        self.tree.result(self.root, "outline-note", 1, posted)
        self.tree.result(self.root, "outline-note", 2, {"verdict": "error"})
        self.assertEqual(outline_record.approved(self.root), posted)

        only_error = self.tree.run("outline", STEPS, issue=7, inputs=INPUTS)
        self.tree.result(only_error, "outline-note", 1, {"verdict": "error"})
        with self.assertRaises(RecordError) as caught:
            outline_record.approved(only_error)
        self.assertEqual(caught.exception.code, "plan_missing")

    def test_built_maps_each_slice_to_its_latest_done_child_with_a_build_result(self):
        x1, x2 = {"status": "done", "commit": "1"}, {"status": "done", "commit": "2"}
        b1 = self.tree.run("outline-build", STEPS, issue=7, inputs=INPUTS, parent=self.root.name)
        b2 = self.tree.run("outline-build", STEPS, issue=7, inputs=INPUTS, parent=self.root.name)
        self.tree.call(self.root, "build", 1, b1, 0, 2)
        self.tree.call(self.root, "build", 1, b2, 1, 2)

        def slice_run(parent, item, index, *, done, build=None, digest="D"):
            child = self.tree.run("outline-slice", SLICE_STEPS, issue=7, parent=parent.name,
                                  inputs={**INPUTS, "item": item})
            self.tree.result(child, "slice", 1, {"verdict": "read", "digest": digest})
            if build is not None:
                self.tree.result(child, "build", 1, build)
            if done:
                self.tree.done(child)
            self.tree.call(parent, "slices", 1, child, index, 3)

        slice_run(b1, 1, 0, done=True, build=x1)
        slice_run(b1, 2, 1, done=False)
        slice_run(b1, 3, 2, done=False, build={"status": "partial"})
        slice_run(b2, 1, 0, done=True)
        slice_run(b2, 2, 1, done=True, build=x2)
        stray = self.tree.run("outline-slice", SLICE_STEPS, issue=7, inputs={**INPUTS, "item": 3})
        self.tree.result(stray, "build", 1, {"status": "stray"})
        self.tree.done(stray)

        self.assertEqual(outline_record.built(self.root, "D"), {1: x1, 2: x2})

    def test_built_takes_only_the_slices_built_under_the_approved_digest(self):
        old, new = {"status": "done", "commit": "old"}, {"status": "done", "commit": "new"}
        build = self.tree.run("outline-build", STEPS, issue=7, inputs=INPUTS, parent=self.root.name)
        self.tree.call(self.root, "build", 1, build, 0, 3)
        for item, digest, result in ((1, "OLD", old), (2, "OLD", old), (2, "NEW", new)):
            child = self.tree.run("outline-slice", SLICE_STEPS, issue=7, parent=build.name,
                                  inputs={**INPUTS, "item": item})
            self.tree.result(child, "slice", 1, {"verdict": "read", "digest": digest})
            self.tree.result(child, "build", 1, result)
            self.tree.done(child)
            self.tree.call(build, "slices", 1, child, item - 1, 3)

        self.assertEqual(outline_record.built(self.root, "NEW"), {2: new})
        self.assertEqual(outline_record.built(self.root, "OTHER"), {})

    def test_a_one_builder_run_records_each_done_slice_of_its_reply_as_that_slices_build(self):
        def entry(n, status="done", **members):
            return {"n": n, "status": status, "start_head": "a" * 40, "commit": str(n) * 40, "holds": str(n) * 40,
                    "notes": "", **members}

        build = self.tree.run("outline-build", STEPS, issue=7, inputs=INPUTS, parent=self.root.name)
        self.tree.call(self.root, "build", 1, build, 0, 1)

        def together(digest, entries):
            child = self.tree.run("outline-together", TOGETHER_STEPS, issue=7, parent=build.name, inputs=INPUTS)
            self.tree.result(child, "read", 1, {"verdict": "read", "digest": digest,
                                                "slices": [{"n": n} for n in (1, 2, 3, 4)]})
            self.tree.result(child, "build-all", 1, {"status": "blocked", "notes": "", "slices": entries})
            self.tree.call(build, "build-together", 1, child, 0, 1)

        together("D", [entry(1), entry(2), entry(3, "blocked", commit="", holds="")])
        self.assertEqual(outline_record.built(self.root, "D"), {1: entry(1), 2: entry(2)})
        self.assertEqual(outline_record.built(self.root, "OTHER"), {})
        incomplete = [entry(1, start_head=" "), entry(2, commit=""), entry(3, holds=None), entry(4, "partial")]
        together("E", incomplete)
        self.assertEqual(outline_record.built(self.root, "E"), {})

    def test_a_one_builder_entry_counts_only_with_full_commit_ids_never_a_moving_reference_or_an_option(self):
        """A `HEAD` or `-x` in start_head, commit or holds names no fixed commit: the entry is left out."""
        build = self.tree.run("outline-build", STEPS, issue=7, inputs=INPUTS, parent=self.root.name)
        self.tree.call(self.root, "build", 1, build, 0, 1)
        child = self.tree.run("outline-together", TOGETHER_STEPS, issue=7, parent=build.name, inputs=INPUTS)
        self.tree.result(child, "read", 1, {"verdict": "read", "digest": "D", "slices": [{"n": n} for n in range(1, 8)]})
        full, long = "b" * 40, "c" * 64
        entries = [{"n": n, "status": "done", "start_head": full, "commit": full, "holds": full, "notes": "", **bad}
                   for n, bad in ((1, {}), (2, {"commit": "HEAD"}), (3, {"start_head": "HEAD~1"}),
                                  (4, {"holds": "main"}), (5, {"commit": "--abort"}), (6, {"commit": full[:12]}),
                                  (7, {"commit": long, "holds": long, "start_head": long}))]
        self.tree.result(child, "build-all", 1, {"status": "done", "notes": "", "slices": entries})
        self.tree.call(build, "build-together", 1, child, 0, 1)

        self.assertEqual(sorted(outline_record.built(self.root, "D")), [1, 7])

    def test_a_one_builder_retry_changes_only_the_slices_it_was_given_and_counts_a_whole_number_n(self):
        def entry(n, **members):
            return {"n": n, "status": "done", "start_head": "a" * 40, "commit": str(n) * 40, "holds": str(n) * 40,
                    "notes": "", **members}

        build = self.tree.run("outline-build", STEPS, issue=7, inputs=INPUTS, parent=self.root.name)
        self.tree.call(self.root, "build", 1, build, 0, 1)

        def together(visit, assigned, entries):
            child = self.tree.run("outline-together", TOGETHER_STEPS, issue=7, parent=build.name, inputs=INPUTS)
            self.tree.result(child, "read", 1, {"verdict": "read", "digest": "D", "slices": [{"n": n} for n in assigned]})
            self.tree.result(child, "build-all", 1, {"status": "done", "notes": "", "slices": entries})
            self.tree.call(build, "build-together", visit, child, 0, 1)

        together(1, (1, 2, 3), [entry(1), entry(2, status="blocked"), entry(3, commit="")])
        # the retry was given slices 2 and 3 only: its repeat of slice 1 and its duplicated slice 4 are not its to report
        together(2, (2, 3), [entry(1, commit="e" * 40), entry(2.0, commit="2" * 40, holds="2" * 40), entry(3, commit="b" * 40), entry(3, commit="c" * 40),
                             entry(4)])

        done = outline_record.built(self.root, "D")
        self.assertEqual(done, {1: entry(1), 2: entry(2)})
        self.assertIs(type(done[2]["n"]), int)

    def test_a_one_builder_run_that_read_again_keeps_the_slices_an_earlier_visit_built_after_a_final_built_read(self):
        def entry(n, status="done"):
            return {"n": n, "status": status, "start_head": "a" * 40, "commit": str(n) * 40, "holds": str(n) * 40,
                    "notes": ""}

        build = self.tree.run("outline-build", STEPS, issue=7, inputs=INPUTS, parent=self.root.name)
        self.tree.call(self.root, "build", 1, build, 0, 1)
        child = self.tree.run("outline-together", TOGETHER_STEPS, issue=7, parent=build.name, inputs=INPUTS)
        self.tree.call(build, "build-together", 1, child, 0, 1)

        def visit(number, assigned, entries):
            self.tree.result(child, "read", number, {"verdict": "read", "digest": "D", "slices": [{"n": n} for n in assigned]})
            self.tree.result(child, "build-all", number, {"status": "done", "notes": "", "slices": entries})

        visit(1, (1, 2, 3), [entry(1), entry(2, "blocked")])
        visit(2, (2, 3), [entry(2), entry(3)])
        self.tree.result(child, "read", 3, {"verdict": "built"})  # the read that found nothing left to build

        self.assertEqual(outline_record.built(self.root, "D"), {n: entry(n) for n in (1, 2, 3)})

    def test_render_writes_the_outline_template_exactly(self):
        outline = {**A, "questions": [],
                   "criteria": [{"id": "AC1", "kind": "code", "slice": 1, "text": "one"},
                                {"id": "AC2", "kind": "human", "slice": 2, "text": "two"}]}
        expected = (
            "# Outline of issue #7\n\n"
            "## Approach\nDo it.\n\n"
            "## Rejected alternative\nNot that.\n\n"
            "## Slices\n"
            "### Slice 1: first\n- Files: a.py\n- Proving test: t1: a1\n- Carries: (empty)\n"
            "### Slice 2: second\n- Files: b.py, c.py\n- Proving test: t2: a2\n- Carries: a cache\n\n"
            "## Acceptance criteria\n- AC1 (code, slice 1): one\n- AC2 (human, slice 2): two\n\n"
            "## Risks\n- r1\n\n"
            "## Owner questions\n- none\n")
        self.assertEqual(outline_record.render(7, outline), expected)

    def test_render_omits_the_carries_line_of_a_slice_saved_before_the_member_existed(self):
        legacy = {key: value for key, value in A["slices"][0].items() if key != "carries"}
        outline = {**A, "slices": [legacy], "questions": [], "criteria": []}

        text = outline_record.render(7, outline)

        self.assertIn("### Slice 1: first\n- Files: a.py\n- Proving test: t1: a1\n\n## Acceptance criteria", text)
        self.assertNotIn("Carries", text)

    def test_render_prints_a_needs_line_only_for_a_slice_with_a_non_empty_depends(self):
        slices = [{**A["slices"][0], "depends": []}, {**A["slices"][1], "depends": [1]}]
        outline = {**A, "slices": slices, "questions": [], "criteria": []}

        text = outline_record.render(7, outline)

        self.assertIn("### Slice 1: first\n- Files: a.py\n- Proving test: t1: a1\n- Carries: (empty)\n"
                      "### Slice 2: second\n- Files: b.py, c.py\n- Proving test: t2: a2\n- Carries: a cache\n"
                      "- Needs: slice 1\n\n## Acceptance criteria", text)
        self.assertEqual(text.count("Needs:"), 1)
        plain = {**A, "questions": [], "criteria": []}
        self.assertEqual(outline_record.render(7, {**plain, "slices": [dict(s, depends=[]) for s in A["slices"]]}),
                         outline_record.render(7, plain))

    def test_root_run_refuses_an_unknown_holder_or_issue(self):
        for holder, issue in (("h/nope", 7), ("nohost", 7), (f"h/{self.root.name}", 8)):
            with self.subTest(holder=holder, issue=issue):
                with self.assertRaises(RecordError) as caught:
                    outline_record.root_run(holder, issue)
                self.assertEqual(caught.exception.code, "run_unknown")
        self.assertEqual(outline_record.root_run(f"h/{self.root.name}", 7), self.root)


if __name__ == "__main__":
    unittest.main()
