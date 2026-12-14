"""Which held checks are a command and not a decision for Home (issue 2837, ADR-console-146): one pure rule, a path into the
repository together with a `--flag` or an `exit N` phrase.

Run: just test-files tests/test_console_home_commands.py
"""
import unittest

from agent_tools.console import home

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures

TIER = "fast"

MEMORY_FLOOR = ("On eleven-m5, does home/common/verify-pending/checks/memory-floor week --activated d1a0559... exit 0 with panics [] "
                "and jetsam_exits 0, the 7 days after the activation on eleven-m5?")


class CommandCheckTest(unittest.TestCase):
    def test_only_a_repository_path_with_a_flag_or_an_exit_phrase_is_a_command(self):
        for text, expected in (
                (MEMORY_FLOOR, True),
                ("Does scripts/check run clean with --strict on this host?", True),  # a path and a flag
                ("Does bin/probe finish and exit 2 when the host is out of memory?", True),  # a path and an exit phrase
                ("Does ~/Downloads stay clean?", False),  # a home path is no repository path
                ("Does ~/Downloads/archive stay clean with --dry-run?", False),
                ("Does /var/log/system.log stay clean with --quiet?", False),  # an absolute path is none either
                ("Is --verbose output readable?", False),  # a flag with no path
                ("Is the invoice list easy to read?", False),
                ("Is the page docs/README.md easy to follow?", False),  # a path with no flag or exit phrase
                ("Is the invoice and/or the quote easy to read, and does it exit?", False),  # one segment is no path
                ("Does the page end 12-3 with --no path?", False)):
            with self.subTest(text=text):
                self.assertIs(home.is_command_check(text), expected)


if __name__ == "__main__":
    unittest.main()
