"""The claims commands' recorded parity corpus replays the same on today's Python.

`tests/claims_parity.py` replays `tests/fixtures/claims-parity/*.json` against the implementation on
its command line, by default the Python source entries. A stand-in that prints a different line is
reported `differs (stdout)` and the replay exits 1, so a difference cannot pass unseen.
"""
import contextlib
import functools
import importlib.util
import io
import json
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

TIER = "integration"

HERE = Path(__file__).resolve().parent
HARNESS = HERE / "claims_parity.py"
CORPUS = HERE / "fixtures" / "claims-parity"
LAUNCHER = HERE / "claims_parity_clock.py"
PREVIOUS = f"{sys.executable} {LAUNCHER}"  # the previous generation of the `then` steps: the in-tree Python
VERBS = ("acquire", "renew", "release", "status")

# Runs the Python entry on the harness's fake clock (its launcher) and changes the one line it prints.
DIFFERENT = f'''\
import subprocess, sys
done = subprocess.run([sys.executable, {str(LAUNCHER)!r}, *sys.argv[1:]],
                      capture_output=True, text=True)
sys.stderr.write(done.stderr)
sys.stdout.write("a different line\\n" + done.stdout)
sys.exit(done.returncode)
'''

# Ignores the clock: sleeps for real, then prints the one line the planted case recorded.
SLEEPS_FOR_REAL = '''\
import time
time.sleep(6)
print("done")
'''
REAL_SLEEP, LIMIT = 6, 2

# Runs the real Python entry, then rewrites each cache entry it wrote with another count.
DIFFERENT_CACHE = '''\
import json, os, subprocess, sys
from pathlib import Path
done = subprocess.run([sys.executable, "-m", "agent_tools.claims.owner_actions", *sys.argv[1:]],
                      capture_output=True, text=True, input=sys.stdin.read())
sys.stderr.write(done.stderr)
sys.stdout.write(done.stdout)
for path in Path(os.environ["HOME"], ".agents", "state", "owner-actions").rglob("*.json"):
    entry = json.loads(path.read_text(encoding="utf-8"))
    entry["count"] += 1
    path.write_text(json.dumps(entry, sort_keys=True) + "\\n", encoding="utf-8")
sys.exit(done.returncode)
'''

# Runs the real Python entry, then rewrites each cache entry it wrote with CRLF line endings.
CRLF_CACHE = '''\
import os, subprocess, sys
from pathlib import Path
done = subprocess.run([sys.executable, "-m", "agent_tools.claims.owner_actions", *sys.argv[1:]],
                      capture_output=True, text=True, input=sys.stdin.read())
sys.stderr.write(done.stderr)
sys.stdout.write(done.stdout)
for path in Path(os.environ["HOME"], ".agents", "state", "owner-actions").rglob("*.json"):
    path.write_bytes(path.read_bytes().replace(b"\\n", b"\\r\\n"))
sys.exit(done.returncode)
'''


# The wording of Python 3.11's argparse, whose output the recorded 3.13 corpus must still match.
OLD_CHOICES = ('{"detail": "argument command: invalid choice: \'steal\' (choose from \'acquire\', \'renew\', '
               '\'land\')", "error": "usage"}\n')
NEW_CHOICES = ('{"detail": "argument command: invalid choice: \'steal\' (choose from acquire, renew, '
               'land)", "error": "usage"}\n')
OLD_USAGE = ("usage: forge-claim park [-h] --repo REPO --issue ISSUE --holder HOLDER --stop\n"
             "                        STOP\n\noptions:\n  -h, --help       show this help message and exit\n")
NEW_USAGE = ("usage: forge-claim park [-h] --repo REPO --issue ISSUE --holder HOLDER\n"
             "                        --stop STOP\n\noptions:\n  -h, --help       show this help message and exit\n")


def harness():
    spec = importlib.util.spec_from_file_location("claims_parity_under_test", HARNESS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def replay(*args: str) -> tuple[int, str]:
    done = subprocess.run([sys.executable, str(HARNESS), *args], capture_output=True, text=True, timeout=600)
    return done.returncode, done.stdout


@functools.cache
def full_replay() -> tuple[int, str]:
    """The replay of the whole corpus, run once: the tests that read one family of it read this output."""
    return replay("--previous-forge-claim", PREVIOUS)


class ClaimsParityTest(unittest.TestCase):
    def test_forge_claim_verbs_replay_same_on_python(self):
        self.assertTrue((CORPUS / "forge-claim.json").is_file(), "the recorded corpus is missing")
        self.assertTrue(HARNESS.is_file(), "the replay harness is missing")
        code, out = full_replay()
        lines = out.splitlines()
        summary = re.fullmatch(r"parity: (\d+) cases, 0 differ", lines[-1]) if lines else None
        self.assertIsNotNone(summary, out)
        count = int(summary.group(1))
        self.assertGreater(count, 0)
        self.assertEqual(code, 0, out)
        self.assertEqual([line for line in lines[:-1] if line.endswith(": same")], lines[:-1])
        self.assertEqual(len(lines) - 1, count)
        for verb in VERBS:
            self.assertTrue(any(line.startswith(f"{verb}/") for line in lines), f"no {verb} case in {out}")

        with tempfile.TemporaryDirectory() as tmp:
            stand_in = Path(tmp) / "stand_in.py"
            stand_in.write_text(DIFFERENT, encoding="utf-8")
            code, out = replay("--forge-claim", f"{sys.executable} {stand_in}", "--previous-forge-claim", PREVIOUS)
        lines = out.splitlines()
        forge = [line for line in lines[:-1] if not line.startswith("owner-actions/")]
        self.assertEqual(code, 1, out)
        self.assertEqual(lines[-1], f"parity: {count} cases, {len(forge)} differ")
        self.assertTrue(forge, out)
        self.assertEqual([line for line in forge if line.endswith(": differs (stdout)")], forge)
        self.assertEqual([line for line in lines[:-1] if line not in forge and line.endswith(": same")],
                         [line for line in lines[:-1] if line not in forge])
        self.assertEqual(len(lines) - 1, count)

    def test_the_recorded_forge_claim_corpus_holds_the_three_rollback_cases_and_a_different_previous_reading_differs(self):
        recorded = json.loads((CORPUS / "forge-claim.json").read_text(encoding="utf-8"))["cases"]
        rollback = {case["name"]: case for case in recorded if case["name"].startswith("rollback/")}
        heads = {name: (" ".join(case["argv"][:2 if case["argv"][0] != "acquire" else 1]),
                        " ".join(case["then"]["argv"][:2 if case["then"]["argv"][0] != "status" else 1]))
                 for name, case in rollback.items()}
        self.assertEqual(heads, {"rollback/acquire-then-status": ("acquire", "status"),
                                 "rollback/owner-action-post-then-owner-action-status":
                                     ("owner-action post", "owner-action status"),
                                 "rollback/land-acquire-then-land-status": ("land acquire", "land status")})
        for case in rollback.values():
            self.assertEqual(sorted(case["result"]["then"]), ["exit", "gh", "stdout"])

        code, out = replay("--only", "rollback/")  # a case with a `then` step and no previous generation named
        self.assertEqual((code, out), (2, ""))
        done = subprocess.run([sys.executable, str(HARNESS), "--only", "rollback/"], capture_output=True, text=True)
        self.assertIn("--previous-forge-claim", done.stderr)

        code, out = replay("--only", "rollback/", "--previous-forge-claim", PREVIOUS)
        self.assertEqual((code, out.splitlines()), (0, [*(f"{name}: same" for name in rollback), "parity: 3 cases, 0 differ"]))

        done = subprocess.run([sys.executable, str(HARNESS), "--only", "rollback/", "--previous-forge-claim",
                               "python3 tests/claims_parity_clock.py"], cwd=HERE.parent, capture_output=True, text=True)
        self.assertEqual(done.stdout.splitlines()[-1], "parity: 3 cases, 0 differ", done.stdout)  # the CI step's spelling

        with tempfile.TemporaryDirectory() as tmp:
            stand_in = Path(tmp) / "stand_in.py"
            stand_in.write_text(DIFFERENT, encoding="utf-8")
            code, out = replay("--only", "rollback/", "--previous-forge-claim", f"{sys.executable} {stand_in}")
        self.assertEqual((code, out.splitlines()),
                         (1, [*(f"{name}: differs (then stdout)" for name in rollback), "parity: 3 cases, 3 differ"]))

    def test_only_accepts_several_prefixes(self):
        module = harness()
        module.run_case = lambda case, prefix, previous=None: case["result"]  # every case replays same, with no subprocess
        result = {"exit": 0, "stdout": "", "gh": []}
        with tempfile.TemporaryDirectory() as tmp:
            names = ["acquire/one", "acquire/two", "usage/one", "status/one"]
            document = {"command": "forge-claim", "cases": [{"name": name, "result": result} for name in names]}
            (Path(tmp) / "forge-claim.json").write_text(json.dumps(document), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = module.replay(Path(tmp), {"forge-claim": []}, "acquire,usage")
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().splitlines(),
                         ["acquire/one: same", "acquire/two: same", "usage/one: same", "parity: 3 cases, 0 differ"])

    def test_only_refuses_an_empty_prefix_instead_of_selecting_every_case(self):
        code, out = replay("--only", "acquire,")
        self.assertEqual(code, 2, out)
        self.assertEqual(out, "")
        self.assertEqual(harness().only_prefixes(""), ("",))
        self.assertEqual(harness().only_prefixes("acquire,usage"), ("acquire", "usage"))
        with self.assertRaises(ValueError):
            harness().only_prefixes(",")

    def test_a_case_that_waits_on_real_time_is_refused(self):
        planted = {"name": "land/acquire/waits-on-real-time", "argv": ["land", "status"], "stdin": None, "env": {},
                   "arrange": {"labels": False, "store": False, "comments": []},
                   "result": {"exit": 0, "stdout": "done\n", "gh": []}}
        with tempfile.TemporaryDirectory() as tmp:
            corpus = Path(tmp) / "corpus"
            corpus.mkdir()
            (corpus / "forge-claim.json").write_text(
                json.dumps({"command": "forge-claim", "cases": [planted]}), encoding="utf-8")
            stand_in = Path(tmp) / "stand_in.py"
            stand_in.write_text(SLEEPS_FOR_REAL, encoding="utf-8")
            prefixes = {"forge-claim": [sys.executable, str(stand_in)], "owner-actions": []}

            def run_replay(limit):
                module, out = harness(), io.StringIO()
                module.REAL_LIMIT = limit
                started = time.monotonic()
                with contextlib.redirect_stdout(out):
                    code = module.replay(corpus, prefixes)
                return code, out.getvalue(), time.monotonic() - started

            code, out, took = run_replay(LIMIT)
            self.assertEqual(out.splitlines(), ["land/acquire/waits-on-real-time: refused (waited on real time)",
                                                "parity: 1 cases, 1 differ"])
            self.assertEqual(code, 1)
            self.assertLess(took, REAL_SLEEP - 1)

            code, out, took = run_replay(REAL_SLEEP * 5)
            self.assertEqual(out.splitlines(), ["land/acquire/waits-on-real-time: same", "parity: 1 cases, 0 differ"])
            self.assertEqual(code, 0)
            self.assertGreaterEqual(took, REAL_SLEEP)

    def test_land_replays_same_on_python(self):
        code, whole = full_replay()  # the first replay's output: the land cases are not run a second time
        self.assertEqual(code, 0, whole)
        recorded = json.loads((CORPUS / "forge-claim.json").read_text(encoding="utf-8"))["cases"]
        land = [case for case in recorded if case["name"].startswith("land/")]
        lines = [line for line in whole.splitlines() if line.startswith("land/")]
        self.assertGreater(len(lines), 0, "the corpus holds no land case")
        self.assertEqual(lines, [f"{case['name']}: same" for case in land])
        for part in ("acquire", "acquire-wait", "release", "forget", "status", "refresh", "hold", "usage", "help"):
            self.assertTrue(any(line.startswith(f"land/{part}/") for line in lines), f"no land/{part}/ case in {whole}")
        self.assertIn("land acquire --branch --lease --repo --sha", [case["form"] for case in land])
        self.assertIn("land hold --branch --detach --repo --sha", [case["form"] for case in land])
        forget = next(case for case in land if case["name"] == "land/forget/drops-only-its-registrations")
        deleted = [next(part for part in argv if part.startswith("name="))[len("name="):]
                   for argv in (call["argv"] for call in forget["result"]["gh"]) if argv[-1] == f"after={'0' * 40}"]
        self.assertEqual(deleted, ["refs/agent-locks/land-return/main/freed-7-1793959000",
                                   "refs/agent-locks/land-return/main/1793958900-7-1793959140"])  # pull request 7's only
        self.assertEqual(sorted(argv[1] for case in land for argv in case["result"].get("spawned", [])),
                         ["hold", "hold", "keep", "keep", "keep"])

    def test_owner_action_replays_same_on_python(self):
        code, out = replay("--only", "owner-action/")
        lines = out.splitlines()
        summary = re.fullmatch(r"parity: (\d+) cases, 0 differ", lines[-1]) if lines else None
        self.assertIsNotNone(summary, out)
        count = int(summary.group(1))
        self.assertGreater(count, 0, "the corpus holds no owner-action case")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(lines) - 1, count)
        self.assertEqual([line for line in lines[:-1] if line.startswith("owner-action/") and line.endswith(": same")],
                         lines[:-1])

    def test_owner_actions_replays_same_on_python(self):
        self.assertTrue((CORPUS / "owner-actions.json").is_file(), "the recorded corpus is missing")
        code, out = replay("--only", "owner-actions/")
        lines = out.splitlines()
        summary = re.fullmatch(r"parity: (\d+) cases, 0 differ", lines[-1]) if lines else None
        self.assertIsNotNone(summary, out)
        count = int(summary.group(1))
        self.assertGreater(count, 0, "the corpus holds no owner-actions case")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(lines) - 1, count)
        self.assertEqual([line for line in lines[:-1] if line.endswith(": same")], lines[:-1])
        for form in ("refresh/", "fleet-refresh/", "statusline/"):
            self.assertTrue(any(line.startswith(f"owner-actions/{form}") for line in lines),
                            f"no {form} case in {out}")

        with tempfile.TemporaryDirectory() as tmp:
            stand_in = Path(tmp) / "stand_in.py"
            stand_in.write_text(DIFFERENT_CACHE, encoding="utf-8")
            code, out = replay("--only", "owner-actions/", "--owner-actions", f"{sys.executable} {stand_in}")
        lines = out.splitlines()
        self.assertEqual(code, 1, out)
        differing = [line for line in lines[:-1] if line.endswith(": differs (cache)")]
        self.assertTrue(differing, out)
        self.assertEqual(lines[-1], f"parity: {count} cases, {len(differing)} differ")
        rest = [line for line in lines[:-1] if line not in differing]
        self.assertEqual([line for line in rest if line.endswith(": same")], rest)
        self.assertTrue(all(line.startswith("owner-actions/refresh/") or line.startswith("owner-actions/fleet-refresh/")
                            for line in differing), out)

    def test_argparse_wording_that_differs_between_pythons_is_not_a_difference(self):
        differences = harness().differences
        self.assertEqual(differences({"stdout": NEW_CHOICES}, {"stdout": OLD_CHOICES}), [])
        self.assertEqual(differences({"stdout": NEW_USAGE}, {"stdout": OLD_USAGE}), [])
        self.assertEqual(differences({"stdout": NEW_CHOICES}, {"stdout": OLD_CHOICES.replace("renew", "extend")}),
                         ["stdout"])
        self.assertEqual(differences({"stdout": NEW_USAGE}, {"stdout": OLD_USAGE.replace("--stop", "--halt")}),
                         ["stdout"])
        self.assertEqual(differences({"stdout": '{"a": 1}\n'}, {"stdout": '{"a":  1}\n'}), ["stdout"])

    def test_a_cache_written_with_crlf_line_endings_differs(self):
        with tempfile.TemporaryDirectory() as tmp:
            stand_in = Path(tmp) / "stand_in.py"
            stand_in.write_text(CRLF_CACHE, encoding="utf-8")
            code, out = replay("--only", "owner-actions/", "--owner-actions", f"{sys.executable} {stand_in}")
        self.assertEqual(code, 1, out)
        self.assertTrue([line for line in out.splitlines() if line.endswith(": differs (cache)")], out)


if __name__ == "__main__":
    unittest.main()
