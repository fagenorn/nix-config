"""Contract tests for the migration of a run's procedure copy (`agent_tools.delivery.engine_migrate`).

A run directory is built from copies of the shipped procedures: the older copy leaves `landing pull`'s
`closed` outcome unmapped in `land-attempt`, which the active commands refuse.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from agent_tools.delivery import engine_check, engine_core, engine_ledger, engine_migrate, engine_rounds, engine_shell
from agent_tools.delivery.engine_commands import CommandTable
from tests.engine_look_support import DELIVERED, ended, events_of
from tests.engine_route_walk import UNANSWERED
from tests.guard_policy_world import install_platform_manifest_in_environ
from tests.land_ledger_support import LedgerMaker
from tests.test_engine_continue_sync import stopped
from tests.test_engine_outline_route_steps import BUILD_PREFLIGHT, BUILT
from tests.test_engine_verify_checks_continue import stopped_delivery

TIER = "integration"  # every case runs the procedure check as a process

setUpModule = install_platform_manifest_in_environ

PROCEDURES = Path(__file__).resolve().parents[1] / "python/agent_tools/delivery/procedures"
ROLES = Path(__file__).resolve().parents[1] / "home/common/claude-code/agents"
INPUTS = {"holder": "host/run", "issue": 7, "repo": "owner/repo", "repo_root": "/work"}
NOW = "2026-11-29T00:00:00Z"
NO_TOKENS = {"input": 0, "cache_write": 0, "cache_read": 0, "output": 0}


def sums_digest(directory: Path) -> str:
    """The sha256 of the `SHA256SUMS` a copy of `directory`'s procedures would hold, computed from the files."""
    lines = "".join(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
                    for path in sorted(directory.iterdir()) if path.suffix in (".json", ".md"))
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()


def snapshot(directory: Path) -> dict[str, bytes]:
    return {str(path.relative_to(directory)): path.read_bytes()
            for path in sorted(directory.rglob("*")) if path.is_file()}


class MigrateTest(LedgerMaker, unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="engine-migrate-"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.table = CommandTable({}, {}, str(self.base))
        home = self.base / "home"  # the roles a run's agent steps read
        (home / ".claude/agents").mkdir(parents=True)
        for role in ("planner", "implementer", "reviewer", "reviewer-lite"):
            shutil.copy(ROLES / f"{role}.md", home / ".claude/agents" / f"{role}.md")
        patched = mock.patch.dict(os.environ, {"HOME": str(home)})
        patched.start()
        self.addCleanup(patched.stop)

    def procedures(self, name: str, edit=None) -> Path:
        directory = self.base / name
        shutil.copytree(PROCEDURES, directory)
        if edit is not None:
            edit(directory)
        return directory

    @staticmethod
    def older_edit(directory: Path) -> None:
        document = json.loads((directory / "land-attempt.json").read_text(encoding="utf-8"))
        for item in document["steps"]:
            if item["id"] in ("find-pull", "opened"):
                del item["on"]["closed"]
        (directory / "land-attempt.json").write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")

    def older(self) -> Path:
        return self.procedures("older", self.older_edit)

    def run_of(self, procedures: Path) -> Path:
        return engine_ledger.create_run(
            project="project", issue=7, procedure="deliver", procedures_dir=procedures,
            platform_revision="revision", host="host", inputs=INPUTS,
            now=datetime(2026, 11, 29, tzinfo=timezone.utc), token="abcd", root=self.base / "runs")

    def test_a_copy_the_active_commands_refuse_is_migrated_with_both_digests_and_its_changed_steps(self):
        older, source = self.older(), self.procedures("source")
        run = self.run_of(older)
        before = snapshot(run / "procedure")
        from_digest = hashlib.sha256(before["SHA256SUMS"]).hexdigest()

        result = engine_migrate.migrate(run, source, self.table)

        to_digest = sums_digest(source)
        self.assertEqual(result, engine_migrate.Migrated(
            from_digest, to_digest, ("land-attempt/find-pull", "land-attempt/opened")))
        self.assertEqual(snapshot(run / "procedure"),
                         {**{path.name: path.read_bytes() for path in source.iterdir()
                             if path.suffix in (".json", ".md")},
                          "SHA256SUMS": snapshot(run / "procedure")["SHA256SUMS"]})
        self.assertEqual(hashlib.sha256((run / "procedure/SHA256SUMS").read_bytes()).hexdigest(), to_digest)
        self.assertEqual(snapshot(run / f"procedure-{from_digest}"), before)
        self.assertFalse((run / ".procedure-next").exists())
        migrated = [event for event in engine_ledger.replay(run / "events.jsonl")
                    if event["event"] == "procedure_migrated"]
        self.assertEqual(len(migrated), 1)
        self.assertEqual((migrated[0]["from"], migrated[0]["to"], migrated[0]["changed"]),
                         (from_digest, to_digest, ["land-attempt/find-pull", "land-attempt/opened"]))

    @staticmethod
    def before_conflicted_edit(directory: Path) -> None:
        """The shipped set as it was before `landing checks` answered `conflicted`: no step maps that verdict, and the
        look's `reasked` hands an unanswered look to the `awaiting-look` stop, with no `standing` step before it."""
        for name in ("land-attempt", "look"):
            document = json.loads((directory / f"{name}.json").read_text(encoding="utf-8"))
            for item in document["steps"]:
                if item.get("subcommand") == "checks":
                    del item["on"]["conflicted"]
                if name == "look" and item["id"] == "reasked":
                    item["on"]["unanswered"] = "awaiting-look"
                if name == "look" and item["id"] == "reread":
                    item["on"]["approved"] = "done"
            if name == "look":
                document["steps"] = [item for item in document["steps"] if item["id"] not in ("standing", "kept")]
            (directory / f"{name}.json").write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")

    def test_a_copy_saved_before_the_conflicted_verdict_is_migrated_with_the_three_checks_steps_changed(self):
        older, source = self.procedures("before-conflicted", self.before_conflicted_edit), self.procedures("source")
        run = self.run_of(older)
        before = snapshot(run / "procedure")
        from_digest = hashlib.sha256(before["SHA256SUMS"]).hexdigest()

        refused = engine_check.verdict(run / "procedure", self.table.project_ids(), caps=False)[1]["refusals"]
        result = engine_migrate.migrate(run, source, self.table)

        text = json.dumps(refused)
        self.assertIn("unmapped_outcome", text)
        for step in ("land-attempt", "look"):
            self.assertIn(step, text)
        self.assertIn("conflicted", text)
        self.assertEqual(result, engine_migrate.Migrated(
            from_digest, sums_digest(source),
            ("land-attempt/gate", "land-attempt/policy", "land-attempt/retake", "look/kept", "look/reasked",
             "look/reread", "look/standing")))
        self.assertEqual(snapshot(run / f"procedure-{from_digest}"), before)

    def look_child(self, name: str, walked: list[tuple]) -> Path:
        """A `look` run on the copy saved before the conflicted verdict, its ledger `walked`: `(step, outcome, result)`
        visits of command steps (the core grades a decide step itself, so the ledger holds none)."""
        run = engine_ledger.create_run(
            project="project", issue=7, procedure="look", procedures_dir=self.procedures(
                f"{name}-before", self.before_conflicted_edit), platform_revision="revision", host="host",
            inputs=INPUTS, now=datetime(2026, 11, 29, tzinfo=timezone.utc), token=name, root=self.base / "runs")
        seen: dict[str, int] = {}
        for step, outcome, result in walked:
            seen[step] = visit = seen.get(step, 0) + 1
            engine_ledger.append_event(run, {"event": "step_entered", "at": NOW, "step": step, "visit": visit,
                                             "stage": "awaiting look"})
            engine_ledger.store_result(run, step=step, visit=visit, result=result, at=NOW, wall_seconds=0, turns=0,
                                       tokens=dict(NO_TOKENS), spend_usd=0)
            for event, extra in (("outcome_graded", {}), ("transition_taken", {"to": "next"})):
                engine_ledger.append_event(run, {"event": event, "at": NOW, "step": step, "visit": visit,
                                                 "outcome": outcome, **extra})
        return run

    def test_a_look_child_stopped_at_its_first_look_answer_or_a_carried_one_is_migrated_and_a_continue_reaches_the_sync(
            self):
        placed = {"worktree_path": "/w", "branch": "b", "integration_branch": "main"}
        head = "a" * 40
        first = [("renew", "renewed", {}), ("looked", "first", placed),
                 ("prepare", "ready", {**placed, "title": "t", "body": "b"}), ("expect", "clean", {"head": head}),
                 ("push", "ok", {}), ("pushed", "pushed", {}), ("find-pull", "open", {"pr": 7}),
                 ("refresh", "unchanged", {}), ("opened", "open", {"pr": 7}), ("published", "pushed", {}), ("probe", "clean", {}),
                 ("answer", "needed", {"verdict": "needed", "pr": 7, "head": head})]
        carried = [("renew", "renewed", {}), ("looked", "open", {**placed, "pr": 7, "head": head}),
                   ("reread", "needed", {"answer": None, "words": None})]
        source = self.procedures("source")

        stopped = self.look_child("ab12", first)
        from_digest = hashlib.sha256((stopped / "procedure/SHA256SUMS").read_bytes()).hexdigest()
        result = engine_migrate.migrate(stopped, source, self.table)

        self.assertEqual(result, engine_migrate.Migrated(
            from_digest, sums_digest(source), ("land-attempt/gate", "land-attempt/policy", "land-attempt/retake",
                                               "look/kept", "look/reasked", "look/reread", "look/standing")))

        graded = self.look_child("cd34", carried)
        before = snapshot(graded)
        result = engine_migrate.migrate(graded, source, self.table)

        self.assertIsInstance(result, engine_migrate.Migrated)
        self.assertEqual(result.changed, ("land-attempt/gate", "land-attempt/policy", "land-attempt/retake",
                                          "look/kept", "look/reasked", "look/reread", "look/standing"))
        self.assertEqual(engine_migrate.digest(graded / "procedure"), sums_digest(source))
        self.assertFalse((graded / ".procedure-next").exists())

        # the continue re-enters at the step the carried look began at and, its pull request conflicting, is synced
        procedure = json.loads((graded / "procedure/look.json").read_text(encoding="utf-8"))
        inputs = engine_rounds.run_inputs(graded, procedure, INPUTS)
        events = engine_shell.core_events(graded, engine_ledger.replay(graded / "events.jsonl"),
                                          engine_core.group_ids(procedure))
        self.assertEqual(engine_core.reentry(procedure, inputs, events).step, "renew")
        chain = [("renew", "renewed", {}), ("looked", "open", {**placed, "pr": 7, "head": head}),
                 ("reread", "needed", {"answer": None, "words": None}), ("rekeep", "needed", {}),
                 ("standing", "conflicted", {}),
                 ("prepare", "ready", {**placed, "title": "t", "body": "b"}), ("expect", "clean", {"head": head}),
                 ("push", "ok", {}), ("pushed", "pushed", {}), ("find-pull", "open", {"pr": 7}),
                 ("refresh", "unchanged", {}), ("opened", "open", {"pr": 7}), ("published", "pushed", {}), ("probe", "conflicted", {})]
        continued = [*events, {"type": "continued", "step": "renew", "visit": 1}]
        for step, outcome, result in chain:
            continued += [{"type": "entered", "step": step},
                          {"type": "outcome", "step": step, "outcome": outcome, "result": result}]
        action = engine_core.replay(procedure, inputs, continued).action
        self.assertEqual((type(action), action.step, action.visit), (engine_core.StartSession, "presync", 1))

    @staticmethod
    def before_prove_resolve_edit(directory: Path) -> None:
        """The outline-build copy as it was before a conflict refusal of the proof was resolved and before an answer at a
        build stop was placed and applied: `prove-failed` and the two `prove-gate` steps map no `resolve`, the three
        steps of the resolution and the three of the answer are not there (`preflight` goes straight to `lanes`), and the
        stops the answer steps take re-enter where they did."""
        path = directory / "outline-build.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        gone = ("prove-resolve", "prove-conflict", "prove-refused", "answer-located", "answer-pending", "answer-apply")
        document["steps"] = [item for item in document["steps"] if item["id"] not in gone]
        for item in document["steps"]:
            if item.get("grader") == "prove-gate":
                del item["on"]["resolve"]
            if item["id"] == "preflight":
                item["on"]["clear"] = "lanes"
        document["stops"].update({stop: {**document["stops"][stop], "reenter": reenter} for stop, reenter in (
            ("task", "lanes"), ("split-slice", "lanes"), ("prove-unresolved", "implemented"),
            ("direct-review", "implemented"), ("direct-fix", "implemented"))})
        path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")

    def migrated_after_a_recorded_conflict(self, token: str, **extra) -> object:
        """Migrate a build saved right after its proof recorded a conflict (with `extra` members); the action pending then."""
        conflicted = {"verdict": "error", "measured": False, "reason": "conflicts", "tests": [], "passing": [],
                      "files": ["a.py"], "named": [{"finding": "a.py", "restates": "a file that conflicts with origin/main"}],
                      **extra}
        walked = [("preflight", "clear", "lanes", BUILD_PREFLIGHT), ("lanes", "one", "build-slices", {}),
                  ("build-slices", "done", "implement", {"items": [{"end": "done", "item": 1, "run": "/r"}]}),
                  ("implement", "built", "prove", BUILT), ("prove", "error", "prove-failed", conflicted)]
        older = self.procedures(f"before-prove-resolve-{token}", self.before_prove_resolve_edit)
        source = self.procedures(f"source-{token}")
        run = engine_ledger.create_run(
            project="project", issue=7, procedure="outline-build", procedures_dir=older, platform_revision="revision",
            host="host", inputs={**INPUTS, "root_dir": str(self.base), "documents": "[]"},
            now=datetime(2026, 11, 29, tzinfo=timezone.utc), token=token, root=self.base / "runs")
        seen: dict[str, int] = {}
        for step, outcome, to, result in walked:
            seen[step] = visit = seen.get(step, 0) + 1
            engine_ledger.append_event(run, {"event": "step_entered", "at": NOW, "step": step, "visit": visit,
                                             "stage": "building"})
            engine_ledger.store_result(run, step=step, visit=visit, result=result, at=NOW, wall_seconds=0, turns=0,
                                       tokens=dict(NO_TOKENS), spend_usd=0)
            for event, more in (("outcome_graded", {}), ("transition_taken", {"to": to})):
                engine_ledger.append_event(run, {"event": event, "at": NOW, "step": step, "visit": visit,
                                                 "outcome": outcome, **more})

        refused = engine_check.verdict(run / "procedure", self.table.project_ids(), caps=False)[1]["refusals"]
        result = engine_migrate.migrate(run, source, self.table)

        self.assertIn("resolve", json.dumps(refused))
        self.assertIsInstance(result, engine_migrate.Migrated, result)
        self.assertIn("outline-build/prove-failed", result.changed)
        self.assertEqual(engine_migrate.digest(run / "procedure"), sums_digest(source))
        return engine_migrate._pending(run, run / "procedure", engine_ledger.read_run(run))

    def test_a_build_interrupted_just_after_its_proof_recorded_a_conflict_is_migrated_and_reaches_the_resolution(self):
        action = self.migrated_after_a_recorded_conflict("ef56", tip="0123456789abcdef0123456789abcdef01234567")

        self.assertEqual((type(action), action.step), (engine_core.StartSession, "prove-resolve"))
        self.assertEqual(dict(action.args)["prove.tip"], "0123456789abcdef0123456789abcdef01234567")

    def test_a_conflict_recorded_with_no_tried_commit_is_migrated_and_proved_again_not_resolved_blind(self):
        action = self.migrated_after_a_recorded_conflict("ef57")

        self.assertEqual((type(action), action.step), (engine_core.RunCommand, "prove"))

    @staticmethod
    def before_merge_fold_edit(directory: Path) -> None:
        """The outline-build copy as it was before `implement` merged the lanes: a `merge` step of its own (the retired
        `outline-merge`) between `build-lanes` and `implement`, and no `conflict` edge on `implement`."""
        path = directory / "outline-build.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        steps = document["steps"]
        for item in steps:
            if item["id"] == "build-lanes":
                item["on"]["done"] = "merge"
            if item["id"] == "implement":
                del item["on"]["conflict"]
        merge = {"id": "merge", "stage": "building", "kind": "command", "command": "issue-setup",
                 "subcommand": "outline-merge", "holds": "run", "in": ["run.holder", "run.issue"],
                 "on": {"merged": "implement", "conflict": "slice-conflict", "error": "task", "refused": "task"}}
        steps.insert(next(i for i, item in enumerate(steps) if item["id"] == "implement"), merge)
        path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")

    def test_a_build_interrupted_after_its_lanes_built_and_before_its_merge_is_migrated_to_the_implement_that_merges(self):
        walked = [("preflight", "clear", "answer-located", BUILD_PREFLIGHT), ("answer-located", "error", "lanes", {}),
                  ("lanes", "several", "build-lanes", {"lanes": [1, 2]}),
                  ("build-lanes", "done", "merge", {"items": [{"end": "done", "item": item, "run": "/r"} for item in (1, 2)]})]
        older, source = self.procedures("before-merge-fold", self.before_merge_fold_edit), self.procedures("source-fold")
        run = engine_ledger.create_run(
            project="project", issue=7, procedure="outline-build", procedures_dir=older, platform_revision="revision",
            host="host", inputs={**INPUTS, "root_dir": str(self.base), "documents": "[]"},
            now=datetime(2026, 11, 29, tzinfo=timezone.utc), token="ef58", root=self.base / "runs")
        for step, outcome, to, result in walked:
            engine_ledger.append_event(run, {"event": "step_entered", "at": NOW, "step": step, "visit": 1,
                                             "stage": "building"})
            engine_ledger.store_result(run, step=step, visit=1, result=result, at=NOW, wall_seconds=0, turns=0,
                                       tokens=dict(NO_TOKENS), spend_usd=0)
            for event, more in (("outcome_graded", {}), ("transition_taken", {"to": to})):
                engine_ledger.append_event(run, {"event": event, "at": NOW, "step": step, "visit": 1,
                                                 "outcome": outcome, **more})
        pending = engine_migrate._pending(run, run / "procedure", engine_ledger.read_run(run))
        self.assertEqual((type(pending), pending.step), (engine_core.RunCommand, "merge"))

        result = engine_migrate.migrate(run, source, self.table)

        self.assertIsInstance(result, engine_migrate.Migrated, result)
        action = engine_migrate._pending(run, run / "procedure", engine_ledger.read_run(run))
        self.assertEqual((type(action), action.step, action.subcommand), (engine_core.RunCommand, "implement", "outline-built"))

    @staticmethod
    def before_online_checks_edit(directory: Path) -> None:
        """The shipped set as it was before the look stopped waiting on online checks (ADR-delivery-056): `looking`
        maps the four checks outcomes of the look to their stops, the retry stop re-enters `look-reverified`, which
        is still a step."""
        for name in ("deliver", "default", "outline"):
            path = directory / f"{name}.json"
            document = json.loads(path.read_text(encoding="utf-8"))
            steps = document["steps"]
            looking = next(item for item in steps if item["id"] == "looking")
            looking["on"].update({"checks": "look-checks", "checks-pending": "look-checks-pending",
                                  "checks-fix": "look-checks-fix", "checks-fix-review": "look-checks-fix-review"})
            document["stops"]["look-checks-pending"]["reenter"] = "look-reverified"
            reverified = next(item for item in steps if item["id"] == "reverified")
            steps.insert(steps.index(looking), {**reverified, "id": "look-reverified",
                                                "on": {**reverified["on"], "current": "looking"}})
            path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")

    def parked_in_the_look(self, name: str, end: str, token: str, *, graded: bool = True, cut: str | None = None) -> Path:
        """A `name` delivery of a marked issue on the copy saved before ADR-delivery-056, its ledger the visits of the
        steps up to a `looking` that ended `end`, a checks stop of the look; with `graded` false a kill came after the
        result of that `looking` was stored with its outcome and before the grade. With `cut` the kill came before the
        result of the `looking` was recorded: `child` after the look child run ended `end` (the parent's `call` names
        it), `published` after the call's result file was published with that end and before `result_stored`."""
        run = engine_ledger.create_run(
            project="project", issue=7, procedure=name, procedures_dir=self.procedures(
                f"{name}-before-online-checks-{token}", self.before_online_checks_edit), platform_revision="revision",
            host="host", inputs=INPUTS, now=datetime(2026, 11, 29, tzinfo=timezone.utc), token=token,
            root=self.base / "runs")
        stages = {item["id"]: item["stage"] for item in
                  json.loads((run / "procedure" / f"{name}.json").read_text(encoding="utf-8"))["steps"]}
        seen: dict[str, int] = {}
        for event in stopped_delivery(name, True, end):
            if event["type"] == "entered":
                seen[event["step"]] = visit = seen.get(event["step"], 0) + 1
                engine_ledger.append_event(run, {"event": "step_entered", "at": NOW, "step": event["step"],
                                                 "visit": visit, "stage": stages[event["step"]]})
            else:
                step = event["step"]
                killed = not graded and step == "looking"
                if cut is not None and step == "looking":
                    self.cut_look_call(run, seen[step], end, cut)
                    continue
                engine_ledger.store_result(run, step=step, visit=seen[step], result=event.get("result", {}), at=NOW,
                                           wall_seconds=0, turns=0, tokens=dict(NO_TOKENS), spend_usd=0,
                                           outcome=event["outcome"] if killed else None)
                for kind, extra in (() if killed else (("outcome_graded", {}), ("transition_taken", {"to": "next"}))):
                    engine_ledger.append_event(run, {"event": kind, "at": NOW, "step": step, "visit": seen[step],
                                                     "outcome": event["outcome"], **extra})
        return run

    def cut_look_call(self, run: Path, visit: int, end: str, cut: str) -> None:
        """The look call's entered visit `visit` as a killed engine left it: its child run ended `end` (`child`) or its
        result file published with that end (`published`), the `result_stored` never appended."""
        if cut == "published":
            document = {"items": [{"end": end, "item": None, "run": "x"}]}
            (run / "results" / f"looking.{visit}.json").write_text(json.dumps(document), encoding="utf-8")
            return
        child = engine_ledger.create_run(
            project="project", issue=7, procedure="look", procedures_dir=run / "procedure", platform_revision="revision",
            host="host", inputs=INPUTS, now=datetime(2026, 11, 29, tzinfo=timezone.utc), token=f"c{run.name[-3:]}",
            parent=run.name)
        engine_ledger.append_event(child, {"event": "stop_reached", "at": NOW, "step": "answer", "stop": end,
                                           "need": "owner-decision"})
        engine_ledger.append_event(run, {"event": "call", "at": NOW, "step": "looking", "visit": visit,
                                         "child": child.name, "index": 0, "items": 1})

    def test_a_run_parked_at_a_checks_stop_the_look_raised_is_migrated_and_a_continue_re_enters_the_look(self):
        source = self.procedures("source")
        parked = 0
        for name in ("deliver", "default", "outline"):
            for end in ("checks-fix", "checks-pending"):
                with self.subTest(procedure=name, look=end):
                    parked += 1
                    run = self.parked_in_the_look(name, end, f"{parked:04x}")

                    current = json.loads((source / f"{name}.json").read_text(encoding="utf-8"))
                    # the ledger alone does not replay through the source
                    with self.assertRaises((engine_core.CoreError, KeyError)):
                        engine_migrate._pending(run, source, engine_ledger.read_run(run))

                    result = engine_migrate.migrate(run, source, self.table)

                    self.assertIsInstance(result, engine_migrate.Migrated, result)
                    procedure = json.loads((run / "procedure" / f"{name}.json").read_text(encoding="utf-8"))
                    self.assertEqual(procedure, current)
                    inputs = engine_rounds.run_inputs(run, procedure, INPUTS)
                    events = engine_shell.core_events(run, engine_ledger.replay(run / "events.jsonl"),
                                                      engine_core.group_ids(procedure))
                    point = engine_core.reentry(procedure, inputs, events)
                    self.assertEqual((point.step, point.stale), ("looking", ()))

    def test_a_run_killed_between_storing_and_grading_a_checks_outcome_of_the_look_grades_it_after_the_migration(self):
        source = self.procedures("source")
        parked = 0
        for name in ("deliver", "default", "outline"):
            for end in ("checks-fix", "checks-pending"):
                with self.subTest(procedure=name, look=end):
                    parked += 1
                    run = self.parked_in_the_look(name, end, f"{parked + 0x100:04x}", graded=False)

                    result = engine_migrate.migrate(run, source, self.table)
                    engine_shell._continue(run, self.table, INPUTS)

                    self.assertIsInstance(result, engine_migrate.Migrated, result)
                    ledger = engine_ledger.replay(run / "events.jsonl")
                    moved = [e["to"] for e in ledger if e["event"] == "transition_taken" and e["step"] == "looking"]
                    self.assertEqual(moved, [])  # the retired outcome is never graded in the source
                    self.assertEqual([e["step"] for e in ledger if e["event"] == "procedure_reentered"], ["looking"])
                    procedure = json.loads((run / "procedure" / f"{name}.json").read_text(encoding="utf-8"))
                    inputs = engine_rounds.run_inputs(run, procedure, INPUTS)
                    events = engine_shell.core_events(run, ledger, engine_core.group_ids(procedure))
                    self.assertEqual(engine_core.reentry(procedure, inputs, events).step, "looking")

    def test_a_run_killed_before_recording_a_look_call_that_ended_at_a_retired_checks_stop_re_enters_the_look(self):
        source = self.procedures("source")
        parked = 0
        for name in ("deliver", "default", "outline"):
            for cut in ("child", "published"):
                with self.subTest(procedure=name, cut=cut):
                    parked += 1
                    run = self.parked_in_the_look(name, "checks-pending", f"{parked + 0x200:04x}", cut=cut)

                    result = engine_migrate.migrate(run, source, self.table)
                    engine_shell._continue(run, self.table, INPUTS)

                    self.assertIsInstance(result, engine_migrate.Migrated, result)
                    ledger = engine_ledger.replay(run / "events.jsonl")
                    self.assertEqual([e["step"] for e in ledger if e["event"] == "procedure_reentered"], ["looking"])
                    self.assertEqual([e for e in ledger if e["event"] == "transition_taken" and e["step"] == "looking"], [])
                    self.assertEqual([e for e in ledger if e["event"] == "result_stored" and e["step"] == "looking"], [])

    def land_attempt_cut_at_fresh(self, token: str, outcome: str) -> Path:
        """A `land-attempt` run on a copy that still maps `fresh`'s `behind`, its ledger the visits up to the lock and a
        `fresh` visit whose result was staged with `outcome` and never recorded (a kill came after the staging)."""
        def edit(directory: Path) -> None:
            document = json.loads((directory / "land-attempt.json").read_text(encoding="utf-8"))
            fresh = next(item for item in document["steps"] if item["id"] == "fresh")
            fresh["on"]["behind"] = "sync-unlock"
            (directory / "land-attempt.json").write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        placed = {"worktree_path": "/w", "branch": "b", "integration_branch": "main", "title": "t", "body": "b",
                  "head": "a" * 40}
        walked = [("renew", "renewed", {}), ("prepare", "ready", placed), ("settled", "unmerged", {}),
                  ("expect", "clean", {"head": "a" * 40}), ("push", "ok", {}), ("pushed", "pushed", {}),
                  ("find-pull", "open", {"pr": 7}), ("refresh", "unchanged", {}), ("opened", "open", {"pr": 7}),
                  ("undraft", "ready", {}), ("probe", "clean", {}), ("gate", "green", {}), ("main", "green", {}),
                  ("lock", "held", {})]
        run = engine_ledger.create_run(
            project="project", issue=7, procedure="land-attempt", procedures_dir=self.procedures(f"behind-{token}", edit),
            platform_revision="revision", host="host", inputs=INPUTS, now=datetime(2026, 11, 29, tzinfo=timezone.utc),
            token=token, root=self.base / "runs")
        seen: dict[str, int] = {}
        for step, graded, result in [*walked, ("fresh", outcome, {})]:
            seen[step] = visit = seen.get(step, 0) + 1
            engine_ledger.append_event(run, {"event": "step_entered", "at": NOW, "step": step, "visit": visit,
                                             "stage": "landing"})
            engine_ledger.store_result(run, step=step, visit=visit, result=result, at=NOW, wall_seconds=0, turns=0,
                                       tokens=dict(NO_TOKENS), spend_usd=0, outcome=graded if step == "fresh" else None)
            if step != "fresh":
                for kind, extra in (("outcome_graded", {}), ("transition_taken", {"to": "next"})):
                    engine_ledger.append_event(run, {"event": kind, "at": NOW, "step": step, "visit": visit,
                                                     "outcome": graded, **extra})
        lines = (run / "events.jsonl").read_text(encoding="utf-8").splitlines(keepends=True)
        (run / "events.jsonl").write_text("".join(lines[:-1]), encoding="utf-8")  # the kill: staged, never appended
        return run

    def test_a_staged_result_with_an_outcome_the_source_retired_is_not_adopted_after_the_migration(self):
        run = self.land_attempt_cut_at_fresh("be0a", "behind")
        self.assertEqual(engine_ledger.staged_event(run, "fresh", 1)["outcome"], "behind")

        result = engine_migrate.migrate(run, self.procedures("source"), self.table)
        engine_shell._continue(run, self.table, INPUTS)

        self.assertIsInstance(result, engine_migrate.Migrated, result)
        ledger = engine_ledger.replay(run / "events.jsonl")
        self.assertEqual([e["step"] for e in ledger if e["event"] == "procedure_reentered"], ["fresh"])
        self.assertEqual([e for e in ledger if e["event"] in ("result_stored", "outcome_graded") and e["step"] == "fresh"], [])

    def test_a_staged_result_with_an_outcome_the_source_still_maps_is_adopted_and_graded_after_the_migration(self):
        run = self.land_attempt_cut_at_fresh("be0b", "disjoint")

        result = engine_migrate.migrate(run, self.procedures("source"), self.table)
        engine_shell._continue(run, self.table, INPUTS)

        self.assertIsInstance(result, engine_migrate.Migrated, result)
        ledger = engine_ledger.replay(run / "events.jsonl")
        self.assertEqual([e["step"] for e in ledger if e["event"] == "procedure_reentered"], [])
        self.assertEqual([e["outcome"] for e in ledger if e["event"] == "outcome_graded" and e["step"] == "fresh"], ["disjoint"])

    def test_a_group_member_stored_with_an_outcome_and_never_graded_is_graded_by_its_group_not_retired(self):
        run = engine_ledger.create_run(
            project="project", issue=7, procedure="direct", procedures_dir=self.procedures("members"), platform_revision="revision",
            host="host", inputs=INPUTS, now=datetime(2026, 11, 29, tzinfo=timezone.utc), token="9a0b", root=self.base / "runs")
        engine_ledger.append_event(run, {"event": "step_entered", "at": NOW, "step": "lite-review", "visit": 1,
                                         "stage": "final review"})
        engine_ledger.store_result(run, step="lite-review", visit=1, result={}, at=NOW, wall_seconds=0, turns=0,
                                   tokens=dict(NO_TOKENS), spend_usd=0, outcome="pass")

        retired = engine_migrate._ungradable(run, PROCEDURES, engine_ledger.read_run(run), engine_core.Done())

        self.assertFalse(retired)

    def test_a_copy_that_checks_is_kept_and_nothing_is_written(self):
        run = self.run_of(self.procedures("current"))
        before = snapshot(run)

        result = engine_migrate.migrate(run, self.procedures("source"), self.table)

        self.assertEqual(result, engine_migrate.Kept())
        self.assertEqual(snapshot(run), before)
        self.assertEqual(sorted(path.name for path in run.iterdir()), sorted(
            ["events.jsonl", "procedure", "results", "run.json"]))

    def test_a_source_whose_walk_reaches_another_action_is_moved_and_nothing_is_changed(self):
        def read_another_input(directory: Path) -> None:
            document = json.loads((directory / "close-out.json").read_text(encoding="utf-8"))
            document["steps"][0]["in"] = ["run.repo_root", "run.issue"]
            (directory / "close-out.json").write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        run = engine_ledger.create_run(
            project="project", issue=7, procedure="close-out", procedures_dir=self.older(),
            platform_revision="revision", host="host", inputs=INPUTS,
            now=datetime(2026, 11, 29, tzinfo=timezone.utc), token="abcd", root=self.base / "runs")
        before = snapshot(run)

        result = engine_migrate.migrate(run, self.procedures("source", read_another_input), self.table)

        self.assertIsInstance(result, engine_migrate.Moved)
        self.assertEqual(snapshot(run), before)
        self.assertEqual(sorted(path.name for path in run.iterdir()), sorted(
            ["events.jsonl", "procedure", "results", "run.json"]))

    def test_a_swap_cut_after_its_event_is_finished_from_the_staged_source(self):
        older, source = self.older(), self.procedures("source")
        run = self.run_of(older)
        before = snapshot(run / "procedure")
        from_digest = hashlib.sha256(before["SHA256SUMS"]).hexdigest()
        engine_ledger.copy_procedures(source, run / ".procedure-next")
        engine_ledger.append_event(run, {
            "event": "procedure_migrated", "at": "2026-11-29T00:00:00Z", "from": from_digest,
            "to": sums_digest(source), "changed": ["land-attempt/find-pull", "land-attempt/opened"]})

        result = engine_migrate.migrate(run, source, self.table)

        self.assertEqual(result, engine_migrate.Kept())
        self.assertEqual(hashlib.sha256((run / "procedure/SHA256SUMS").read_bytes()).hexdigest(),
                         sums_digest(source))
        self.assertEqual(snapshot(run / f"procedure-{from_digest}"), before)
        self.assertFalse((run / ".procedure-next").exists())


    def test_a_source_the_engine_cannot_run_is_refused_and_nothing_is_written(self):
        def declare_an_unsupplied_input(directory: Path) -> None:
            document = json.loads((directory / "deliver.json").read_text(encoding="utf-8"))
            document["inputs"] = [*document["inputs"], "unsupplied"]
            (directory / "deliver.json").write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        run = self.run_of(self.older())
        before = snapshot(run)

        with self.assertRaises(engine_shell.Refused) as refused:
            engine_migrate.migrate(run, self.procedures("source", declare_an_unsupplied_input), self.table)

        self.assertIn("unsupplied", str(refused.exception))
        self.assertEqual(snapshot(run), before)
        self.assertEqual(sorted(path.name for path in run.iterdir()), sorted(
            ["events.jsonl", "procedure", "results", "run.json"]))

    def test_a_source_that_does_not_check_is_refused_with_its_verdict_document(self):
        older = self.older()
        run = self.run_of(older)
        before = snapshot(run)

        with self.assertRaises(engine_shell.ProcedureRefused) as refused:
            engine_migrate.migrate(run, older, self.table)

        self.assertTrue(refused.exception.document["refusals"])
        self.assertEqual(snapshot(run), before)

    def test_an_empty_or_missing_source_is_a_refusal_never_a_check_error(self):
        run = self.run_of(self.older())
        (self.base / "empty").mkdir()
        before = snapshot(run)

        for source in (self.base / "empty", self.base / "missing"):
            with self.subTest(source=source.name), self.assertRaises((engine_shell.Refused, OSError)):
                engine_migrate.migrate(run, source, self.table)

        self.assertEqual(snapshot(run), before)
        self.assertFalse((run / ".procedure-next").exists())

    def test_a_source_without_the_runs_procedure_is_moved_and_nothing_is_changed(self):
        run = self.run_of(self.older())
        before = snapshot(run)

        result = engine_migrate.migrate(run, self.procedures("source", lambda d: (d / "deliver.json").unlink()), self.table)

        self.assertIsInstance(result, engine_migrate.Moved)
        self.assertEqual(snapshot(run), before)
        self.assertFalse((run / ".procedure-next").exists())

    def test_a_ledger_whose_graded_group_the_source_no_longer_has_is_moved_and_nothing_is_changed(self):
        def rename_the_group(directory: Path) -> None:
            document = json.loads((directory / "direct.json").read_text(encoding="utf-8"))
            for item in document["steps"]:
                if item["id"] == "lite-group":
                    item["id"] = "lite-grouped"
                if "on" in item:
                    item["on"] = {outcome: "lite-grouped" if target == "lite-group" else target
                                  for outcome, target in item["on"].items()}
            (directory / "direct.json").write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        run = engine_ledger.create_run(
            project="project", issue=7, procedure="direct", procedures_dir=self.older(),
            platform_revision="revision", host="host", inputs=INPUTS,
            now=datetime(2026, 11, 29, tzinfo=timezone.utc), token="abcd", root=self.base / "runs")
        (run / "results").mkdir(exist_ok=True)
        planned = {"issue_text": "t", "plan": "p", "worktree_path": "/w", "branch": "b", "integration_branch": "main",
                   "base": "origin/main", "fail_proof": "builder", "published": None}
        implemented = {"ineligible": False, "status": "done", "start_head": "h", "commit": "c",
                       "acceptance": [{"id": "AC1", "kind": "code", "text": "x"}],
                       "sensitive": False, "tests": []}
        unmeasured = {"verdict": "unmeasured", "tests": [], "measured": False, "reason": "no tests declaration"}
        for step, stage, outcome, to, result in (
                ("preflight", "building", "clear", "answer-located", planned),
                ("answer-located", "building", "placed", "answer-pending", UNANSWERED),  # the decide has no entry
                ("implement", "building", "done", "prove", implemented),
                ("prove", "building", "unmeasured", "implemented", unmeasured),  # `implemented` is the core's
                ("lite-publish", "final review", "done", "lite-group", {"items": [{"end": "done"}]})):
            (run / "results" / f"{step}.1.json").write_text(json.dumps(result), encoding="utf-8")
            for event in ({"event": "step_entered", "step": step, "visit": 1, "stage": stage},
                          {"event": "result_stored", "step": step, "visit": 1, "result": f"results/{step}.1.json",
                           "wall_seconds": 0, "turns": 0, "tokens": NO_TOKENS, "spend_usd": 0},
                          {"event": "outcome_graded", "step": step, "visit": 1, "outcome": outcome},
                          {"event": "transition_taken", "step": step, "visit": 1, "outcome": outcome, "to": to}):
                engine_ledger.append_event(run, {**event, "at": NOW})
        for event in ({"event": "step_entered", "step": "lite-group", "visit": 1, "stage": "final review"},
                      {"event": "outcome_graded", "step": "lite-group", "visit": 1, "outcome": "pass"},
                      {"event": "transition_taken", "step": "lite-group", "visit": 1, "outcome": "pass",
                       "to": "lite-tally"}):
            engine_ledger.append_event(run, {**event, "at": NOW})
        engine_migrate._pending(run, run / "procedure", engine_ledger.read_run(run))  # the copy replays the ledger
        before = snapshot(run)

        result = engine_migrate.migrate(run, self.procedures("source", rename_the_group), self.table)

        self.assertIsInstance(result, engine_migrate.Moved)
        self.assertEqual(snapshot(run), before)
        self.assertFalse((run / ".procedure-next").exists())

    def test_an_archive_name_a_different_copy_already_holds_is_not_overwritten_by_the_next_migration(self):
        run = self.run_of(self.older())
        digest = hashlib.sha256((run / "procedure/SHA256SUMS").read_bytes()).hexdigest()
        shutil.copytree(run / "procedure", run / f"procedure-{digest}")  # an earlier copy that hashed the same
        edited = next(path for path in sorted((run / "procedure").iterdir()) if path.suffix == ".md")
        edited.write_bytes(edited.read_bytes() + b"\nan edit the checksums do not cover\n")
        edit = edited.read_bytes()

        result = engine_migrate.migrate(run, self.procedures("source"), self.table)

        self.assertIsInstance(result, engine_migrate.Migrated)
        kept = [path for path in run.iterdir() if path.name.startswith("procedure-")]
        self.assertEqual(len(kept), 2, sorted(path.name for path in run.iterdir()))
        self.assertIn(edit, [(path / edited.name).read_bytes() for path in kept])

    @staticmethod
    def reenter_a_fix(directory: Path) -> None:
        """`direct-review` re-enters `implement`, an agent step of a procedure that declares `answers`."""
        document = json.loads((directory / "direct.json").read_text(encoding="utf-8"))
        document["stops"]["direct-review"]["reenter"] = "implement"
        (directory / "direct.json").write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")

    def answered_direct_run(self) -> Path:
        """A direct run on the older copy whose last event is the answerable stop `direct-review`."""
        older = self.procedures("older-direct", lambda d: (self.older_edit(d), self.reenter_a_fix(d)))
        run = engine_ledger.create_run(
            project="project", issue=7, procedure="direct", procedures_dir=older,
            platform_revision="revision", host="host", inputs=INPUTS,
            now=datetime(2026, 11, 29, tzinfo=timezone.utc), token="abcd", root=self.base / "runs")
        engine_ledger.append_event(run, {"event": "stop_reached", "at": NOW, "step": "implemented",
                                         "stop": "direct-review", "need": "owner-decision"})
        return run

    def test_a_source_that_keeps_the_answers_input_is_migrated_for_a_run_at_an_answerable_stop(self):
        run = self.answered_direct_run()

        with mock.patch.object(engine_migrate, "_pending", return_value=None):
            result = engine_migrate.migrate(run, self.procedures("source", self.reenter_a_fix), self.table)

        self.assertIsInstance(result, engine_migrate.Migrated)

    def test_a_reply_schema_that_is_not_an_object_does_not_stop_a_migration(self):
        run = self.run_of(self.older())
        source = self.procedures("source", lambda d: (d / "extra.reply.json").write_text("true", encoding="utf-8"))

        result = engine_migrate.migrate(run, source, self.table)

        self.assertIsInstance(result, engine_migrate.Migrated)
        self.assertFalse((run / ".procedure-next").exists())

    def test_a_source_that_needs_an_input_the_run_never_recorded_is_moved_and_nothing_is_changed(self):
        def without_holder(directory: Path) -> None:
            path = directory / "close-out.json"
            document = json.loads(path.read_text(encoding="utf-8"))
            document["inputs"].remove("holder")
            for item in document["steps"]:
                if "in" in item:
                    item["in"] = [name for name in item["in"] if name != "run.holder"]
            path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        older = self.procedures("older-without-holder", lambda d: (without_holder(d), self.older_edit(d)))
        run = engine_ledger.create_run(
            project="project", issue=7, procedure="close-out", procedures_dir=older,
            platform_revision="revision", host="host", inputs={key: value for key, value in INPUTS.items() if key != "holder"},
            now=datetime(2026, 11, 29, tzinfo=timezone.utc), token="abcd", root=self.base / "runs")
        before = snapshot(run)

        result = engine_migrate.migrate(run, self.procedures("source"), self.table)

        self.assertIsInstance(result, engine_migrate.Moved)
        self.assertIn("holder", result.reason)
        self.assertEqual(snapshot(run), before)


    @staticmethod
    def before_continue_sync_edit(directory: Path) -> None:
        """The shipped `deliver` as it was before a verification stop re-entered `continue-sync`: no such step, no
        `out-of-date` stop, and the four verification stops and the two refused-merge stops re-enter `verification`. The set still checks."""
        path = directory / "deliver.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        gone = {"continue-sync", "stack-sync-answer", "sync-answer-round"}  # the answered branch of the sync came with it
        document["steps"] = [item for item in document["steps"] if item["id"] not in gone]
        del document["stops"]["out-of-date"]
        for stop in ("verify", "verify-unrelated", "verify-fix", "verify-fix-review", "sync-review", "sync-fix"):
            document["stops"][stop]["reenter"] = "verification"  # the last two re-enter the sync since issue 2389
        path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")

    def stopped_at_verify(self, procedures: Path) -> Path:
        """A `deliver` run on the copy in `procedures`, its ledger the walk to the `verify` stop."""
        return self.walked(procedures, stopped("deliver", "/w"))

    def walked(self, procedures: Path, events: list[dict]) -> Path:
        """A `deliver` run on the copy in `procedures`, its ledger the core's `events`."""
        run, seen = self.run_of(procedures), {}
        for event in events:  # the core's events: an `outcome` follows the `entered` of its step
            if event["type"] == "outcome":
                seen[event["step"]] = seen.get(event["step"], 0) + 1
                self.visit(run, event["step"], seen[event["step"]], event["outcome"], event.get("result", {}))
        return run

    def reentry(self, run: Path) -> engine_core.Reentry:
        procedure = json.loads((run / "procedure/deliver.json").read_text(encoding="utf-8"))
        inputs = engine_rounds.run_inputs(run, procedure, INPUTS)
        events = engine_shell.core_events(run, engine_ledger.replay(run / "events.jsonl"), engine_core.group_ids(procedure))
        return engine_core.reentry(procedure, inputs, events)

    def test_a_run_stopped_at_verify_on_a_copy_that_checks_but_re_enters_the_checks_is_migrated_to_the_sync(self):
        older, source = self.procedures("before-continue-sync", self.before_continue_sync_edit), self.procedures("source")
        run = self.stopped_at_verify(older)
        from_digest = engine_migrate.digest(run / "procedure")
        self.assertEqual(engine_check.verdict(run / "procedure", self.table.project_ids(), caps=False)[0], 0)
        self.assertEqual(self.reentry(run).step, "verification")  # the continue skips the sync the active procedures run

        result = engine_migrate.migrate(run, source, self.table)

        self.assertEqual(result, engine_migrate.Migrated(from_digest, sums_digest(source),
                                                           ("deliver/continue-sync", "deliver/stack-sync-answer", "deliver/sync-answer-round")))
        self.assertEqual(engine_migrate.digest(run / "procedure"), sums_digest(source))
        self.assertEqual(self.reentry(run).step, "continue-sync")
        migrated = [e for e in engine_ledger.replay(run / "events.jsonl") if e["event"] == "procedure_migrated"]
        self.assertEqual([(e["from"], e["to"]) for e in migrated], [(from_digest, sums_digest(source))])

    @staticmethod
    def before_answer_reader_edit(directory: Path) -> None:
        """The shipped `look` as it was before an answer at a look stop was read: none of the answer steps, no `answer`
        route out of `reasked`, no `answered` input, and every stop re-enters `renew`."""
        path = directory / "look.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        answer = {"look-answered", "answer-placed", "answer-bound", "answer-fix", "answer-fixed", "answer-review",
                  "answer-graded", "relooked"}
        document["steps"] = [item for item in document["steps"] if item["id"] not in answer]
        for item in document["steps"]:
            if item["id"] == "reasked":
                item["on"].pop("answer", None)
        for stop in document["stops"].values():
            stop["reenter"] = "renew"
        document["inputs"] = [name for name in document["inputs"] if name != "answered"]
        path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        path = directory / "deliver.json"  # the composite as it was before this issue, whatever the source holds
        composite = json.loads(path.read_text(encoding="utf-8"))
        for name in ("look", "look-approve", "look-fix", "look-fix-review"):
            composite["stops"][name]["reenter"] = "verification"
        for name in ("look-checks", "look-checks-fix", "look-checks-fix-review"):
            composite["stops"][name]["reenter"] = "look-reverified"
        path.write_text(json.dumps(composite, indent=2) + "\n", encoding="utf-8")

    def test_a_root_stopped_at_look_fix_on_a_copy_before_the_answer_reader_is_migrated_and_its_look_reads_the_answer(self):
        older, source = self.procedures("before-answer-reader", self.before_answer_reader_edit), self.procedures("source")
        self.assertEqual(json.loads((older / "deliver.json").read_text("utf-8"))["stops"]["look-fix"]["reenter"],
                         "verification")
        run = self.walked(older, events_of([*DELIVERED, ("looking", "look-fix", ended("look-fix"))]))
        engine_ledger.append_event(run, {"event": "stop_reached", "at": NOW, "step": "looking",  # the step whose transition raised the stop
                                         "stop": "look-fix", "need": "owner-decision"})
        from_digest = engine_migrate.digest(run / "procedure")
        refused = engine_check.verdict(run / "procedure", self.table.project_ids(), caps=False)[1]["refusals"]
        self.assertIn("unmapped_outcome", json.dumps(refused))
        self.assertIn("reasked", json.dumps(refused))

        result = engine_migrate.migrate(run, source, self.table)

        changed = ("look/answer-bound", "look/answer-fix", "look/answer-fixed", "look/answer-graded",
                   "look/answer-placed", "look/answer-review", "look/look-answered", "look/reasked", "look/relooked")
        self.assertEqual(result, engine_migrate.Migrated(from_digest, sums_digest(source), changed))
        migrated = {name: json.loads((run / "procedure" / f"{name}.json").read_text(encoding="utf-8"))
                    for name in ("deliver", "look")}
        self.assertEqual(self.reentry(run).step, "looking")
        asked = engine_core.replay(migrated["look"], {**INPUTS, "answered": "look-fix", "root_dir": "/run"}, [])
        self.assertEqual(asked.action.step, "answer-placed")

    def test_a_copy_that_checks_and_lags_is_kept_when_its_ledger_reaches_another_stop_through_the_source(self):
        def older_and_diverged(directory: Path) -> None:
            self.before_continue_sync_edit(directory)
            path = directory / "deliver.json"
            document = json.loads(path.read_text(encoding="utf-8"))
            for item in document["steps"]:
                if item["id"] == "verification":
                    item["on"]["verify"] = "verify-unrelated"  # an older mapping of the same outcome to another stop
            path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")

        older, source = self.procedures("older-diverged", older_and_diverged), self.procedures("source")
        run = self.stopped_at_verify(older)
        before = snapshot(run)
        self.assertEqual(engine_check.verdict(run / "procedure", self.table.project_ids(), caps=False)[0], 0)
        self.assertTrue(engine_migrate.lags(run / "procedure", source, "deliver"))

        for _ in range(2):  # a later continue is judged the same: the run is never held
            self.assertEqual(engine_migrate.migrate(run, source, self.table), engine_migrate.Kept())
            self.assertEqual(snapshot(run), before)

    def test_a_copy_that_re_enters_elsewhere_is_kept_when_the_source_lacks_its_procedure(self):
        run = self.stopped_at_verify(self.procedures("before-continue-sync", self.before_continue_sync_edit))
        source = self.procedures("source", lambda directory: (directory / "deliver.json").unlink())
        before = snapshot(run)

        self.assertEqual(engine_migrate.migrate(run, source, self.table), engine_migrate.Kept())
        self.assertEqual(snapshot(run), before)
        self.assertFalse(engine_migrate.lags(run / "procedure", source, "deliver"))
        self.assertFalse(engine_migrate.lags(run / "procedure", self.base / "absent", "deliver"))


if __name__ == "__main__":
    unittest.main()
