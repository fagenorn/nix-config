"""The one gate every console browser test passes before it touches playwright (#2586).

`chromium_or_skip(test)` skips the test unless playwright imports and a Chromium launches; with
CONSOLE_REQUIRE_CHROMIUM set, it fails the test instead, so a run that must have a browser never
reports a browser test as skipped. `LAUNCH_ARGS` is what each launch passes.
"""
import os
import unittest

LAUNCH_ARGS = ["--no-sandbox", "--disable-dev-shm-usage"]


def chromium_or_skip(test: unittest.TestCase) -> None:
    """Skip the test unless Playwright is installed and can launch a Chromium; with CONSOLE_REQUIRE_CHROMIUM set, fail."""
    absent = test.fail if os.environ.get("CONSOLE_REQUIRE_CHROMIUM") else test.skipTest
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        absent("playwright is not installed")
    with sync_playwright() as pw:
        try:
            pw.chromium.launch(args=LAUNCH_ARGS).close()
        except Error as err:
            absent(f"no Chromium to launch: {err}")
