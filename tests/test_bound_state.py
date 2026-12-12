"""What a machine looks like at a moment: its load, its disk rates, its held slots and the switch-on marker (issue 2716).

Runs `agent_tools.delivery.bound_state` in-process against temporary slot directories and a fixture program standing in for
the machine readers (`VERIFY_SLOT_MACHINE`).
Run: just agent-workflow-tests
"""

import fcntl
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.delivery import bound_state, verify_queue
from agent_tools.hosts import build_slot, slot_ancestry

TIER = "fast"

MACHINE = """#!{python}
import json, sys
path = {counter!r}
with open(path) as handle:
    calls = int(handle.read() or 0)
with open(path, "w") as handle:
    handle.write(str(calls + 1))
print(json.dumps({{"load_1min": 1.5, "read_bytes": 1000 + calls * 8000000, "written_bytes": 2000 + calls * 20000000}}))
"""


class BoundStateTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch = Path(scratch.name)
        self.verify, self.build = self.scratch / "verify", self.scratch / "build"
        self.verify.mkdir()
        self.build.mkdir()

    def program(self, name, text):
        path = self.scratch / name
        path.write_text(text)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return str(path)

    def hold(self, path):
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
        self.addCleanup(lambda: os.close(descriptor) if descriptor >= 0 else None)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return descriptor

    def test_a_reading_names_the_load_the_disk_rates_the_held_slots_with_kinds_and_the_switch_on_marker(self):
        counter = self.scratch / "calls"
        counter.write_text("0")
        machine = self.program("machine", MACHINE.format(python=sys.executable, counter=str(counter)))
        with mock.patch.dict(os.environ, {"VERIFY_SLOT_MACHINE": machine}), \
                mock.patch.object(bound_state, "time") as clock:
            clock.monotonic.side_effect = [100.0, 102.0]
            first, second = bound_state.counters(), bound_state.counters()
        self.assertEqual((first.load_1min, first.read_bytes, first.written_bytes), (1.5, 1000, 2000), "load or counters")
        self.assertEqual(bound_state.rates(first, second), (4000000.0, 10000000.0), "read and write bytes per second")

        verify = self.hold(self.verify / verify_queue.slot_name(verify_queue.SHORT_LANE, 0))
        verify_queue.record_holder(verify, "example/alpha", "just test")
        build = self.hold(self.build / slot_ancestry.SLOT_FILE.format(index=0))
        build_slot._write(build, build_slot._claim_bytes(build_slot.Claim("example/beta just build", 1, time.time())))
        self.assertEqual(bound_state.held_slots(self.verify, self.build, 1), [
            {"slot": "verify-short", "kind": "example/alpha just test"},
            {"slot": "build", "kind": "example/beta just build"}], "held slots with their kinds")
        self.assertEqual(bound_state.held_slots(self.verify, self.build, None)[-1]["slot"], "verify-short")

        self.assertIs(bound_state.switch_on(self.build), False, "no marker is held yet")
        marker = build_slot._hold_activation(self.build)
        self.assertIs(bound_state.switch_on(self.build), True, "the activation marker is held")
        os.close(marker)
        self.assertIs(bound_state.switch_on(self.build), False, "the marker was released")

        failing = self.program("failing", f"#!{sys.executable}\nimport sys\nsys.exit(3)\n")
        with mock.patch.dict(os.environ, {"VERIFY_SLOT_MACHINE": failing}):
            broken, again = bound_state.counters(), bound_state.counters()
        self.assertEqual((broken.load_1min, broken.read_bytes, broken.written_bytes), (None, None, None))
        self.assertEqual(bound_state.rates(broken, again), (None, None))


if __name__ == "__main__":
    unittest.main()
