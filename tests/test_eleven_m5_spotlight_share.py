"""What eleven-m5's comment and README say about Spotlight's CPU share (issue 2472).

Reads the text of `background-load.nix` (its `#` header comment) and the README's Background load section:
both must say the share is not yet established and give the check that makes a later figure trustworthy,
and neither may state an mds or mds_stores percentage as measured.
Run: just agent-workflow-tests
"""
import re
import unittest
from pathlib import Path

TIER = "fast"

HOST = Path(__file__).resolve().parents[1] / "hosts" / "darwin" / "eleven-m5"
MEASURED_SHARE = re.compile(
    r"\b(?:mds(?:_stores)?|spotlight(?:'s)?)\b(?:\s*[:=]?\s*\d|[^.\n]{0,40}\d+(?:\.\d+)?\s*%)", re.IGNORECASE)


def prose(text: str) -> str:
    """`text` lower-cased on one line, with Markdown backticks and `#` comment markers dropped."""
    return re.sub(r"\s+", " ", re.sub(r"^\s*#+ ?|`", "", text, flags=re.MULTILINE)).lower()


def nix_comment() -> str:
    lines = (HOST / "background-load.nix").read_text().splitlines()
    return "\n".join(line for line in lines if line.lstrip().startswith("#"))


def readme_section() -> str:
    text = (HOST / "README.md").read_text()
    start = re.search(r"^## Background load$", text, re.MULTILINE)
    assert start is not None, "README.md has no Background load section"
    end = re.search(r"^## ", text[start.end():], re.MULTILINE)
    return text[start.start():start.end() + (end.start() if end else len(text))]


class SpotlightShareTest(unittest.TestCase):
    def test_a_share_stated_for_spotlight_by_name_or_by_its_daemons_is_caught(self):
        for sentence in ("Spotlight consumed 30% of one core.", "mds_stores used 12.5 %.", "mds: 14.8", "Spotlight's share is 9%"):
            with self.subTest(sentence=sentence):
                self.assertNotEqual(MEASURED_SHARE.findall(sentence), [])
        self.assertEqual(MEASURED_SHARE.findall("Spotlight's share is not yet established."), [])

    def test_the_comment_and_readme_state_spotlights_share_as_unestablished_with_the_root_process_check(self):
        for place, text in (("background-load.nix", nix_comment()), ("README.md", readme_section())):
            with self.subTest(place=place):
                words = prose(text)
                self.assertIn("not yet established", words)
                self.assertRegex(words, r"may not have seen mds(?:_stores)?|may or may not have seen mds")
                self.assertRegex(words, r"top_cpu[^.]*runs as the owner")
                self.assertRegex(
                    words, r"first day line[^.]*non-zero cpu figure[^.]*root process[^.]*configd")
                self.assertEqual(MEASURED_SHARE.findall(text), [], text)
                self.assertNotRegex(text, r"(?i)spotlight is off")
        self.assertRegex(readme_section(), r"(?m)^### Spotlight$")

    def test_no_part_of_the_readme_states_a_share_for_spotlight(self):
        # A guard, not a regression test: it passes without this change because main's README never carried
        # issue 1790's "Spotlight is off" section. It would fail at 17124f98c, 1790's unmerged branch, where that
        # section stated "mds 0.0-0.2" as measured. It stays to stop any later edit from stating a Spotlight share
        # as measured before the root-process check has passed. The CPU use and Python start-ups sections are no
        # place for a measured mds figure either.
        self.assertEqual(MEASURED_SHARE.findall((HOST / "README.md").read_text()), [])


if __name__ == "__main__":
    unittest.main()
