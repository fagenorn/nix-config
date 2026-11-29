"""Contract tests for the migration of a run's procedure copy (`agent_tools.delivery.engine_migrate`, #2056).

A run directory is built from copies of the shipped procedures: the older copy leaves `landing pull`'s
`closed` outcome unmapped in `land-attempt`, which the active commands refuse.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from agent_tools.delivery import engine_ledger, engine_migrate
from agent_tools.delivery.engine_commands import CommandTable
from tests.guard_policy_world import install_platform_manifest_in_environ

TIER = "integration"  # every case runs the procedure check as a process

setUpModule = install_platform_manifest_in_environ

PROCEDURES = Path(__file__).resolve().parents[1] / "python/agent_tools/delivery/procedures"
INPUTS = {"holder": "host/run", "issue": 7, "repo": "owner/repo", "repo_root": "/work"}


def sums_digest(directory: Path) -> str:
    """The sha256 of the `SHA256SUMS` a copy of `directory`'s procedures would hold, computed from the files."""
    lines = "".join(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
                    for path in sorted(directory.iterdir()) if path.suffix in (".json", ".md"))
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()


def snapshot(directory: Path) -> dict[str, bytes]:
    return {str(path.relative_to(directory)): path.read_bytes()
            for path in sorted(directory.rglob("*")) if path.is_file()}


class MigrateTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="engine-migrate-"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.table = CommandTable({}, {}, str(self.base))

    def procedures(self, name: str, edit=None) -> Path:
        directory = self.base / name
        shutil.copytree(PROCEDURES, directory)
        if edit is not None:
            edit(directory)
        return directory

    def older(self) -> Path:
        def drop_closed(directory: Path) -> None:
            document = json.loads((directory / "land-attempt.json").read_text(encoding="utf-8"))
            for item in document["steps"]:
                if item["id"] in ("find-pull", "opened"):
                    del item["on"]["closed"]
            (directory / "land-attempt.json").write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        return self.procedures("older", drop_closed)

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
            document = json.loads((directory / "toy.json").read_text(encoding="utf-8"))
            document["steps"][0]["in"] = ["run.repo"]
            (directory / "toy.json").write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        run = engine_ledger.create_run(
            project="project", issue=7, procedure="toy", procedures_dir=self.older(),
            platform_revision="revision", host="host", inputs={**INPUTS, "range": "main..HEAD"},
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


if __name__ == "__main__":
    unittest.main()
