"""The claims commands' recorded parity corpus replays the same on today's Python, and its comparisons catch a difference.

`tests/claims_parity.py` replays `tests/fixtures/claims-parity/*.json` against the implementation on
its command line; only `forge-claim` has a default, the Python source entry. A stand-in that prints a different line is
reported `differs (stdout)` and the replay exits 1, so a difference cannot pass unseen. The `owner-actions`
cache and `then` comparisons are tested on planted corpora with stand-in implementations, and a selection
that needs an `owner-actions` implementation no option names is refused, never skipped.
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

# The forge-claim cases a replay without an owner-actions implementation selects: every prefix of the corpus
# that is not `owner-actions/`.
FORGE_PREFIXES = "acquire,renew,release,park,status,usage,help,land/,owner-action/"

# The planted owner-actions case: a refresh with the cache it leaves recorded, then a `then` statusline step.
# Its recorded values are written here, not recorded from an implementation.
PLANTED_CASE = {
    "name": "owner-actions/rollback/planted", "argv": ["refresh", "--repo", "octo/widgets"], "stdin": None, "env": {},
    "arrange": {"store": False, "labels": False, "record_cache": True},
    "then": {"argv": ["statusline"], "stdin": "", "cwd": "<ROOT>/home"},
    "result": {"exit": 0, "stdout": "refreshed\n", "gh": [],
               "cache": {"octo/widgets": '{"count": 2}\n'}, "then": {"exit": 0, "stdout": "owner 2\n"}},
}


def refresher(count=2, eol="\n"):
    """A stand-in `owner-actions` that writes one cache entry (its count and line ending as given) and prints `refreshed`."""
    return f'''\
import os
from pathlib import Path
path = Path(os.environ["HOME"], ".agents", "state", "owner-actions", "octo", "widgets.json")
path.parent.mkdir(parents=True)
path.write_bytes(('{{"count": {count}}}' + {eol!r}).encode())
print("refreshed")
'''


def previous(line="owner 2", code=0):
    """A stand-in previous `owner-actions` whose statusline prints `line` and exits `code`."""
    return f"import sys\nprint({line!r})\nsys.exit({code})\n"


# A stand-in previous `owner-actions` that reads the cache the refresh left under its HOME and prints `owner <count>`:
# run before the refresh, or under another HOME, it finds no cache and fails.
READS_THE_CACHE = '''\
import json, os
from pathlib import Path
path = Path(os.environ["HOME"], ".agents", "state", "owner-actions", "octo", "widgets.json")
print("owner", json.loads(path.read_text())["count"])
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


def replay_with_stderr(*args: str) -> tuple[int, str, str]:
    done = subprocess.run([sys.executable, str(HARNESS), *args], capture_output=True, text=True, timeout=600)
    return done.returncode, done.stdout, done.stderr


def replay(*args: str) -> tuple[int, str]:
    code, out, _ = replay_with_stderr(*args)
    return code, out


@functools.cache
def full_replay() -> tuple[int, str]:
    """The replay of every forge-claim case, run once: the tests that read one family of it read this output."""
    return replay("--only", FORGE_PREFIXES)


def planted_replay(tmp: str, case: dict, *options: str) -> tuple[int, str]:
    """The replay of a corpus holding only `case`, as an `owner-actions` document, with the stand-in implementations
    `options` names (each `--option` followed by the stand-in's source)."""
    corpus = Path(tmp) / "corpus"
    corpus.mkdir()
    (corpus / "owner-actions.json").write_text(json.dumps({"command": "owner-actions", "cases": [case]}),
                                               encoding="utf-8")
    argv = ["--corpus", str(corpus)]
    for index in range(0, len(options), 2):
        stand_in = Path(tmp) / f"stand_in_{index}.py"
        stand_in.write_text(options[index + 1], encoding="utf-8")
        argv += [options[index], f"{sys.executable} {stand_in}"]
    return replay(*argv)


class ClaimsParityTest(unittest.TestCase):
    def test_forge_claim_verbs_replay_same_on_python(self):
        """Unchanged assertions, kept as a regression guard. Its replay now selects only the forge-claim cases,
        because owner-actions has no Python default after this change; forge-claim parity holds before and after."""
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
        recorded = json.loads((CORPUS / "forge-claim.json").read_text(encoding="utf-8"))["cases"]
        self.assertEqual([line[: -len(": same")] for line in lines[:-1]], [case["name"] for case in recorded])
        for verb in VERBS:
            self.assertTrue(any(line.startswith(f"{verb}/") for line in lines), f"no {verb} case in {out}")

        with tempfile.TemporaryDirectory() as tmp:
            stand_in = Path(tmp) / "stand_in.py"
            stand_in.write_text(DIFFERENT, encoding="utf-8")
            code, out = replay("--only", FORGE_PREFIXES, "--forge-claim", f"{sys.executable} {stand_in}")
        lines = out.splitlines()
        forge = lines[:-1]
        self.assertEqual(code, 1, out)
        self.assertEqual(lines[-1], f"parity: {count} cases, {len(forge)} differ")
        self.assertTrue(forge, out)
        self.assertEqual([line for line in forge if line.endswith(": differs (stdout)")], forge)
        self.assertEqual(len(lines) - 1, count)

    def test_an_implementation_prefix_that_names_no_executable_is_a_usage_error(self):
        for option, diagnostic in (("", "names no command"), ("   ", "names no command"), ("''", "names no command"),
                                   ('""', "names no command"), ("'unclosed", "No closing quotation")):
            for flag in ("--forge-claim", "--owner-actions", "--previous-owner-actions"):
                with self.subTest(flag=flag, option=option):
                    # A forge-claim-only selection, so no missing option could end the run before the prefix is read.
                    code, out, err = replay_with_stderr("--only", "help", flag, option)
                    self.assertEqual((code, out), (2, ""), err)
                    self.assertEqual(err.splitlines()[-1].split(": error: ", 1)[-1], f"{flag} {diagnostic}")
                    self.assertNotIn("Traceback", err)

    def test_the_real_time_limit_is_one_deadline_for_a_case_and_its_then_step(self):
        slow = "import time\ntime.sleep(2)\n"  # each step alone is under the limit, the two together are over it
        with tempfile.TemporaryDirectory() as tmp:
            corpus = Path(tmp) / "corpus"
            corpus.mkdir()
            (corpus / "owner-actions.json").write_text(
                json.dumps({"command": "owner-actions", "cases": [PLANTED_CASE]}), encoding="utf-8")
            refresh, then = Path(tmp) / "refresh.py", Path(tmp) / "then.py"
            refresh.write_text(slow + refresher(), encoding="utf-8")
            then.write_text(slow + previous(), encoding="utf-8")
            prefixes = {"owner-actions": [sys.executable, str(refresh)],
                        "previous-owner-actions": [sys.executable, str(then)]}

            def run_replay(limit):
                module, out = harness(), io.StringIO()
                module.REAL_LIMIT = limit
                with contextlib.redirect_stdout(out):
                    code = module.replay(module.select_cases(corpus), prefixes)
                return code, out.getvalue().splitlines()

            self.assertEqual(run_replay(3), (1, ["owner-actions/rollback/planted: refused (waited on real time)",
                                                 "parity: 1 cases, 1 differ"]))
            self.assertEqual(run_replay(30), (0, ["owner-actions/rollback/planted: same", "parity: 1 cases, 0 differ"]))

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
                code = module.replay(module.select_cases(Path(tmp), "acquire,usage"), {"forge-claim": []})
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().splitlines(),
                         ["acquire/one: same", "acquire/two: same", "usage/one: same", "parity: 3 cases, 0 differ"])

    def test_a_replay_reads_the_corpus_once(self):
        """Structure guard for this change's refactor of the replay harness (case selection moved into
        select_cases). Main's harness already read the corpus once, so it passes before and after; it keeps the
        refactor from reading it twice."""
        module = harness()
        module.run_case = lambda case, prefix, previous=None: case["result"]
        reads = []
        load = module.load_corpus
        module.load_corpus = lambda directory: reads.append(directory) or load(directory)
        with tempfile.TemporaryDirectory() as tmp:
            result = {"exit": 0, "stdout": "", "gh": []}
            document = {"command": "forge-claim", "cases": [{"name": "acquire/one", "result": result}]}
            (Path(tmp) / "forge-claim.json").write_text(json.dumps(document), encoding="utf-8")
            argv, sys.argv = sys.argv, ["claims_parity.py", "--corpus", tmp, "--only", "acquire"]
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    code = module.main()
            finally:
                sys.argv = argv
        self.assertEqual((code, len(reads)), (0, 1))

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
                    code = module.replay(module.select_cases(corpus), prefixes)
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

    def test_the_recorded_owner_actions_corpus_holds_the_rollback_case(self):
        recorded = json.loads((CORPUS / "owner-actions.json").read_text(encoding="utf-8"))["cases"]
        self.assertEqual(len(recorded), 60)
        rollback = [case for case in recorded if case["name"].startswith("owner-actions/rollback/")]
        self.assertEqual([case["name"] for case in rollback],
                         ["owner-actions/rollback/net-refresh-then-previous-statusline"])
        case = rollback[0]
        self.assertEqual(case["argv"], ["refresh", "--repo", "octo/widgets"])
        self.assertEqual(case["then"]["argv"], ["statusline"])
        # The line the statusline prints for a refreshed entry of two waiting items and one answered, read from
        # the documented `owner <count> (oldest <days>d), answered <n>` shape (the label is dated in
        # the future, so its age is the zero days of a stable line).
        self.assertEqual(case["result"]["then"], {"exit": 0, "stdout": "owner 2 (oldest 0d), answered 1\n"})
        for form in ("refresh/", "fleet-refresh/", "statusline/"):
            self.assertTrue(any(c["name"].startswith(f"owner-actions/{form}") for c in recorded), f"no {form} case")

    def test_a_planted_case_replays_same_and_a_different_cache_differs(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out = planted_replay(tmp, PLANTED_CASE, "--owner-actions", refresher(),
                                       "--previous-owner-actions", previous())
        self.assertEqual((code, out.splitlines()), (0, ["owner-actions/rollback/planted: same", "parity: 1 cases, 0 differ"]))
        for stand_in in (refresher(count=3), refresher(eol="\r\n")):  # another count; CRLF line endings
            with self.subTest(stand_in=stand_in), tempfile.TemporaryDirectory() as tmp:
                code, out = planted_replay(tmp, PLANTED_CASE, "--owner-actions", stand_in,
                                           "--previous-owner-actions", previous())
            self.assertEqual((code, out.splitlines()), (1, ["owner-actions/rollback/planted: differs (cache)",
                                                            "parity: 1 cases, 1 differ"]))

    def test_the_then_step_reads_the_cache_the_refresh_left_in_the_shared_home(self):
        for count, expected in ((2, "same"), (3, "differs (cache, then stdout)")):
            with self.subTest(count=count), tempfile.TemporaryDirectory() as tmp:
                code, out = planted_replay(tmp, PLANTED_CASE, "--owner-actions", refresher(count=count),
                                           "--previous-owner-actions", READS_THE_CACHE)
            self.assertEqual(out.splitlines()[0], f"owner-actions/rollback/planted: {expected}", out)

    def test_a_then_step_that_prints_or_exits_differently_differs(self):
        for stand_in, part in ((previous(line="another line"), "then stdout"), (previous(code=3), "then exit")):
            with self.subTest(part=part), tempfile.TemporaryDirectory() as tmp:
                code, out = planted_replay(tmp, PLANTED_CASE, "--owner-actions", refresher(),
                                           "--previous-owner-actions", stand_in)
            self.assertEqual((code, out.splitlines()), (1, [f"owner-actions/rollback/planted: differs ({part})",
                                                            "parity: 1 cases, 1 differ"]))

    def test_an_owner_actions_selection_without_an_implementation_is_refused_not_skipped(self):
        # The recorded corpus: no Python entry runs an owner-actions case, so the option is named, nothing is replayed.
        with tempfile.TemporaryDirectory() as tmp:
            stand_in = Path(tmp) / "stand_in.py"
            stand_in.write_text(refresher(), encoding="utf-8")
            for args, option in (
                (("--only", "owner-actions/"), "--owner-actions"),
                ((), "--owner-actions"),
                (("--only", "owner-actions/rollback/", "--owner-actions", f"{sys.executable} {stand_in}"),
                 "--previous-owner-actions"),
                (("--only", "owner-actions/", "--owner-actions", "   "), "--owner-actions"),
                (("--only", "owner-actions/rollback/", "--owner-actions", f"{sys.executable} {stand_in}",
                  "--previous-owner-actions", ""), "--previous-owner-actions"),
            ):
                with self.subTest(args=args):
                    code, out, err = replay_with_stderr(*args)
                    self.assertEqual((code, out), (2, ""))
                    self.assertIn(option, err.splitlines()[-1])

    def test_argparse_wording_that_differs_between_pythons_is_not_a_difference(self):
        differences = harness().differences
        self.assertEqual(differences({"stdout": NEW_CHOICES}, {"stdout": OLD_CHOICES}), [])
        self.assertEqual(differences({"stdout": NEW_USAGE}, {"stdout": OLD_USAGE}), [])
        self.assertEqual(differences({"stdout": NEW_CHOICES}, {"stdout": OLD_CHOICES.replace("renew", "extend")}),
                         ["stdout"])
        self.assertEqual(differences({"stdout": NEW_USAGE}, {"stdout": OLD_USAGE.replace("--stop", "--halt")}),
                         ["stdout"])
        self.assertEqual(differences({"stdout": '{"a": 1}\n'}, {"stdout": '{"a":  1}\n'}), ["stdout"])


if __name__ == "__main__":
    unittest.main()
