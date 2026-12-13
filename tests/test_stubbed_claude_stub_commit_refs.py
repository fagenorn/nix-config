"""The stubbed launcher's `@start:<k>` and `@commit:<k>` references name the k-th commit of an entry, counting from 1."""
import importlib.util
import unittest
from pathlib import Path

TIER = "fast"  # pure function over a list of head pairs

STUB = Path(__file__).resolve().parent / "fixtures" / "engine-stubbed-run" / "claude_stub.py"
MADE = [("s1", "c1"), ("s2", "c2")]


def load():
    spec = importlib.util.spec_from_file_location("stubbed_claude_stub", STUB)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CommitRefsTest(unittest.TestCase):
    def test_a_reference_names_the_start_or_the_commit_of_the_kth_commit(self):
        reply = {"a": "@start:1", "b": ["@commit:2"], "c": "plain"}

        self.assertEqual(load().named_heads(reply, MADE), {"a": "s1", "b": ["c2"], "c": "plain"})

    def test_a_reference_outside_one_to_the_number_of_commits_is_refused_not_read_as_the_last_commit(self):
        for name in ("@commit:0", "@start:0", "@commit:3"):
            with self.subTest(name), self.assertRaises(ValueError):
                load().named_heads({"commit": name}, MADE)


if __name__ == "__main__":
    unittest.main()
