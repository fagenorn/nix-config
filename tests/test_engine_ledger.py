"""Contract tests for the engine run ledger (`agent_tools.delivery.engine_ledger`, #1511).

Covers run creation, the event wire format, the append and the result store
order rule, against the shipped toy procedures.
"""

from __future__ import annotations

import ast
import contextlib
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine, engine_ledger, engine_shell
from agent_tools.delivery.engine_ledger import EVENT_MEMBERS, RUN_ID_RE, LedgerError
from agent_tools.hosts import build_slot

REPO_ROOT = Path(__file__).resolve().parents[1]
PROCEDURES = REPO_ROOT / "python/agent_tools/delivery/procedures"
DELIVERY = REPO_ROOT / "python/agent_tools/delivery"
NOW = datetime(2026, 11, 21, 16, 2, 31, tzinfo=timezone.utc)
AT = "2026-11-21T16:02:31Z"
INPUTS = {"holder": "host-a/s", "issue": 1511, "range": "origin/main...HEAD",
          "repo": "example/project"}
ZERO_TOKENS = {"input": 0, "cache_write": 0, "cache_read": 0, "output": 0}


def compact(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"


def new_run(tmp: str | None = None, **overrides) -> Path:
    arguments = dict(project="example/project", issue=1511, procedure="toy",
                     procedures_dir=PROCEDURES, platform_revision="0" * 40,
                     host="host-a", inputs=dict(INPUTS), now=NOW, token="a1b2")
    if tmp is not None:
        arguments["root"] = Path(tmp)
    arguments.update(overrides)
    return engine_ledger.create_run(**arguments)


def store(run: Path, **overrides) -> Path:
    arguments = dict(step="scope", visit=1, result={"verdict": "ok"},
                     at="2026-11-21T16:02:40Z", wall_seconds=8.0, turns=0,
                     tokens=dict(ZERO_TOKENS), spend_usd=0)
    arguments.update(overrides)
    return engine_ledger.store_result(run, **arguments)


EXAMPLES = {
    "step_entered": {"event": "step_entered", "at": AT, "step": "scope", "visit": 1,
                     "stage": "setup"},
    "session_starting": {"event": "session_starting", "at": AT, "step": "draft", "visit": 1,
                         "session": "s-1", "role": "implementer", "account": "p1"},
    "process_started": {"event": "process_started", "at": AT, "step": "draft", "visit": 1,
                        "pid": 4242, "started": AT},
    "process_stopped": {"event": "process_stopped", "at": AT, "step": "draft", "visit": 1,
                        "cause": "request", "ended": [11, 12]},
    "session_resuming": {"event": "session_resuming", "at": AT, "step": "draft", "visit": 1,
                         "session": "s-1", "attempt": 2},
    "session_answered": {"event": "session_answered", "at": AT, "step": "draft", "visit": 1,
                         "session": "s-1", "attempt": 1, "account": "p1"},
    "result_stored": {"event": "result_stored", "at": AT, "step": "scope", "visit": 1,
                      "result": "results/scope.1.json", "wall_seconds": 8.5, "turns": 3,
                      "tokens": dict(ZERO_TOKENS), "spend_usd": 0.25},
    "outcome_graded": {"event": "outcome_graded", "at": AT, "step": "scope", "visit": 1,
                       "outcome": "ok"},
    "transition_taken": {"event": "transition_taken", "at": AT, "step": "scope", "visit": 1,
                         "outcome": "ok", "to": "draft"},
    "wait_started": {"event": "wait_started", "at": AT, "wait": "usage-limit", "until": AT},
    "wait_ended": {"event": "wait_ended", "at": AT, "wait": "usage-limit"},
    "stop_reached": {"event": "stop_reached", "at": AT, "step": "scope",
                     "stop": "needs-owner", "need": "owner-decision"},
    "call": {"event": "call", "at": AT, "step": "children", "visit": 1,
             "child": "1511-20261121T160232Z-c3d4", "index": 0, "items": 3},
    "keep_alive_ran": {"event": "keep_alive_ran", "at": AT, "step": "draft", "visit": 1,
                       "attempt": 1, "verdict": "renewed"},
    "run_continued": {"event": "run_continued", "at": AT, "step": "draft"},
    "engine_reloading": {"event": "engine_reloading", "at": AT, "from": {"host-declaration.json": "a" * 64,
                                                                         "platform-revision.json": None},
                         "to": {"host-declaration.json": "b" * 64, "platform-revision.json": None}},
    "run_reloaded": {"event": "run_reloaded", "at": AT, "from": {"host-declaration.json": "a" * 64,
                                                                 "platform-revision.json": None},
                     "to": {"host-declaration.json": "b" * 64, "platform-revision.json": None}},
    "procedure_migrated": {"event": "procedure_migrated", "at": AT, "from": "a" * 64, "to": "b" * 64,
                           "changed": ["land-attempt/find-pull"]},
    "procedure_reentered": {"event": "procedure_reentered", "at": AT, "from": "a" * 64, "to": "b" * 64,
                            "step": "expect", "stood": "push"},
    "review_round": {"event": "review_round", "at": AT, "stop": "again",
                     "findings": [{"severity": "major", "summary": "a gap"}]},
    "issue_read": {"event": "issue_read", "at": AT, "state": "open", "digest": "0123456789abcdef"},
    "run_started": {"event": "run_started", "at": AT, "trials": {"review-calibration": False}},
    "answer_unread": {"event": "answer_unread", "at": AT, "stop": "again"},
    "run_done": {"event": "run_done", "at": AT},
}


class RunCreationTest(unittest.TestCase):
    def test_creating_a_run_makes_a_0700_directory_with_run_json_and_a_hashed_procedure_copy(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"HOME": tmp}):
            path = new_run()
            self.assertEqual(path, Path(tmp) / ".agents/state/engine/runs/1511-20261121T160231Z-a1b2")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700)
            self.assertEqual(sorted(p.name for p in path.iterdir()),
                             ["events.jsonl", "procedure", "results", "run.json"])
            self.assertEqual((path / "events.jsonl").read_bytes(), b"")
            self.assertEqual(list((path / "results").iterdir()), [])
            self.assertEqual(engine_ledger.read_run(path), {
                "host": "host-a", "inputs": INPUTS, "issue": 1511,
                "platform_revision": "0" * 40, "procedure": "toy",
                "project": "example/project", "run": "1511-20261121T160231Z-a1b2",
                "sequence": 1, "started": "2026-11-21T16:02:31Z"})
            sources = sorted(p.name for p in PROCEDURES.iterdir()
                             if p.is_file() and p.suffix in (".json", ".md"))
            sums = (path / "procedure/SHA256SUMS").read_text(encoding="utf-8")
            listed = [line.split("  ", 1) for line in sums.splitlines()]
            self.assertTrue(sums.endswith("\n"))
            self.assertEqual([name for _, name in listed], sources)
            for digest, name in listed:
                copied = (path / "procedure" / name).read_bytes()
                self.assertEqual(copied, (PROCEDURES / name).read_bytes())
                self.assertEqual(digest, hashlib.sha256(copied).hexdigest())
            self.assertEqual(sorted(p.name for p in (path / "procedure").iterdir()),
                             sorted(sources + ["SHA256SUMS"]))

    def test_the_run_id_is_issue_time_and_four_characters(self):
        self.assertEqual(engine_ledger.make_run_id(1511, NOW, "a1b2"), "1511-20261121T160231Z-a1b2")
        with tempfile.TemporaryDirectory() as tmp:
            path = new_run(tmp, token=None)
            match = RUN_ID_RE.fullmatch(path.name)
            self.assertIsNotNone(match)
            self.assertEqual(match.group(1), "1511")

    def test_a_run_id_that_exists_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = new_run(tmp)
            before = (path / "run.json").read_bytes()
            with self.assertRaises(LedgerError):
                new_run(tmp)
            self.assertEqual((path / "run.json").read_bytes(), before)

    def test_a_tracker_identity_is_stored_in_run_json_and_read_back_and_must_be_a_string(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = new_run(tmp, tracker="github:example/project")
            self.assertEqual(engine_ledger.read_run(path)["tracker"], "github:example/project")
            document = json.loads((path / "run.json").read_text())
            for bad in (1, "", None, ["github"]):
                with self.subTest(tracker=bad):
                    document["tracker"] = bad
                    (path / "run.json").write_text(compact(document))
                    with self.assertRaises(LedgerError):
                        engine_ledger.read_run(path)
        with tempfile.TemporaryDirectory() as tmp:
            self.assertNotIn("tracker", engine_ledger.read_run(new_run(tmp)))

    def test_a_starter_session_is_stored_in_run_json_and_read_back_and_must_be_a_string(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = new_run(tmp, starter="m-1")
            self.assertEqual(engine_ledger.read_run(path)["starter"], "m-1")
            document = json.loads((path / "run.json").read_text())
            self.assertEqual(document["starter"], "m-1")
            for bad in (1, "", None, ["m"]):
                with self.subTest(starter=bad):
                    document["starter"] = bad
                    (path / "run.json").write_text(compact(document))
                    with self.assertRaises(LedgerError):
                        engine_ledger.read_run(path)
        with tempfile.TemporaryDirectory() as tmp:
            self.assertNotIn("starter", engine_ledger.read_run(new_run(tmp)))
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(LedgerError):
                new_run(tmp, starter="")

    def test_creation_leaves_no_temporary_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("os.rename", side_effect=OSError("cut")):
                with self.assertRaises(OSError):
                    new_run(tmp)
            self.assertEqual(list(Path(tmp).iterdir()), [])
            new_run(tmp)
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["1511-20261121T160231Z-a1b2"])

    def test_an_absent_entry_procedure_is_refused(self):
        refused = [{"procedure": "absent"}, {"procedure": "Bad"},
                   {"inputs": {"HOME": "x"}}, {"inputs": {"a": 1.5}}]
        for overrides in refused:
            with self.subTest(overrides=overrides), tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(LedgerError):
                    new_run(tmp, **overrides)
                self.assertEqual(list(Path(tmp).iterdir()), [])


class ChildRunTest(unittest.TestCase):
    def test_find_runs_returns_only_root_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root_run = new_run(tmp)
            new_run(tmp, token="c3d4", now=NOW + timedelta(seconds=1), parent=root_run.name)
            self.assertEqual(engine_ledger.find_runs(Path(tmp), 1511, None), [root_run])
            self.assertEqual(engine_ledger.find_run(Path(tmp), 1511, None), root_run)

    def test_a_child_run_json_names_its_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root_run = new_run(tmp)
            child = new_run(tmp, token="c3d4", now=NOW + timedelta(seconds=1),
                            parent=root_run.name)
            self.assertEqual(json.loads((child / "run.json").read_text())["parent"],
                             root_run.name)
            self.assertEqual(engine_ledger.read_run(child)["parent"], root_run.name)
            self.assertNotIn("parent", engine_ledger.read_run(root_run))
            self.assertEqual(engine_ledger.read_run(root_run)["sequence"], 1)
            self.assertEqual(engine_ledger.read_run(child)["sequence"], 2)
            later = new_run(tmp, token="e5f6", now=NOW + timedelta(seconds=2))
            self.assertEqual(engine_ledger.read_run(later)["sequence"], 3)
            self.assertEqual(engine_ledger.find_runs(Path(tmp), 1511, None),
                             [root_run, later])

    def test_a_parent_that_is_no_run_id_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(LedgerError):
                new_run(tmp, parent="nope")
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_a_run_json_whose_parent_is_no_run_id_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root_run = new_run(tmp)
            child = new_run(tmp, token="c3d4", now=NOW + timedelta(seconds=1),
                            parent=root_run.name)
            copy = Path(tmp) / "copy" / child.name
            shutil.copytree(child, copy)
            document = json.loads((copy / "run.json").read_text())
            document["parent"] = "nope"
            (copy / "run.json").write_text(compact(document), encoding="utf-8")
            with self.assertRaises(LedgerError):
                engine_ledger.read_run(copy)


class EventShapeTest(unittest.TestCase):
    def test_a_continue_may_carry_an_answer(self):
        event = {**EXAMPLES["run_continued"], "step": "draft", "answer": "x"}
        self.assertEqual(engine_ledger.validate_event(dict(event)), event)
        for bad in ("", 3):
            with self.subTest(answer=bad), self.assertRaises(LedgerError):
                engine_ledger.validate_event({**event, "answer": bad})

    def test_each_event_type_round_trips_and_a_wrong_shape_is_refused(self):
        self.assertEqual(set(EVENT_MEMBERS), set(EXAMPLES))
        for kind, example in EXAMPLES.items():
            with self.subTest(kind=kind):
                self.assertEqual(engine_ledger.validate_event(dict(example)), example)
                variants = [{**example, "at": "2026-11-21 16:02:31"}, {**example, "x": 1}]
                variants += [{k: v for k, v in example.items() if k != member}
                             for member in example]
                for variant in variants:
                    with self.assertRaises(LedgerError):
                        engine_ledger.validate_event(variant)
        bad = [{"event": "bogus", "at": AT},
               {**EXAMPLES["step_entered"], "visit": True},
               {**EXAMPLES["step_entered"], "stage": "nowhere"},
               {**EXAMPLES["wait_started"], "wait": "coffee"},
               {**EXAMPLES["result_stored"], "result": "results/other.1.json"},
               {**EXAMPLES["call"], "index": -1},
               {**EXAMPLES["call"], "items": 0},
               {**EXAMPLES["call"], "index": 3, "items": 3},
               {**EXAMPLES["call"], "child": "nope"},
               {**EXAMPLES["call"], "index": True},
               {**EXAMPLES["keep_alive_ran"], "attempt": 0},
               {**EXAMPLES["keep_alive_ran"], "attempt": True},
               {**EXAMPLES["keep_alive_ran"], "verdict": ""},
               {**EXAMPLES["session_resuming"], "attempt": 0},
               {**EXAMPLES["session_answered"], "attempt": 0},
               "not an object"]
        for variant in bad:
            with self.subTest(variant=variant), self.assertRaises(LedgerError):
                engine_ledger.validate_event(variant)
        engine_ledger.validate_event({**EXAMPLES["wait_started"], "until": None})
        engine_ledger.validate_event({**EXAMPLES["wait_started"], "wait": "checks"})

    def test_an_event_table_file_with_a_missing_or_wrong_member_is_refused_when_loaded(self):
        shipped = DELIVERY / "ledger_events.json"
        read, written = engine_ledger.READ_BY_CODE, engine_ledger.OPTIONAL_BY_CODE
        members, optional = engine_ledger.load_events(shipped, read, written)
        self.assertEqual(set(members), set(EXAMPLES))
        self.assertTrue(all(isinstance(v, frozenset) for v in (*members.values(), *optional.values())))
        self.assertEqual((members, optional), (EVENT_MEMBERS, engine_ledger.EVENT_OPTIONAL))
        good = {"members": {"a": ["x", "y"], "b": []}, "optional": {"a": ["z"]}}
        bad = {"no optional": {"members": good["members"]},
               "extra member": {**good, "more": {}},
               "type not a name": {**good, "members": {"A b": []}, "optional": {}},
               "members not a list": {**good, "members": {"a": "x", "b": []}},
               "non-string member": {**good, "members": {"a": ["x", 1], "b": []}},
               "empty member": {**good, "members": {"a": [""], "b": []}},
               "duplicate member": {**good, "members": {"a": ["x", "x"], "b": []}},
               "optional type unknown": {**good, "optional": {"c": ["z"]}},
               "optional also required": {**good, "optional": {"a": ["x"]}},
               "not an object": ["members", "optional"]}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.json"
            path.write_text(json.dumps(good), encoding="utf-8")
            path.with_name("good.json").write_text(json.dumps(good), encoding="utf-8")
            self.assertEqual(engine_ledger.load_events(path, {}, {}),
                             ({"a": frozenset(("x", "y")), "b": frozenset()}, {"a": frozenset(("z",))}))
            for label, document in bad.items():
                with self.subTest(label):
                    path.write_text(json.dumps(document), encoding="utf-8")
                    with self.assertRaises(LedgerError):
                        engine_ledger.load_events(path, {}, {})
            expected = {"missing type": ({"c": frozenset()}, {}), "missing member": ({"a": frozenset(("w",))}, {}),
                        "extra member": ({"a": frozenset(("x",))}, {}),
                        "missing optional member": ({}, {"a": frozenset(("z", "v"))}),
                        "missing optional type": ({}, {"b": frozenset(("v",))})}
            for label, (needed, put) in expected.items():
                with self.subTest(label), self.assertRaises(LedgerError):
                    engine_ledger.load_events(path.with_name("good.json"), needed, put)
            path.write_text('{"members": {}, "optional": {}, "members": {}}', encoding="utf-8")
            with self.assertRaises(LedgerError):
                engine_ledger.load_events(path, {}, {})
            path.write_text("{", encoding="utf-8")
            with self.assertRaises(LedgerError):
                engine_ledger.load_events(path, {}, {})
            with self.assertRaises(LedgerError):
                engine_ledger.load_events(Path(tmp) / "absent.json", {}, {})

    def test_the_code_expects_each_event_type_to_carry_exactly_the_members_a_well_formed_event_of_it_holds(self):
        """Expected values from `EXAMPLES`, this file's own event per type, not from `READ_BY_CODE`."""
        read = engine_ledger.READ_BY_CODE
        self.assertEqual(set(read), set(EXAMPLES))
        for kind, example in EXAMPLES.items():
            with self.subTest(kind=kind):
                self.assertEqual(read[kind], frozenset(example) - {"event", "at"})
        self.assertEqual(set(engine_ledger.OPTIONAL_BY_CODE),
                         {"result_stored", "transition_taken", "process_started", "stop_reached", "run_continued",
                          "engine_reloading", "run_reloaded"})
        self.assertIn("retired", engine_ledger.OPTIONAL_BY_CODE["stop_reached"])  # `run_retire` writes it

    def test_a_table_differing_from_what_the_code_expects_is_refused_when_loaded(self):
        """Every damaged copy of the shipped file (a type, a required member or an optional member removed, a
        required member added) is refused, whatever `READ_BY_CODE` holds: the cases come from the file itself."""
        shipped = json.loads((DELIVERY / "ledger_events.json").read_text(encoding="utf-8"))
        read, written = engine_ledger.READ_BY_CODE, engine_ledger.OPTIONAL_BY_CODE

        def damaged(change):
            table = json.loads(json.dumps(shipped))
            change(table)
            return table

        cases = {}
        for kind, listed in shipped["members"].items():
            cases[f"{kind} removed"] = damaged(lambda t, k=kind: (t["members"].pop(k), t["optional"].pop(k, None)))
            cases[f"{kind} member added"] = damaged(lambda t, k=kind: t["members"][k].append("surplus"))
            for member in listed:
                cases[f"{kind} lacks {member}"] = damaged(lambda t, k=kind, m=member: t["members"][k].remove(m))
        for kind, listed in shipped["optional"].items():
            cases[f"{kind} optional removed"] = damaged(lambda t, k=kind: t["optional"].pop(k))
            for member in listed:
                cases[f"{kind} optional lacks {member}"] = damaged(lambda t, k=kind, m=member: t["optional"][k].remove(m))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.json"
            for label, table in cases.items():
                with self.subTest(label):
                    path.write_text(json.dumps(table), encoding="utf-8")
                    with self.assertRaises(LedgerError):
                        engine_ledger.load_events(path, read, written)
        self.assertGreater(len(cases), 100)

    def test_read_by_code_names_every_member_the_readers_of_the_ledger_take_without_a_guard(self):
        """Each `event["member"]` subscript in a module that reads the ledger (a literal key on a variable bound to
        an event) is a member some event type carries, so a reader added later cannot take a member the table need not
        hold. A member read only under `"m" in event` or `.get` must be an optional one."""
        events = {"engine_ledger": {"event", "e", "last", "entered"}, "engine_migrate": {"last", "e"},
                  "engine_runs": {"ledger", "e"}, "engine_rounds": {"event", "e", "last", "held"},
                  "engine_resume": {"event", "e", "last"}}
        not_events = {"engine_resume": {"end"}}  # `ends`, a call's done events
        universal = {"event", "at"}  # every event carries these (`validate_event`)
        known = set().union(*engine_ledger.READ_BY_CODE.values(), *engine_ledger.OPTIONAL_BY_CODE.values())
        found = set()
        for module, names in events.items():
            tree = ast.parse((DELIVERY / f"{module}.py").read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load)
                        and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str)):
                    continue
                holder = node.value
                if (isinstance(holder, ast.Subscript) and isinstance(holder.value, ast.Name)
                        and isinstance(holder.slice, ast.Constant) and isinstance(holder.slice.value, int)):
                    holder = holder.value  # `ledger[0]["state"]`
                if isinstance(holder, ast.Name) and holder.id in names and node.slice.value not in not_events.get(module, ()):
                    found.add(node.slice.value)
                    self.assertTrue(node.slice.value in known | universal,
                                    f"{module}:{node.lineno} reads {node.slice.value!r}, which no event type names")
        self.assertTrue({"step", "visit", "pid", "wall_seconds", "child", "need", "state", "digest", "findings", "to",
                         "from"} <= found)  # the scan found the reads of each module

    def test_a_review_round_holds_a_list_of_findings(self):
        round_ = EXAMPLES["review_round"]
        self.assertEqual(engine_ledger.validate_event({**round_, "findings": []}),
                         {**round_, "findings": []})
        for findings in ("x", [1], {"a": 1}):
            with self.subTest(findings=findings), self.assertRaises(LedgerError):
                engine_ledger.validate_event({**round_, "findings": findings})

    def test_a_stop_look_accepts_a_repeat_and_an_unchanged_picture_and_refuses_any_other_member(self):
        head, past = "a" * 40, "b" * 40
        pictures = [{"kind": "before", "path": "/r/b.png", "unchanged": True}, {"kind": "after", "path": "/r/a.png"}]
        repeat = {"from": past, "why": "tests/console_screenshots.py changed", "changed": "tests/console_screenshots.py"}
        for name, look in (("plain", {"head": head, "pictures": pictures[1:]}),
                           ("unchanged", {"head": head, "pictures": pictures}),
                           ("repeat", {"head": head, "pictures": pictures, "repeat": repeat}),
                           ("no file named", {"head": head, "pictures": pictures, "repeat": {**repeat, "changed": None}})):
            with self.subTest(name):
                self.assertTrue(engine_ledger._is_look(look))
        for name, look in (("a look member", {"head": head, "pictures": pictures, "note": "x"}),
                           ("a picture member", {"head": head, "pictures": [{**pictures[1], "size": 1}]}),
                           ("unchanged false", {"head": head, "pictures": [{**pictures[1], "unchanged": False}]}),
                           ("repeat member", {"head": head, "pictures": pictures, "repeat": {**repeat, "by": "x"}}),
                           ("repeat missing a member", {"head": head, "pictures": pictures,
                                                        "repeat": {"from": past, "why": "x"}}),
                           ("repeat from not a head", {"head": head, "pictures": pictures,
                                                       "repeat": {**repeat, "from": "abc"}}),
                           ("repeat why empty", {"head": head, "pictures": pictures, "repeat": {**repeat, "why": ""}}),
                           ("repeat on a reason", {"head": head, "reason": "x", "repeat": repeat}),
                           ("repeat alone", {"head": head, "repeat": repeat})):
            with self.subTest(name):
                self.assertFalse(engine_ledger._is_look(look))

    def test_a_stop_look_accepts_the_shoots_picture_ids_and_the_states_the_before_run_ran(self):
        """Issue 2707: a picture carries a 64-hex sha256 `id`, and a look may name `before_ran` as a list of states."""
        head, ident = "a" * 40, "0123456789abcdef" * 4
        picture = {"kind": "after", "path": "/r/a.png"}
        for name, look in (("an id", {"head": head, "pictures": [{**picture, "id": ident}]}),
                           ("the states the before run ran", {"head": head, "pictures": [picture], "before_ran": ["settings"]}),
                           ("none ran", {"head": head, "pictures": [picture], "before_ran": []})):
            with self.subTest(name):
                self.assertTrue(engine_ledger._is_look(look))
        for name, look in (("a short id", {"head": head, "pictures": [{**picture, "id": ident[:63]}]}),
                           ("an upper-case id", {"head": head, "pictures": [{**picture, "id": ident.upper()}]}),
                           ("an id that is no string", {"head": head, "pictures": [{**picture, "id": 7}]}),
                           ("states that are no list", {"head": head, "pictures": [picture], "before_ran": "settings"}),
                           ("an empty state", {"head": head, "pictures": [picture], "before_ran": [""]}),
                           ("states on a reason", {"head": head, "reason": "x", "before_ran": []})):
            with self.subTest(name):
                self.assertFalse(engine_ledger._is_look(look))

    def test_an_issue_read_holds_an_open_or_closed_state_and_a_sixteen_hex_digest(self):
        read = EXAMPLES["issue_read"]
        self.assertEqual(engine_ledger.validate_event({**read, "state": "closed"}), {**read, "state": "closed"})
        for variant in ({**read, "state": "merged"}, {**read, "digest": "XYZ"}, {**read, "digest": "0123456789ABCDEF"},
                        {**read, "digest": "0" * 17}, {**read, "state": None}):
            with self.subTest(variant=variant), self.assertRaises(LedgerError):
                engine_ledger.validate_event(variant)

    def test_a_transition_and_a_stop_may_name_restated_findings(self):
        one = {"finding": "lite-rereview:1", "restates": "round-1:1", "file": "a.py:1", "summary": "s"}
        for kind in ("transition_taken", "stop_reached"):
            event = EXAMPLES[kind]
            with self.subTest(kind=kind):
                self.assertEqual(engine_ledger.validate_event({**event, "named": [one]}), {**event, "named": [one]})
                for refused in ([], [{k: v for k, v in one.items() if k != "file"}], [{**one, "finding": "x"}],
                                [{**one, "restates": "Round-1:1"}], [{**one, "summary": 1}], [{**one, "extra": 1}], "x"):
                    with self.subTest(refused=refused), self.assertRaises(LedgerError):
                        engine_ledger.validate_event({**event, "named": refused})
        with self.assertRaises(LedgerError):
            engine_ledger.validate_event({**EXAMPLES["outcome_graded"], "named": [one]})

    def test_a_stop_may_carry_a_head_and_a_continue_the_child_it_carries(self):
        validate = engine_ledger.validate_event
        stop, continued, child = EXAMPLES["stop_reached"], EXAMPLES["run_continued"], "1511-20261121T160232Z-c3d4"
        carry = {"step": "build", "child": child, "seen": 3}
        for accepted in ({**stop, "head": "a" * 40}, {**continued, "step": "route", "carry": carry},
                         {**continued, "carry": {**carry, "seen": 0}}):
            with self.subTest(accepted=accepted):
                self.assertEqual(validate(dict(accepted)), accepted)
        for refused in ({**stop, "head": "x"}, {**continued, "carry": {**carry, "extra": 1}},
                        {**continued, "carry": {"step": "build", "child": child}},
                        {**continued, "carry": {**carry, "seen": -1}}, {**continued, "carry": {**carry, "seen": True}},
                        {**continued, "carry": {**carry, "seen": "3"}},
                        {**continued, "carry": {"step": "build"}}, {**continued, "carry": {**carry, "child": 1}},
                        {**continued, "carry": {**carry, "step": 1}}, {**continued, "carry": "x"}):
            with self.subTest(refused=refused), self.assertRaises(LedgerError):
                validate(dict(refused))

    def test_a_stop_may_carry_repeated_only_as_the_repeat_count(self):
        stop = EXAMPLES["stop_reached"]
        self.assertEqual(engine_ledger.validate_event({**stop, "repeated": 3}), {**stop, "repeated": 3})
        for refused in (True, "3", 2, 4, None, 3.0):
            with self.subTest(refused=refused), self.assertRaises(LedgerError):
                engine_ledger.validate_event({**stop, "repeated": refused})
        with self.assertRaises(LedgerError):
            engine_ledger.validate_event({**EXAMPLES["outcome_graded"], "repeated": 3})
        with tempfile.TemporaryDirectory() as tmp:
            run = new_run(tmp)
            engine_ledger.append_event(run, {**stop, "repeated": 3})
            (replayed,) = [e for e in engine_ledger.replay(run / "events.jsonl") if e["event"] == "stop_reached"]
            self.assertEqual(replayed["repeated"], 3)
            with self.assertRaises(LedgerError):
                engine_ledger.append_event(run, {**stop, "repeated": "3"})

    def test_stop_reached_takes_answerable_only_as_false(self):
        stop = EXAMPLES["stop_reached"]
        self.assertEqual(engine_ledger.validate_event({**stop, "answerable": False}), {**stop, "answerable": False})
        for refused in (True, "no", 0, None):
            with self.subTest(refused=refused), self.assertRaises(LedgerError):
                engine_ledger.validate_event({**stop, "answerable": refused})
        with self.assertRaises(LedgerError):
            engine_ledger.validate_event({**EXAMPLES["outcome_graded"], "answerable": False})
        with tempfile.TemporaryDirectory() as tmp:
            run = new_run(tmp)
            engine_ledger.append_event(run, {**stop, "answerable": False})
            (replayed,) = [e for e in engine_ledger.replay(run / "events.jsonl") if e["event"] == "stop_reached"]
            self.assertIs(replayed["answerable"], False)
            for refused in (True, "no"):
                with self.assertRaises(LedgerError):
                    engine_ledger.append_event(run, {**stop, "answerable": refused})

    def test_optional_members_round_trip_and_are_checked(self):
        validate = engine_ledger.validate_event
        stored, continued = EXAMPLES["result_stored"], EXAMPLES["run_continued"]
        taken, one = EXAMPLES["transition_taken"], {"finding": "full-rereview:1", "criteria": ["AC2"]}
        for accepted in ({**taken, "dropped": [one]},
                         {**stored, "outcome": "failed"},
                         {**continued, "step": "draft"},
                         {**continued, "step": "draft", "visit": 2}):
            with self.subTest(accepted=accepted):
                self.assertEqual(validate(dict(accepted)), accepted)
        for refused in ({**taken, "dropped": []}, {**taken, "dropped": "x"},
                        {**taken, "dropped": [{**one, "finding": "full-rereview:0"}]},
                        {**taken, "dropped": [{**one, "finding": "Full:1"}]},
                        {**taken, "dropped": [{**one, "criteria": []}]},
                        {**taken, "dropped": [{**one, "criteria": [""]}]},
                        {**taken, "dropped": [{**one, "extra": 1}]},
                        {**EXAMPLES["outcome_graded"], "dropped": [one]},
                        {**stored, "outcome": ""}, {**stored, "outcome": 3},
                        {**continued, "step": "draft", "visit": 0},
                        {**continued, "step": "draft", "visit": True},
                        {**continued, "step": "no such"},
                        {**EXAMPLES["step_entered"], "head": "a" * 40}):
            with self.subTest(refused=refused), self.assertRaises(LedgerError):
                validate(refused)


class ValidateEventTest(unittest.TestCase):
    def test_a_continue_without_a_step_is_refused_when_read_and_when_appended(self):
        bare = {"event": "run_continued", "at": AT}
        with self.assertRaises(LedgerError):
            engine_ledger.validate_event(dict(bare))
        with tempfile.TemporaryDirectory() as tmp:
            recorded = Path(tmp) / "events.jsonl"
            recorded.write_text(json.dumps(bare) + "\n", encoding="utf-8")
            with self.assertRaises(LedgerError):
                engine_ledger.replay(recorded)
            run = new_run(tmp)
            with self.assertRaises(LedgerError):
                engine_ledger.append_event(run, bare)
            self.assertEqual((run / "events.jsonl").read_bytes(), b"")


class ResultOrderTest(unittest.TestCase):
    def test_a_failed_event_append_leaves_the_result_on_disk_and_no_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = new_run(tmp)
            with mock.patch.object(engine_ledger, "_append_line", side_effect=OSError("cut")):
                with self.assertRaises(OSError):
                    store(run)
            self.assertEqual(json.loads((run / "results/scope.1.json").read_text()),
                             {"verdict": "ok"})
            self.assertEqual((run / "events.jsonl").read_bytes(), b"")

    def test_a_stored_result_carries_an_outcome_only_when_given(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = new_run(tmp)
            common = dict(result={}, at=AT, wall_seconds=0, turns=0, tokens=ZERO_TOKENS,
                          spend_usd=0)
            engine_ledger.store_result(run, step="scope", visit=1,
                                       outcome="failed", **common)
            engine_ledger.store_result(run, step="scope", visit=2, **common)
            first, second = engine_ledger.replay(run / "events.jsonl")
            self.assertEqual(first["outcome"], "failed")
            self.assertNotIn("outcome", second)

    def test_a_failed_result_write_appends_no_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = new_run(tmp)
            with mock.patch.object(engine_ledger, "_write_result", side_effect=OSError("cut")):
                with self.assertRaises(OSError):
                    store(run)
            self.assertEqual((run / "events.jsonl").read_bytes(), b"")
            self.assertFalse((run / "results/scope.1.json").exists())

    def test_each_appended_line_is_fsynced_before_the_append_returns(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = new_run(tmp)
            real = os.fsync
            snapshots: list[bytes] = []

            def spy(fd):
                with open(run / "events.jsonl", "rb") as handle:
                    snapshots.append(handle.read())
                real(fd)

            example = EXAMPLES["step_entered"]
            with mock.patch("os.fsync", side_effect=spy):
                engine_ledger.append_event(run, example)
            self.assertIn(compact(example).encode(), snapshots)
            with mock.patch("os.fsync", side_effect=OSError("cut")):
                with self.assertRaises(OSError):
                    engine_ledger.append_event(run, EXAMPLES["step_entered"])

    def test_a_result_event_naming_an_absent_file_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = new_run(tmp)
            event = {**EXAMPLES["result_stored"], "visit": 2, "result": "results/scope.2.json"}
            with self.assertRaises(LedgerError):
                engine_ledger.append_event(run, event)
            self.assertEqual((run / "events.jsonl").read_bytes(), b"")

    def test_a_stored_result_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = new_run(tmp)
            store(run)
            with self.assertRaises(LedgerError):
                store(run, result={"verdict": "other"})
            self.assertEqual(json.loads((run / "results/scope.1.json").read_text()),
                             {"verdict": "ok"})
            self.assertEqual(len((run / "events.jsonl").read_text().splitlines()), 1)

    def test_a_stored_result_stages_its_event_before_the_result_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = new_run(tmp)
            seen: list[bool] = []
            real = engine_ledger._write_result

            def spy(path, document):
                seen.append(engine_ledger.staged_path(run, "scope", 1).exists())
                real(path, document)

            with mock.patch.object(engine_ledger, "_write_result", side_effect=spy):
                store(run, outcome="made", turns=3)
            self.assertEqual(seen, [True])
            (appended,) = engine_ledger.replay(run / "events.jsonl")
            self.assertEqual(engine_ledger.staged_event(run, "scope", 1), appended)

    def test_a_staged_event_a_cut_left_is_replaced_by_the_next_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = new_run(tmp)
            left = {**EXAMPLES["result_stored"], "step": "scope", "visit": 1,
                    "result": "results/scope.1.json", "at": "2026-11-21T16:00:00Z"}
            engine_ledger._write_staged(engine_ledger.staged_path(run, "scope", 1), left)
            store(run, outcome="made")
            (appended,) = engine_ledger.replay(run / "events.jsonl")
            self.assertEqual(appended["at"], "2026-11-21T16:02:40Z")
            self.assertEqual(engine_ledger.staged_event(run, "scope", 1), appended)

    def test_a_staged_event_of_another_visit_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = new_run(tmp)
            other = {**EXAMPLES["result_stored"], "step": "s", "visit": 2,
                     "result": "results/s.2.json"}
            engine_ledger._write_staged(engine_ledger.staged_path(run, "s", 1), other)
            with self.assertRaises(LedgerError) as raised:
                engine_ledger.staged_event(run, "s", 1)
            self.assertIn("s.1.event.json", str(raised.exception))
            self.assertIsNone(engine_ledger.staged_event(run, "s", 3))

    def test_the_ledger_module_imports_no_process_or_socket_module(self):
        tree = ast.parse((DELIVERY / "engine_ledger.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                imported = [node.module or ""]
            else:
                continue
            for module in imported:
                self.assertNotIn(module.split(".")[0], ("subprocess", "socket"))


FIXTURES = REPO_ROOT / "tests/fixtures/engine"
RUN = {"run": "1511-20261121T160231Z-a1b2", "project": "example/project", "issue": 1511}
ORPHAN_PROCESS = {"pid": 4343, "started": "2026-11-21T16:03:01Z", "step": "draft", "visit": 1}
STOP = {"name": "needs-owner", "need": "owner-decision"}


class SessionFileTest(unittest.TestCase):
    def test_a_session_file_is_stored_once_under_sessions(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = new_run(tmp)
            path = engine_ledger.store_session_file(run, "draft.1.json", b"{}")
            self.assertEqual(path, run / "sessions" / "draft.1.json")
            self.assertEqual(path.read_bytes(), b"{}")
            self.assertEqual(stat.S_IMODE((run / "sessions").stat().st_mode), 0o700)
            with self.assertRaises(LedgerError):
                engine_ledger.store_session_file(run, "draft.1.json", b"[]")
            self.assertEqual(path.read_bytes(), b"{}")
            for name in ("draft.1.resume.json", "draft.1.resume.prompt.md"):
                with self.subTest(name=name):
                    self.assertEqual(engine_ledger.store_session_file(run, name, b"x"),
                                     run / "sessions" / name)
            for name in ("../x.1.json", "draft.0.json", "draft.1.txt", "draft.1.resume.txt"):
                with self.subTest(name=name), self.assertRaises(LedgerError):
                    engine_ledger.store_session_file(run, name, b"x")
            self.assertEqual(sorted(p.name for p in (run / "sessions").iterdir()),
                             ["draft.1.json", "draft.1.resume.json", "draft.1.resume.prompt.md"])

    def test_continue_session_files_are_numbered_and_stored_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = new_run(tmp)
            for name in ("draft.1.continue-2.json", "draft.1.continue-2.prompt.md"):
                with self.subTest(name=name):
                    self.assertEqual(engine_ledger.store_session_file(run, name, b"x"),
                                     run / "sessions" / name)
            for name in ("draft.1.continue-2.json", "draft.1.continue.json",
                         "draft.1.continue-0.json", "draft.1.continue-2.txt"):
                with self.subTest(name=name), self.assertRaises(LedgerError):
                    engine_ledger.store_session_file(run, name, b"x")

    def test_creating_sessions_fsyncs_the_run_directory(self):
        synced: list[Path] = []
        real = engine_ledger._fsync_path

        def spy(path):
            synced.append(Path(path))
            real(path)

        with tempfile.TemporaryDirectory() as tmp:
            run = new_run(tmp)
            with mock.patch.object(engine_ledger, "_fsync_path", side_effect=spy):
                engine_ledger.store_session_file(run, "draft.1.system.md", b"x")
            self.assertIn(run, synced)
            self.assertIn(run / "sessions", synced)


def live(pid, started):
    return True


def dead(pid, started):
    return False


def never(pid, started):
    raise AssertionError("probe called")


def fixture_lines(name: str) -> list[bytes]:
    return (FIXTURES / name).read_bytes().splitlines(keepends=True)


def state(name: str, probe, *, extra: bytes = b"", lines: list[bytes] | None = None):
    data = b"".join(lines) if lines is not None else (FIXTURES / name).read_bytes()
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "events.jsonl"
        path.write_bytes(data + extra)
        return engine_ledger.fold(RUN, engine_ledger.replay(path), probe)


def expected(**members) -> dict:
    return {"run": RUN["run"], "project": RUN["project"], "issue": RUN["issue"],
            "engine": None, "engine_alive": False, "fanout": None, "answer_unread": None, "grants": [],
            "kept": None, **members}


class FoldTableTest(unittest.TestCase):
    def test_each_recorded_run_folds_to_its_expected_state(self):
        rows = [
            ("running.jsonl", live, expected(
                stage="setup", step="scope", wait=None, stop=None, done=False,
                last_event="2026-11-21T16:02:36Z",
                process={"pid": 4242, "started": "2026-11-21T16:02:36Z", "step": "scope",
                         "visit": 1}, alive=True)),
            ("running.jsonl", dead, expected(
                stage="setup", step="scope", wait=None, stop=None, done=False,
                last_event="2026-11-21T16:02:36Z",
                process={"pid": 4242, "started": "2026-11-21T16:02:36Z", "step": "scope",
                         "visit": 1}, alive=False)),
            ("waiting.jsonl", never, expected(
                stage="building", step="draft",
                wait={"since": "2026-11-21T16:03:02Z", "until": "2026-11-21T18:00:00Z",
                      "wait": "usage-limit"},
                stop=None, done=False, last_event="2026-11-21T16:03:02Z", process=None,
                alive=False)),
            ("stopped.jsonl", never, expected(
                stage="setup", step="scope", wait=None, stop=STOP, done=False,
                last_event="2026-11-21T16:02:41Z", process=None, alive=False)),
            ("continued.jsonl", never, expected(
                stage="building", step="draft", wait=None, stop=None, done=False,
                last_event="2026-11-21T16:09:01Z", process=None, alive=False)),
            ("done.jsonl", never, expected(
                stage="landing", step="children", wait=None, stop=None, done=True,
                last_event="2026-11-21T16:21:00Z", process=None, alive=False)),
            ("orphan.jsonl", live, expected(
                stage="building", step="draft", wait=None, stop=STOP, done=False,
                last_event="2026-11-21T16:05:00Z", process=ORPHAN_PROCESS, alive=True)),
            ("orphan.jsonl", dead, expected(
                stage="building", step="draft", wait=None, stop=STOP, done=False,
                last_event="2026-11-21T16:05:00Z", process=ORPHAN_PROCESS, alive=False)),
        ]
        for fixture, probe, want in rows:
            with self.subTest(fixture=fixture, probe=probe.__name__):
                got = engine_ledger.fold(RUN, engine_ledger.replay(FIXTURES / fixture), probe)
                self.assertEqual(got.as_json(), want)

    def test_an_open_process_stays_reported_after_done_and_after_another_steps_result(self):
        orphan = fixture_lines("orphan.jsonl")
        done_state = state("", live, lines=orphan,
                           extra=b'{"at":"2026-11-21T16:06:00Z","event":"run_done"}\n')
        self.assertIs(done_state.done, True)
        self.assertEqual(done_state.process, ORPHAN_PROCESS)
        self.assertIs(done_state.alive, True)
        other_result = fixture_lines("stopped.jsonl")[2]
        other = state("", live, lines=orphan[:2] + [other_result] + orphan[2:])
        self.assertEqual(other.process, ORPHAN_PROCESS)
        self.assertIs(other.alive, True)

    def test_a_continued_run_closes_its_open_wait(self):
        folded = state("waiting.jsonl", never,
                       extra=b'{"at":"2026-11-21T16:30:00Z","event":"run_continued","step":"draft"}\n')
        self.assertIsNone(folded.wait)
        self.assertEqual(folded.last_event, "2026-11-21T16:30:00Z")

    def test_no_events_fold_to_an_empty_state(self):
        folded = engine_ledger.fold(RUN, [], never)
        for member in ("stage", "step", "wait", "stop", "last_event", "process"):
            self.assertIsNone(getattr(folded, member), member)
        self.assertIs(folded.done, False)
        self.assertIs(folded.alive, False)

    def test_a_host_build_wait_after_an_engine_fault_keeps_the_stop(self):
        def at(kind, **members):
            return engine_ledger.validate_event({**EXAMPLES[kind], **members})
        faulted = [at("step_entered", step="scope", visit=1, stage="setup"),
                   at("stop_reached", step="scope", stop="engine-fault", need="retry")]
        waited = [*faulted, at("wait_started", wait="host-build", until=None), at("wait_ended", wait="host-build")]
        walked = [*faulted, at("step_entered", step="draft", visit=1, stage="building")]
        self.assertEqual(engine_ledger.fold(RUN, waited, never).stop["name"], "engine-fault")
        self.assertIsNone(engine_ledger.fold(RUN, walked, never).stop)

    def test_a_retired_superseded_stop_folds_its_reason_into_the_stop(self):
        head = "a" * 40
        retired = engine_ledger.validate_event({
            **EXAMPLES["stop_reached"], "stop": "superseded", "need": "nothing", "retired": "closed", "head": head})
        folded = engine_ledger.fold(RUN, [retired], never)
        self.assertEqual(folded.stop, {"name": "superseded", "need": "nothing", "retired": "closed"})
        for reason in ("done", "", 1):
            with self.subTest(reason=reason), self.assertRaises(engine_ledger.LedgerError):
                engine_ledger.validate_event({**EXAMPLES["stop_reached"], "retired": reason})

    def test_a_host_build_wait_shows_its_place_and_an_age_that_grows_with_the_clock(self):
        since = "2026-11-21T16:00:00Z"
        started = NOW.replace(minute=0, second=0)

        def state(wait):
            events = [] if wait is None else [{**EXAMPLES["wait_started"], "at": since, "wait": wait,
                                               "until": None if wait == "host-build" else AT}]
            return engine_ledger.fold(RUN, [engine_ledger.validate_event(e) for e in events], never)

        build = state("host-build")
        waiters = [build_slot.verify_queue.Waiter(1, False, None, "ahead"), build_slot.verify_queue.Waiter(2, False, None, build.run)]
        with mock.patch.object(build_slot, "line", return_value=waiters) as line:
            for seconds in (5, 9):
                viewed = build_slot.wait_view(build, started + timedelta(seconds=seconds))
                self.assertEqual(viewed.wait, {**build.wait, "place": 2, "activation_ahead": False, "seconds": seconds})
            line.assert_called_with()
            self.assertEqual(build_slot.wait_view(build, started).wait["seconds"], 0)
            self.assertNotIn("place", build.wait)  # the recorded state is not changed
            for other in (state("usage-limit"), state(None)):
                self.assertIs(build_slot.wait_view(other, started + timedelta(seconds=5)), other)
        with mock.patch.object(build_slot, "place", return_value=None):
            self.assertIsNone(build_slot.wait_view(build, started).wait["place"])

    def test_the_fold_reads_no_file_and_no_clock(self):
        events = engine_ledger.replay(FIXTURES / "orphan.jsonl")

        def refuse(*args, **kwargs):
            raise AssertionError("the fold touched a file, process or clock")

        with mock.patch("builtins.open", refuse), mock.patch("os.open", refuse), \
                mock.patch("os.kill", refuse), mock.patch("time.time", refuse):
            folded = engine_ledger.fold(RUN, events, live)
        self.assertEqual(folded.as_json(), expected(
            stage="building", step="draft", wait=None, stop=STOP, done=False,
            last_event="2026-11-21T16:05:00Z", process=ORPHAN_PROCESS, alive=True))


HOLDER = {"pid": 4242, "started": "2026-11-21T16:00:00Z"}
T0 = "2026-11-21T16:00:00Z"


def fan_out_events(*, then_entered: bool = False) -> list[dict]:
    raw = [
        {"at": T0, "event": "step_entered", "step": "tasks", "visit": 1, "stage": "building"},
        {"at": T0, "event": "call", "step": "tasks", "visit": 1,
         "child": "1511-20261121T160000Z-ab12", "index": 0, "items": 3},
        {"at": T0, "event": "call", "step": "tasks", "visit": 1,
         "child": "1511-20261121T160001Z-cd34", "index": 1, "items": 3},
    ]
    if then_entered:
        raw.append({"at": T0, "event": "step_entered", "step": "review", "visit": 1,
                    "stage": "final review"})
    return [engine_ledger.validate_event(event) for event in raw]


class FoldTest(unittest.TestCase):
    KEPT = {"step": "checks", "visit": 1, "minutes": 24}

    def test_the_latest_reload_event_that_kept_a_round_is_the_status_kept(self):
        def at(kind, **members):
            return engine_ledger.validate_event({**EXAMPLES[kind], **members})
        before = [at("step_entered", step="checks", visit=1, stage="building")]
        self.assertIsNone(engine_ledger.fold(RUN, before, never).as_json()["kept"])
        reloading = before + [at("engine_reloading", kept=self.KEPT)]
        self.assertEqual(engine_ledger.fold(RUN, reloading, never).as_json()["kept"], self.KEPT)
        later = {"step": "read", "visit": 2, "minutes": 0}
        reloaded = reloading + [at("run_reloaded", kept=later)]
        self.assertEqual(engine_ledger.fold(RUN, reloaded, never).as_json()["kept"], later)
        bare = reloaded + [at("engine_reloading")]
        self.assertEqual(engine_ledger.fold(RUN, bare, never).as_json()["kept"], later)

    def test_a_kept_member_that_is_not_a_step_visit_and_whole_minutes_is_refused(self):
        for kind in ("engine_reloading", "run_reloaded"):
            for bad in ({**self.KEPT, "minutes": 1.5}, {**self.KEPT, "minutes": "24"}, {**self.KEPT, "minutes": -1},
                        {**self.KEPT, "minutes": True}, {**self.KEPT, "visit": 0}, {**self.KEPT, "step": "no such"},
                        {"step": "checks", "visit": 1}, {**self.KEPT, "extra": 1}, "checks"):
                with self.subTest(kind=kind, bad=bad), self.assertRaises(LedgerError):
                    engine_ledger.validate_event({**EXAMPLES[kind], "kept": bad})


class SessionsFoldTest(unittest.TestCase):
    def test_the_fold_keeps_each_session_the_run_started_once_in_order(self):
        def at(kind, **members):
            return engine_ledger.validate_event({**EXAMPLES[kind], **members})
        events = [at("step_entered", step="plan", visit=1, stage="planning"),
                  at("session_starting", step="plan", visit=1, session="s1"),
                  at("session_resuming", step="plan", visit=1, session="s1", attempt=2),
                  at("session_answered", step="plan", visit=1, session="s1", attempt=2),
                  at("step_entered", step="build", visit=1, stage="building"),
                  at("session_starting", step="build", visit=1, session="s2")]
        got = engine_ledger.fold(RUN, events, never)
        self.assertEqual(got.sessions, ("s1", "s2"))
        self.assertNotIn("sessions", got.as_json())


class HolderFoldTest(unittest.TestCase):
    def test_the_fold_reports_the_engine_holder_and_the_newest_fan_out(self):
        got = engine_ledger.fold(RUN, fan_out_events(), live, holder=HOLDER).as_json()
        self.assertEqual(got["engine"], HOLDER)
        self.assertIs(got["engine_alive"], True)
        self.assertEqual(got["fanout"], {"task": 2, "tasks": 3})

    def test_a_step_entered_after_a_fan_out_clears_it(self):
        got = engine_ledger.fold(RUN, fan_out_events(then_entered=True), live, holder=HOLDER)
        self.assertIsNone(got.as_json()["fanout"])

    def test_no_holder_reports_no_engine_and_calls_no_probe(self):
        got = engine_ledger.fold(RUN, fan_out_events(), never).as_json()
        self.assertIsNone(got["engine"])
        self.assertIs(got["engine_alive"], False)

    def test_a_dead_holder_reads_engine_not_alive(self):
        got = engine_ledger.fold(RUN, fan_out_events(), dead, holder=HOLDER).as_json()
        self.assertIs(got["engine_alive"], False)
        self.assertEqual(got["engine"], HOLDER)


class ReadHolderTest(unittest.TestCase):
    def test_read_holder_reads_the_lock_document_without_locking(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            self.assertIsNone(engine_ledger.read_holder(run_dir))
            self.assertFalse((run_dir / "lock").exists())
            (run_dir / "lock").write_text('{"pid":4242,"started":"2026-11-21T16:00:00Z"}')
            with mock.patch("fcntl.flock", side_effect=AssertionError("locked")):
                self.assertEqual(engine_ledger.read_holder(run_dir), HOLDER)
                for text in ("", '{"pid":true,"started":"2026-11-21T16:00:00Z"}',
                             '{"pid":0,"started":"2026-11-21T16:00:00Z"}',
                             '{"pid":1,"started":"x"}', "{not json"):
                    with self.subTest(text=text):
                        (run_dir / "lock").write_text(text)
                        self.assertIsNone(engine_ledger.read_holder(run_dir))

    def test_the_holder_file_is_the_engines_lock(self):
        self.assertEqual(engine_ledger.HOLDER_FILE, engine_shell.LOCK_NAME)

    def test_parse_event_line_refuses_what_replay_refuses(self):
        with self.assertRaises(LedgerError):
            engine_ledger.parse_event_line(
                b'{"at":"2026-11-21T16:00:00Z","event":"run_done","event":"run_done"}')
        self.assertEqual(
            engine_ledger.parse_event_line(b'{"at":"2026-11-21T16:00:00Z","event":"run_done"}'),
            {"at": T0, "event": "run_done"})
        with self.assertRaises(LedgerError):
            engine_ledger.parse_event_line(b'{"at":"\xff","event":"run_done"}')


class ReplayTest(unittest.TestCase):
    def test_a_file_cut_mid_line_folds_like_the_file_without_that_line(self):
        stopped = (FIXTURES / "stopped.jsonl").read_bytes()
        torn = (FIXTURES / "torn.jsonl").read_bytes()
        self.assertTrue(torn.startswith(stopped))
        self.assertFalse(torn.endswith(b"\n"))
        self.assertEqual(engine_ledger.replay(FIXTURES / "torn.jsonl"),
                         engine_ledger.replay(FIXTURES / "stopped.jsonl"))
        self.assertEqual(
            engine_ledger.fold(RUN, engine_ledger.replay(FIXTURES / "torn.jsonl"), live),
            engine_ledger.fold(RUN, engine_ledger.replay(FIXTURES / "stopped.jsonl"), live))

    def test_a_complete_last_line_without_a_newline_is_dropped(self):
        folded = state("stopped.jsonl", never,
                       extra=b'{"at":"2026-11-21T16:09:00Z","event":"run_continued","step":"draft"}')
        self.assertEqual(folded.stop, STOP)

    def test_the_fold_puts_answerable_false_on_the_stop(self):
        lines = fixture_lines("stopped.jsonl")
        declared = [*lines[:-1], b'{"answerable":false,"at":"2026-11-21T16:02:41Z","event":"stop_reached",'
                    b'"need":"owner-decision","step":"scope","stop":"needs-owner"}\n']

        self.assertEqual(state("stopped.jsonl", never, lines=declared).stop, {**STOP, "answerable": False})
        self.assertEqual(state("stopped.jsonl", never).stop, STOP)

    def test_a_malformed_middle_line_is_refused(self):
        first, second = fixture_lines("stopped.jsonl")[:2]
        bad_lines = [
            b"not json\n",
            b'{"at":"2026-11-21T16:02:31Z","event":"bogus"}\n',
            b'{"at":"2026-11-21T16:02:31Z","event":"step_entered","stage":"setup",'
            b'"step":"scope","step":"scope","visit":1}\n',
        ]
        for bad in bad_lines:
            with self.subTest(bad=bad), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "events.jsonl"
                path.write_bytes(first + bad + second)
                with self.assertRaises(LedgerError) as caught:
                    engine_ledger.replay(path)
                self.assertIn("line 2", str(caught.exception))

    def test_an_empty_file_is_no_events_and_an_absent_file_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            with self.assertRaises(LedgerError):
                engine_ledger.replay(path)
            path.write_bytes(b"")
            self.assertEqual(engine_ledger.replay(path), [])


class ProbeTest(unittest.TestCase):
    def test_process_alive_reads_os_kill(self):
        self.assertIs(engine_ledger.process_alive(os.getpid(), ""), True)
        self.assertIs(engine_ledger.process_alive(0, ""), False)
        self.assertIs(engine_ledger.process_alive(-1, ""), False)
        for error, answer in ((ProcessLookupError, False), (PermissionError, True),
                              (OverflowError, False)):
            with self.subTest(error=error.__name__):
                with mock.patch("os.kill", side_effect=error):
                    self.assertIs(engine_ledger.process_alive(4242, ""), answer)


RUN_FIXTURE = FIXTURES / "runs" / "1511-20261121T160231Z-a1b2"
RUN_ID = RUN_FIXTURE.name


def home_with(tmp: str, *run_dirs: Path) -> Path:
    root = Path(tmp) / ".agents" / "state" / "engine" / "runs"
    root.mkdir(parents=True)
    for run_dir in run_dirs:
        copied = root / run_dir.name
        shutil.copytree(run_dir, copied)
        os.chmod(copied, 0o700)
    return root


def sibling_run(tmp: str, name: str, *, events: str | None = None, **members) -> Path:
    """A copy of the fixture run named `name` with `run.json` members replaced."""
    path = Path(tmp) / "variants" / name
    shutil.copytree(RUN_FIXTURE, path)
    document = json.loads((path / "run.json").read_text())
    document.update(members, run=name)
    (path / "run.json").write_text(compact(document))
    if events is not None:
        shutil.copyfile(FIXTURES / events, path / "events.jsonl")
    return path


def tree_digest(root: Path) -> list:
    entries = []
    for directory, names, files in os.walk(root):
        for name in [""] + names + files:
            path = Path(directory) / name if name else Path(directory)
            info = path.lstat()
            digest = None if stat.S_ISDIR(info.st_mode) else \
                hashlib.sha256(path.read_bytes()).hexdigest()
            entries.append((str(path.relative_to(root)), info.st_mode, info.st_mtime_ns, digest))
    return sorted(set(entries))


def run_status(home: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "agent_tools.delivery.engine", "status", *args],
                          env={**os.environ, "HOME": str(home)}, capture_output=True,
                          text=True, timeout=60)


def main_status(home: str, *argv: str):
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.dict(os.environ, {"HOME": str(home)}), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = engine.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class StatusTest(unittest.TestCase):
    def test_status_prints_exactly_the_fold_and_changes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = home_with(tmp, RUN_FIXTURE)
            before = tree_digest(Path(tmp) / ".agents")
            result = run_status(tmp, "1511")
            run_dir = root / RUN_ID
            fold = engine_ledger.fold(
                engine_ledger.read_run(run_dir),
                engine_ledger.replay(run_dir / "events.jsonl"),
                engine_ledger.process_alive,
                engine_ledger.read_holder(run_dir))
            expected = compact({**fold.as_json(), "strays": []})
            self.assertEqual((result.returncode, result.stderr), (0, ""))
            self.assertEqual(result.stdout, expected)
            printed = json.loads(result.stdout)
            self.assertEqual((printed["stage"], printed["step"]), ("setup", "scope"))
            self.assertEqual(printed["stop"], STOP)
            self.assertEqual(printed["strays"], [])
            self.assertEqual(tree_digest(Path(tmp) / ".agents"), before)

    def test_status_shows_each_landing_grant_and_who_gave_it(self):
        stop = {"event": "stop_reached", "step": "land", "stop": "checks", "need": "owner-decision"}
        lines = [{"event": "step_entered", "at": "2026-11-21T16:02:31Z", "stage": "landing", "step": "land", "visit": 1},
                 {**stop, "at": "2026-11-21T16:03:00Z"},
                 {"event": "run_continued", "at": "2026-11-21T16:04:00Z", "step": "land-answer",
                  "answer": "fix it", "grant": {"by": "owner"}},
                 {"event": "run_continued", "at": "2026-11-21T16:05:00Z", "step": "land"},
                 {**stop, "stop": "land", "at": "2026-11-21T16:06:00Z"},
                 {"event": "run_continued", "at": "2026-11-21T16:07:00Z", "step": "land-answer",
                  "answer": "again", "grant": {"by": "lead"}}]
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = sibling_run(tmp, RUN_ID)
            (run_dir / "events.jsonl").write_text("".join(compact(line) for line in lines), encoding="utf-8")
            home_with(tmp, run_dir)
            result = run_status(tmp, "1511")
            self.assertEqual((result.returncode, result.stderr), (0, ""))
            self.assertEqual(json.loads(result.stdout)["grants"],
                             [{"by": "owner", "stop": "checks", "at": "2026-11-21T16:04:00Z"},
                              {"by": "lead", "stop": "land", "at": "2026-11-21T16:07:00Z"}])
        plain = {**EXAMPLES["run_continued"], "step": "land-answer", "answer": "x"}
        self.assertEqual(engine_ledger.validate_event({**plain, "grant": {"by": "lead"}})["grant"], {"by": "lead"})
        for bad in ({"by": "stranger"}, {"by": "owner", "x": 1}, {}, "owner", {"by": None}):
            with self.subTest(grant=bad), self.assertRaises(LedgerError):
                engine_ledger.validate_event({**plain, "grant": bad})

    def test_status_reports_the_lock_holder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = home_with(tmp, RUN_FIXTURE)
            holder = {"pid": os.getpid(), "started": "2026-11-21T16:00:00Z"}
            held = engine_ledger.take_run_lock(root / RUN_ID, holder["started"])
            self.addCleanup(os.close, held)
            code, out, err = main_status(tmp, "status", "1511")
            self.assertEqual((code, err), (0, ""))
            printed = json.loads(out)
            self.assertEqual(printed["engine"], holder)
            self.assertIs(printed["engine_alive"], True)

    def test_status_reads_a_faulted_run_at_engine_fault_and_a_crashed_one_stopped_without_a_record(self):
        fault = "no value for 'full-mark.began_from'"
        for events, want in (("faulted.jsonl", {"name": "engine-fault", "need": "retry", "fault": fault}),
                             ("crashed.jsonl", {"name": "no-record", "need": "retry"})):
            with self.subTest(events=events), tempfile.TemporaryDirectory() as tmp:
                newer = sibling_run(tmp, "1511-20261122T090000Z-zzzz", events=events)
                home_with(tmp, RUN_FIXTURE, newer)
                code, out, err = main_status(tmp, "status", "1511")
                self.assertEqual((code, err), (0, ""))
                printed = json.loads(out)
                self.assertEqual(printed["run"], "1511-20261122T090000Z-zzzz")
                self.assertEqual(printed["stop"], want)
                self.assertIs(printed["done"], False)
                self.assertEqual(printed["step"], "full-reprove")

    def test_status_shows_a_live_engine_walking_on_past_a_fault_and_a_crash_shape_as_running(self):
        for events in ("faulted.jsonl", "crashed.jsonl"):
            with self.subTest(events=events), tempfile.TemporaryDirectory() as tmp:
                newer = sibling_run(tmp, "1511-20261122T090000Z-zzzz", events=events)
                root = home_with(tmp, RUN_FIXTURE, newer)
                held = engine_ledger.take_run_lock(root / newer.name, "2026-11-21T16:05:00Z")
                self.addCleanup(os.close, held)
                code, out, err = main_status(tmp, "status", "1511")
                self.assertEqual((code, err), (0, ""))
                printed = json.loads(out)
                self.assertIsNone(printed["stop"])
                self.assertIs(printed["engine_alive"], True)

    def test_a_lock_file_nobody_holds_is_no_engine_though_its_pid_names_a_live_process(self):
        for events, want in (("crashed.jsonl", {"name": "no-record", "need": "retry"}),
                             ("faulted.jsonl", {"name": "engine-fault", "need": "retry",
                                                "fault": "no value for 'full-mark.began_from'"})):
            with self.subTest(events=events), tempfile.TemporaryDirectory() as tmp:
                newer = sibling_run(tmp, "1511-20261122T090000Z-zzzz", events=events)
                (newer / "lock").write_text(json.dumps({"pid": os.getpid(), "started": "2026-11-21T16:05:00Z"}))
                home_with(tmp, RUN_FIXTURE, newer)
                code, out, err = main_status(tmp, "status", "1511")
                self.assertEqual((code, err), (0, ""))
                printed = json.loads(out)
                self.assertEqual(printed["stop"], want)
                self.assertIs(printed["engine_alive"], False)

    def test_status_shows_the_fault_while_the_faulting_process_own_lock_names_a_live_pid(self):
        with tempfile.TemporaryDirectory() as tmp:
            newer = sibling_run(tmp, "1511-20261122T090000Z-zzzz", events="faulted.jsonl")
            root = home_with(tmp, RUN_FIXTURE, newer)
            held = engine_ledger.take_run_lock(root / newer.name, "2026-11-21T16:02:31Z")
            self.addCleanup(os.close, held)
            code, out, err = main_status(tmp, "status", "1511")
            self.assertEqual((code, err), (0, ""))
            printed = json.loads(out)
            self.assertEqual(printed["stop"], {"name": "engine-fault", "need": "retry",
                                               "fault": "no value for 'full-mark.began_from'"})
            self.assertIs(printed["engine_alive"], True)

    def test_a_done_or_stopped_run_reads_as_it_folds(self):
        with tempfile.TemporaryDirectory() as tmp:
            newer = sibling_run(tmp, "1511-20261122T090000Z-zzzz", events="done.jsonl")
            home_with(tmp, newer)
            code, out, err = main_status(tmp, "status", "1511")
            printed = json.loads(out)
            self.assertEqual((code, err, printed["done"], printed["stop"]), (0, "", True, None))
        with tempfile.TemporaryDirectory() as tmp:
            home_with(tmp, RUN_FIXTURE)
            printed = json.loads(main_status(tmp, "status", "1511")[1])
            self.assertEqual(printed["stop"], STOP)

    def test_status_with_no_run_prints_null_and_creates_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = run_status(tmp, "1511")
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stdout, '{"issue":1511,"run":null}\n')
            self.assertEqual(result.stderr, "")
            self.assertFalse((Path(tmp) / ".agents").exists())

    def test_status_reads_the_newest_run_of_the_issue(self):
        with tempfile.TemporaryDirectory() as tmp:
            newer = sibling_run(tmp, "1511-20261122T090000Z-zzzz", events="continued.jsonl")
            other = sibling_run(tmp, "1512-20261123T000000Z-aaaa", issue=1512)
            home_with(tmp, RUN_FIXTURE, newer, other)
            code, out, err = main_status(tmp, "status", "1511")
            self.assertEqual((code, err), (0, ""))
            printed = json.loads(out)
            self.assertEqual(printed["run"], "1511-20261122T090000Z-zzzz")
            self.assertEqual(printed["step"], "draft")

    def test_runs_of_two_projects_need_a_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            other = sibling_run(tmp, "1511-20261122T090000Z-zzzz", project="example/other")
            home_with(tmp, RUN_FIXTURE, other)
            code, out, err = main_status(tmp, "status", "1511")
            self.assertEqual((code, out), (2, ""))
            self.assertEqual(len(err.splitlines()), 1)
            code, out, err = main_status(tmp, "status", "1511", "--project", "example/project")
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(json.loads(out)["run"], RUN_ID)

    def test_a_run_json_project_of_the_wrong_type_is_a_refusal_not_a_traceback(self):
        for project in (["x"], {"a": 1}, 1):
            for extra in ((), ("--project", "example/project")):
                with self.subTest(project=project, extra=extra), \
                        tempfile.TemporaryDirectory() as tmp:
                    odd = sibling_run(tmp, "1511-20261122T090000Z-zzzz", project=project)
                    home_with(tmp, RUN_FIXTURE, odd)
                    result = run_status(tmp, "1511", *extra)
                    self.assertEqual((result.returncode, result.stdout), (2, ""))
                    self.assertEqual(len(result.stderr.splitlines()), 1)

    def test_a_bad_status_argument_is_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            home_with(tmp, RUN_FIXTURE)
            for argv in (["status"], ["status", "abc"], ["status", "0"],
                         ["status", "1511", "--bogus"]):
                with self.subTest(argv=argv):
                    code, out, err = main_status(tmp, *argv)
                    self.assertEqual((code, out), (2, ""))
                    self.assertEqual(len(err.splitlines()), 1)
        with tempfile.TemporaryDirectory() as tmp:
            first, second = fixture_lines("stopped.jsonl")[:2]
            corrupt = sibling_run(tmp, RUN_ID)
            (corrupt / "events.jsonl").write_bytes(first + b"not json\n" + second)
            home_with(tmp, corrupt)
            code, out, err = main_status(tmp, "status", "1511")
            self.assertEqual((code, out), (2, ""))
            self.assertEqual(len(err.splitlines()), 1)
            self.assertIn("line 2", err)


class ReportsTest(unittest.TestCase):
    def test_a_report_stored_twice_for_the_same_wait_is_listed_once_and_a_different_one_after_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = new_run(tmp)
            for visit, report in ((1, "waited 3 minutes"), (2, "waited 3 minutes"), (3, "waited 5 minutes")):
                store(run, visit=visit, result={"report": report})
            found = engine_ledger.reports(run, lambda path: json.loads(path.read_text()))
            self.assertEqual(found, ["waited 3 minutes", "waited 5 minutes"])


class ReviewDefectsTest(unittest.TestCase):
    def test_an_append_after_a_torn_tail_cuts_the_tail_and_replays(self):
        stopped = (FIXTURES / "stopped.jsonl").read_bytes()
        for tail in (b'{"at":"2026-11-21T16:09:00Z","event":"run_contin', b"{"):
            with self.subTest(tail=tail), tempfile.TemporaryDirectory() as tmp:
                run = new_run(tmp)
                (run / "events.jsonl").write_bytes(stopped + tail)
                event = {"event": "run_continued", "at": "2026-11-21T16:10:00Z", "step": "scope"}
                engine_ledger.append_event(run, event)
                self.assertEqual((run / "events.jsonl").read_bytes(), stopped + compact(event).encode())
                self.assertEqual(engine_ledger.replay(run / "events.jsonl"),
                                 engine_ledger.replay(FIXTURES / "stopped.jsonl") + [event])
        with tempfile.TemporaryDirectory() as tmp:
            run = new_run(tmp)
            (run / "events.jsonl").write_bytes(b'{"at":"2026')
            engine_ledger.append_event(run, EXAMPLES["run_done"])
            self.assertEqual((run / "events.jsonl").read_bytes(), compact(EXAMPLES["run_done"]).encode())

    def test_a_concurrent_append_never_loses_an_acknowledged_event_to_a_torn_tail_cut(self):
        stopped = (FIXTURES / "stopped.jsonl").read_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            run = new_run(tmp)
            (run / "events.jsonl").write_bytes(stopped + b'{"at":"2026-11-21T16:09:00Z","event":"run_contin')
            first = {"event": "run_continued", "at": "2026-11-21T16:10:00Z", "step": "scope"}
            second = {"event": "run_done", "at": "2026-11-21T16:11:00Z"}
            real_truncate = os.ftruncate
            outcome = []

            def writer_a():
                engine_ledger.append_event(run, first)
                outcome.append("acknowledged")

            threads = []

            def truncate_while_a_appends(descriptor, length):
                # Only the first (writer B's) cut is interrupted by writer A.
                if not threads:
                    threads.append(threading.Thread(target=writer_a))
                    threads[0].start()
                    threads[0].join(timeout=1)
                real_truncate(descriptor, length)

            with mock.patch.object(os, "ftruncate", side_effect=truncate_while_a_appends):
                engine_ledger.append_event(run, second)
            for thread in threads:
                thread.join(timeout=10)
            self.assertEqual(outcome, ["acknowledged"])
            self.assertCountEqual(engine_ledger.replay(run / "events.jsonl"),
                                  engine_ledger.replay(FIXTURES / "stopped.jsonl") + [first, second])

    def test_a_symlinked_entry_procedure_inside_the_directory_is_copied_under_its_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "procedures"
            shutil.copytree(PROCEDURES, source)
            (source / "alias.json").symlink_to("toy.json")
            run = new_run(tmp, procedure="alias", procedures_dir=source, root=Path(tmp) / "runs")
            copied = run / "procedure" / "alias.json"
            self.assertFalse(copied.is_symlink())
            self.assertEqual(copied.read_bytes(), (source / "toy.json").read_bytes())
            sums = (run / "procedure/SHA256SUMS").read_text(encoding="utf-8")
            self.assertIn(f"{hashlib.sha256(copied.read_bytes()).hexdigest()}  alias.json\n", sums)

    def test_an_entry_procedure_that_resolves_outside_the_directory_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "procedures"
            shutil.copytree(PROCEDURES, source)
            outside = Path(tmp) / "outside.json"
            outside.write_bytes((source / "toy.json").read_bytes())
            (source / "alias.json").symlink_to(outside)
            with self.assertRaises(LedgerError):
                new_run(tmp, procedure="alias", procedures_dir=source, root=Path(tmp) / "runs")
            self.assertFalse((Path(tmp) / "runs").exists())

    def test_a_second_writer_never_replaces_a_stored_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = new_run(tmp)
            store(run)
            with mock.patch("os.path.lexists", return_value=False):
                with self.assertRaises(LedgerError):
                    store(run, result={"verdict": "other"})
            self.assertEqual(json.loads((run / "results/scope.1.json").read_text()),
                             {"verdict": "ok"})
            self.assertEqual(len((run / "events.jsonl").read_text().splitlines()), 1)
            self.assertEqual(sorted(p.name for p in (run / "results").iterdir()),
                             ["scope.1.event.json", "scope.1.json"])

    def test_a_second_writer_of_a_visit_waits_for_the_first_and_never_replaces_its_staged_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = new_run(tmp)
            real = engine_ledger._write_result
            raced: list[threading.Thread] = []
            failures: list[LedgerError] = []

            def second() -> None:
                try:
                    store(run, result={"verdict": "other"}, at="2026-11-21T16:09:09Z", outcome="loser")
                except LedgerError as error:
                    failures.append(error)

            def spy(path, document):
                if not raced:  # the first writer, staged and not yet published: a second writer arrives
                    raced.append(threading.Thread(target=second))
                    raced[0].start()
                    raced[0].join(1.0)
                real(path, document)

            with mock.patch.object(engine_ledger, "_write_result", side_effect=spy):
                store(run, outcome="winner")
            raced[0].join(30)

            self.assertFalse(raced[0].is_alive())
            self.assertEqual(len(failures), 1)
            (appended,) = engine_ledger.replay(run / "events.jsonl")
            self.assertEqual(appended["outcome"], "winner")
            self.assertEqual(engine_ledger.staged_event(run, "scope", 1), appended)
            self.assertEqual(json.loads((run / "results/scope.1.json").read_text()), {"verdict": "ok"})

    def test_a_writer_uses_its_own_temporary_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = new_run(tmp)
            foreign = run / "results" / ".scope.1.json.tmp"
            foreign.write_bytes(b"another writer pending")
            store(run)
            self.assertEqual(foreign.read_bytes(), b"another writer pending")
            self.assertEqual(json.loads((run / "results/scope.1.json").read_text()),
                             {"verdict": "ok"})

    def test_runs_of_one_second_are_ordered_by_creation_not_by_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = new_run(tmp, token="zzzz")
            second = new_run(tmp, token="aaaa")
            self.assertEqual([engine_ledger.read_run(p)["sequence"] for p in (first, second)],
                             [1, 2])
            self.assertEqual(engine_ledger.find_runs(Path(tmp), 1511, None), [first, second])
            self.assertEqual(engine_ledger.find_run(Path(tmp), 1511, None), second)

    def test_a_refusal_before_publication_leaves_no_run_and_no_temporary_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            staged: list[Path] = []

            def refuse(path):
                staged.append(path)
                raise RuntimeError("refused")

            with self.assertRaises(RuntimeError):
                new_run(tmp, before_publish=refuse)
            self.assertTrue(staged[0].name.endswith(".tmp"))
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_creating_the_runs_hierarchy_fsyncs_each_parent_of_a_new_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "a" / "b" / "runs"
            synced: list[Path] = []
            real = engine_ledger._fsync_path

            def spy(path):
                synced.append(Path(path))
                real(path)

            with mock.patch.object(engine_ledger, "_fsync_path", side_effect=spy):
                new_run(tmp, root=root)
            for parent in (Path(tmp), Path(tmp) / "a", Path(tmp) / "a" / "b", root):
                self.assertIn(parent, synced)

    def test_the_fold_reports_the_last_unresolved_process_when_a_later_visit_resolves(self):
        first = {**EXAMPLES["process_started"], "step": "scope", "pid": 11}
        second = {**EXAMPLES["process_started"], "step": "draft", "pid": 22}
        stored = {**EXAMPLES["result_stored"], "step": "draft", "result": "results/draft.1.json"}
        probed = []

        def probe(pid, started):
            probed.append(pid)
            return True

        folded = engine_ledger.fold(RUN, [first, second, stored], probe)
        self.assertEqual(folded.process, {"pid": 11, "started": AT, "step": "scope", "visit": 1})
        self.assertIs(folded.alive, True)
        self.assertEqual(probed, [11])
        done = engine_ledger.fold(RUN, [first, second, stored,
                                        {**stored, "step": "scope", "result": "results/scope.1.json"}],
                                  never)
        self.assertIsNone(done.process)

    def test_a_run_json_whose_run_is_not_its_directory_name_is_refused(self):
        for recorded in (None, 7, "1511-20261121T160231Z-zzzz"):
            with self.subTest(recorded=recorded), tempfile.TemporaryDirectory() as tmp:
                run = sibling_run(tmp, RUN_ID)
                document = json.loads((run / "run.json").read_text())
                document["run"] = recorded
                (run / "run.json").write_text(compact(document))
                with self.assertRaises(LedgerError):
                    engine_ledger.read_run(run)
                home_with(tmp, run)
                code, out, err = main_status(tmp, "status", "1511")
                self.assertEqual((code, out), (2, ""))
                self.assertEqual(len(err.splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
