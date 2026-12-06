"""The fail-proof engine sources name no language and no test tool (issue 2139, AC4).

The engine proves a project's declared tests through the contract's commands and one common
results form; the adapter for a language or a test tool lives in each project's contract and
scripts. A word-boundary scan over the engine's own sources refuses a fixed list of such names,
and a planted fixture proves the scan itself catches each of them.
"""

import re
import unittest
from pathlib import Path

from agent_tools.delivery import fail_proof

TIER = "fast"  # reads a few source files and scans text; standard library only

PROCEDURES = Path(fail_proof.__file__).parent / "procedures"
SOURCES = (Path(fail_proof.__file__), PROCEDURES / "prove.md", PROCEDURES / "prove-answer.md",
           PROCEDURES / "prove-fix.md")

WORDS = ("python", "pytest", "unittest", "dotnet", "xunit", "nunit", "jest", "vitest", "node",
         "npm", "cargo", "go test", "rspec", "test-files", "suite-runner")  # the last two: this repository's own commands
SUFFIXES = ("py", "cs", "ts")
NAMES = re.compile(
    r"\b(?:" + "|".join(re.escape(word).replace(r"\ ", r"\s+") for word in WORDS) + r")\b"
    r"|\.(?:" + "|".join(SUFFIXES) + r")\b", re.IGNORECASE)

PLANTED = """\
runs python, then pytest or unittest, dotnet, xunit, nunit, jest, vitest, node, npm, cargo,
go  test and rspec, test-files and suite-runner on tests/test_a.py, Tests.cs and a.test.ts
"""
PLANTED_NAMES = {name.lower() for name in WORDS} | {f".{suffix}" for suffix in SUFFIXES}
NOT_NAMES = "a nodes list, pythonic, the cargoes, a gotest-free run, a pie.cst and .tsv column"


def names_in(text: str) -> set[str]:
    return {re.sub(r"\s+", " ", match.group(0).lower()) for match in NAMES.finditer(text)}


class FailProofAgnosticTests(unittest.TestCase):
    def test_fail_proof_sources_name_no_language_or_test_tool(self):
        # The scan proves itself first: it catches every listed name in the planted fixture and
        # none of the near misses, so an empty result below means the sources are clean.
        self.assertEqual(names_in(PLANTED), PLANTED_NAMES)
        self.assertEqual(names_in(NOT_NAMES), set())
        self.assertTrue(SOURCES[0].is_file(), SOURCES[0])
        found = {path.name: sorted(names_in(path.read_text(encoding="utf-8")))
                 for path in SOURCES if path.is_file()}
        self.assertEqual({name: hits for name, hits in found.items() if hits}, {})


if __name__ == "__main__":
    unittest.main()
