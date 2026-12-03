"""agent_platform.state_root and read_registry against the shared fixture (issue 2201)."""
import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.project_contract import agent_platform as ap

TIER = "fast"  # a temp HOME with a few files, a FIFO and links; nothing else is run

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "fleet-registry-cases.json"

HOMES = {"empty": "", "relative": "relative-home"}


class SharedFleetRegistryFixtureTest(unittest.TestCase):
    """tests/fixtures/fleet-registry-cases.json is the reading both languages hold; the .NET
    ProjectContract reads the same file, so an edit to it is re-judged by both."""

    @classmethod
    def setUpClass(cls):
        cls.cases = json.loads(FIXTURE.read_text("utf-8"))

    def test_every_fixture_case_holds_in_python(self):
        ids = []
        for section, check in (("state_root", self.check_state_root), ("registry", self.check_registry)):
            self.assertTrue(self.cases[section], section)
            for case in self.cases[section]:
                ids.append(case["id"])
                with self.subTest(case["id"]):
                    check(case)
        self.assertEqual(len(ids), len(set(ids)), "case ids are unique")

    def check_state_root(self, case):
        with mock.patch.dict(os.environ, {"HOME": case["home"]}):
            self.assertEqual(str(ap.state_root()), case["expect"])

    def check_registry(self, case):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp) / "home"
            home.mkdir()
            self.build(home, case["setup"])
            if case["home"] == "temp":
                home_value = str(home)
            elif case["home"] == "linked":
                home_value = f"{temp}/link/../home"
            else:
                home_value = HOMES[case["home"]]
            with mock.patch.dict(os.environ, {"HOME": home_value}):
                expect = case["expect"]
                if "refused" in expect:
                    with self.assertRaises(ap.PlatformManifestError) as raised:
                        ap.read_registry()
                    refusal = expect["refused"]
                    self.assertEqual(raised.exception.repair_id, refusal["repair_id"])
                    self.assertEqual(raised.exception.violations, refusal["violations"])
                else:
                    self.assertEqual(ap.read_registry(), expect["entries"])

    def build(self, home, setup):
        kind = setup["kind"]
        registry = home / ".agents" / "state" / "fleet" / "registry.json"
        if kind == "absent":
            return
        if kind in ("dangling_link_parent",):
            registry.parent.parent.mkdir(parents=True)
            registry.parent.symlink_to(home / "nowhere")
            return
        if kind in ("linked_text", "linked_dangling_parent"):
            self.build_linked(home, setup)
            return
        registry.parent.mkdir(parents=True)
        if kind == "text":
            registry.write_bytes(setup["text"].encode("utf-8"))
        elif kind == "base64":
            registry.write_bytes(base64.b64decode(setup["data"], validate=True))
        elif kind == "directory":
            registry.mkdir()
        elif kind == "fifo":
            os.mkfifo(registry)
        elif kind == "dangling_link_file":
            registry.symlink_to(home / "nowhere")
        else:
            self.fail(f"unknown setup kind {kind}")

    def build_linked(self, home, setup):
        """temp/link links to temp/deep/target, so temp/link/../home is temp/deep/home to the kernel
        and temp/home to a reader that folds the `..` away first; the decoy sits at the lexical one."""
        temp = home.parent
        (temp / "deep" / "target").mkdir(parents=True)
        (temp / "link").symlink_to(temp / "deep" / "target")
        decoy = home / ".agents" / "state" / "fleet"
        decoy.mkdir(parents=True)
        (decoy / "registry.json").write_bytes(setup["decoy"].encode("utf-8"))
        fleet = temp / "deep" / "home" / ".agents" / "state" / "fleet"
        if setup["kind"] == "linked_text":
            fleet.mkdir(parents=True)
            (fleet / "registry.json").write_bytes(setup["text"].encode("utf-8"))
        else:
            fleet.parent.mkdir(parents=True)
            fleet.symlink_to(temp / "nowhere")


if __name__ == "__main__":
    unittest.main()
