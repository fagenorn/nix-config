"""A slot-history line names its job kind and whether it was a CI run (issue 2638, owner answers 1 and 2)."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from agent_tools.delivery import verify_history

TIER = "fast"  # standard library only; one temporary file

REPOSITORY = "fagenorn/nix-config"
STARTED = datetime(2026, 12, 10, 4, 24, 0, tzinfo=timezone.utc)


def line(**changes: object) -> dict:
    """A well-formed history line as an older generation wrote it: no `kind` and no `ci`."""
    record = verify_history.entry(REPOSITORY, ["just", "build"], STARTED, 1.0, 2.0, 0, None)
    del record["kind"], record["ci"]
    return {**record, **changes}


class JobKindTest(unittest.TestCase):
    def kind(self, argv: list[str], repository: str | None = REPOSITORY) -> str:
        return verify_history.entry(repository, argv, STARTED, 0.0, 0.0, 0, None)["kind"]

    def test_a_kind_is_the_repository_and_normalized_command_and_old_lines_derive_theirs(self) -> None:
        self.assertEqual(self.kind(["just", "--justfile", "/tmp/x/justfile", "test-touched"]),
                         "fagenorn/nix-config just test-touched")
        self.assertEqual(self.kind(["just", "--justfile=/tmp/x/justfile", "-d", "/tmp/y", "build", "mbp"]),
                         "fagenorn/nix-config just build")
        self.assertEqual(self.kind(["/usr/bin/just", "--justfile", "/tmp/x/justfile"]), "fagenorn/nix-config just")
        self.assertEqual(self.kind(["bash", "/tmp/3480/run-final.sh", "--all"]), "fagenorn/nix-config run-final.sh")
        self.assertEqual(self.kind(["/bin/sh", "-e", "/tmp/seed/s3481-verifyalpha.sh"]),
                         "fagenorn/nix-config s-verifyalpha.sh")
        self.assertEqual(self.kind(["/home/u/tmp/3482/job2.sh"]), "fagenorn/nix-config job.sh")
        self.assertEqual(self.kind(["python3", "-m", "unittest", "x"]), "fagenorn/nix-config python3")
        self.assertEqual(self.kind(["bash", "-c", "make 1"]), "fagenorn/nix-config bash")
        self.assertEqual(self.kind(["/nix/store/abc-dotnet/bin/dotnet", "test"]), "fagenorn/nix-config dotnet")
        self.assertEqual(self.kind(["just", "test"], None), f"{verify_history.NO_REPOSITORY} just test")

        old = line(command="just --justfile /tmp/x/justfile")
        older = line(command="bash /tmp/3480/run-final.sh")
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / verify_history.HISTORY_FILE
            for record in (line(), old, older, line(kind="custom kind", ci=True)):
                verify_history.append(path, record)
            records, skipped = verify_history.read(path)
            by_identity, _, _ = verify_history.read_from(path, None, 0)
        self.assertEqual(skipped, 0)
        self.assertEqual([record["kind"] for record in records],
                         ["fagenorn/nix-config just build", "fagenorn/nix-config just",
                          "fagenorn/nix-config run-final.sh", "custom kind"])
        self.assertEqual([record["ci"] for record in records], [False, False, False, True])
        self.assertEqual([record["kind"] for record in by_identity], [record["kind"] for record in records])

        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}):
            written = [verify_history.entry(REPOSITORY, ["just", "test"], STARTED, 0.0, 0.0, 0, None, account=account)
                       for account in (None, "anis", "_github-runner-1", "github-runner", "_github-runner-")]
        self.assertEqual([record["ci"] for record in written], [False, False, True, False, True])
        for record in written:
            json.dumps(record)
            self.assertEqual(record["kind"], "fagenorn/nix-config just test")


if __name__ == "__main__":
    unittest.main()
