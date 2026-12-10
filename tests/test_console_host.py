"""The view names the host the console is served from: the derivation, the service and the screenshots."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.console import guest, signin_run
from agent_tools.console.view import derive_view, encode_view

from . import console_screenshot_stand_ins as stand_ins
from . import console_screenshots as shots
from . import console_test_support as support
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .test_console_service import Case

TIER = "integration"  # the service cases start the console's loopback service


class HostViewTest(unittest.TestCase):
    def test_the_view_names_the_host_it_is_given(self) -> None:
        self.assertEqual(derive_view([], host="eleven-m5")["host"], "eleven-m5")
        self.assertIsNone(derive_view([])["host"])


class HostGuestTest(unittest.TestCase):
    def test_a_guest_view_carries_no_host_key(self) -> None:
        for host in ("eleven-m5", None):
            with self.subTest(host=host):
                owner = derive_view([], host=host)
                self.assertIn("host", owner)
                self.assertNotIn("host", guest.scrub(owner))
                self.assertNotIn("host", json.loads(encode_view(guest.scrub(owner))))


class HostServiceTest(Case):
    def test_the_view_names_the_host_the_service_was_given(self) -> None:
        svc = self.start(support.entries(1), host_name="eleven-m5")
        svc.refresh()
        self.assertEqual(json.loads(svc.view_bytes)["host"], "eleven-m5")

    def test_the_view_names_this_machine_by_default(self) -> None:
        with mock.patch.object(signin_run.socket, "gethostname", return_value="studio.local"):
            svc = self.start(support.entries(1))
        svc.refresh()
        self.assertEqual(json.loads(svc.view_bytes)["host"], "studio")


class HostShotTest(unittest.TestCase):
    def test_the_shots_name_one_fixed_host(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            now_s = time.time()
            fixture = shots.build_fixture(Path(tmp).resolve(), "live-several", now_s)
            svc = shots.start_service(fixture, now_s)
            try:
                view = support.published_view(svc)
            finally:
                svc.close()
        self.assertEqual(stand_ins.SCREENSHOT_HOST, "eleven-m5")
        self.assertEqual(view["host"], stand_ins.SCREENSHOT_HOST)
