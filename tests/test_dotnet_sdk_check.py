"""The flake check `agent-tools-dotnet-prebuilt-sdk` of `lib/agent-tools-dotnet-sdk-check.nix`.

One class runs the shell block between `# vmr-begin` and `# vmr-end` of the Nix text against a
fabricated store of `.drv` files. The other evaluates the flake, reads the real derivation closures
of the .NET package, its tests check and the formatter's SDK, runs the check's script over them,
checks that the check builds none of those three, and builds the check for this system.
Run: just agent-workflow-tests
"""

import hashlib
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

try:
    from . import accounts_sandbox
except ImportError:  # run directly: no parent package, and tests/ is sys.path[0]
    import accounts_sandbox

TIER = "integration"  # this module evaluates and builds the flake check

ROOT = Path(__file__).resolve().parent.parent
SYSTEMS = ("x86_64-linux", "aarch64-darwin")
EVAL_TIMEOUT = 1200
NIX = ["nix", "--extra-experimental-features", "nix-command flakes"]
CHECK = ROOT / "lib" / "agent-tools-dotnet-sdk-check.nix"
CHECK_NAME = "agent-tools-dotnet-prebuilt-sdk"
PACKAGE = "agent-tools-dotnet-0.1.0.drv"
TESTS = "agent-tools-dotnet-tests-0.1.0.drv"
TOOLS = "agent-platform-dotnet-tools.drv"
SDK = "dotnet-sdk-wrapped-10.0.301.drv"
LEAF = "bash-5.3.drv"
VMR = "dotnet-vmr-10.0.301.drv"
VMR_DEPS = "dotnet-vmr-deps-nuget-deps.drv"
LOOKALIKE = "not-dotnet-vmr-1.drv"
ROOTS = (
    ("agent-tools-dotnet", PACKAGE),
    ("agent-tools-dotnet-tests", TESTS),
    ("agent-platform.dotnet-tools", TOOLS),
)
ATTRIBUTES = (
    "packages.{s}.agent-tools-dotnet",
    "checks.{s}.agent-tools-dotnet-tests",
    "packages.{s}.agent-platform.dotnet-tools",
)


def nix(*args):
    done = subprocess.run(
        list(args),
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=EVAL_TIMEOUT,
        env=accounts_sandbox.unsandboxed_environment(),
    )
    if done.returncode != 0:
        raise AssertionError(f"{' '.join(args)} failed:\n{done.stderr[-4000:]}")
    return done.stdout


def evaluation_command(attribute):
    # --no-eval-cache: with a warm evaluation cache, Nix can fail to decode the derivation string
    # context of a cached string value (this check's buildCommand) and raises "Bad String Context
    # element". The flag skips the cache read, so the evaluation does not depend on cache state.
    return [*NIX, "eval", "--no-eval-cache", "--raw", f"{ROOT}#{attribute}"]


def evaluate(attribute):
    return nix(*evaluation_command(attribute))


def block_text():
    text = CHECK.read_text(encoding="utf-8")
    found = re.search(r"^[ \t]*# vmr-begin\n(.*?)^[ \t]*# vmr-end\n", text, re.S | re.M)
    assert found, "lib/agent-tools-dotnet-sdk-check.nix has no vmr-begin/vmr-end block"
    return found.group(1)


def bash(script, env):
    return subprocess.run(
        ["bash", "-c", "set -eu -o pipefail\n" + script],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


class VmrBlockTest(unittest.TestCase):
    """The block over a fabricated store of `.drv` files."""

    def setUp(self):
        self.store = tempfile.mkdtemp(prefix="vmrstore")
        self.tmp = tempfile.mkdtemp(prefix="vmrtmp")
        self.addCleanup(subprocess.run, ["rm", "-rf", self.store, self.tmp], check=False)
        self.paths = {}

    def path(self, name):
        digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:32]
        return f"{self.store}/{digest}-{name}"

    def drv(self, name, refs=(), args=(), env=()):
        target = self.path(name)
        body = "".join(f'("{ref}",["out"]),' for ref in refs)
        arguments = ",".join(f'"{arg}"' for arg in args)
        variables = ",".join(f'("{key}","{value}")' for key, value in env)
        Path(target).write_text(
            f'Derive([("out","")],[{body}],[],"x","b",[{arguments}],[{variables}])', encoding="utf-8")
        self.paths[name] = target
        return target

    def clean_store(self):
        self.drv(LEAF)
        self.drv(SDK, [self.path(LEAF)])
        for _, name in ROOTS:
            self.drv(name, [self.path(SDK)])

    def block(self):
        code = block_text()
        for token, name in (("${packageDrv}", PACKAGE), ("${testsDrv}", TESTS), ("${toolsDrv}", TOOLS)):
            self.assertIn(token, code)
            code = code.replace(token, self.path(name))
        self.assertNotIn("${", code)
        return code

    def run_block(self, env=None, prelude=""):
        environment = {**os.environ, "NIX_STORE": self.store, "TMPDIR": self.tmp}
        if env is not None:
            environment = env(environment)
        done = bash(prelude + self.block(), environment)
        return done.returncode, done.stderr

    def test_closures_without_dotnet_vmr_pass(self):
        self.clean_store()
        self.assertEqual(0, self.run_block()[0])

    def test_a_closure_reaching_dotnet_vmr_fails(self):
        for name, root in ROOTS:
            with self.subTest(root=name):
                self.clean_store()
                self.drv(VMR)
                mid = self.drv("mid-1.drv", [self.path(VMR)])
                self.drv(root, [self.path(SDK), mid])
                status, message = self.run_block()
                self.assertEqual(1, status)
                self.assertIn(f"{name} reaches dotnet-vmr, the source-built .NET SDK", message)
                self.assertIn(self.path(VMR), message)

    def test_the_vmr_deps_derivation_counts(self):
        self.clean_store()
        self.drv(VMR_DEPS)
        self.drv(LEAF, [self.path(VMR_DEPS)])
        status, message = self.run_block()
        self.assertEqual(1, status)
        self.assertIn(self.path(VMR_DEPS), message)

    def test_a_name_that_only_contains_dotnet_vmr_passes(self):
        self.clean_store()
        self.drv(LOOKALIKE)
        self.drv(SDK, [self.path(LEAF), self.path(LOOKALIKE)])
        self.assertEqual(0, self.run_block()[0])

    def test_a_missing_root_fails(self):
        for name, root in ROOTS:
            with self.subTest(root=name):
                self.clean_store()
                Path(self.path(root)).unlink()
                status, message = self.run_block()
                self.assertEqual(1, status)
                self.assertIn(f"a derivation {name} reaches, is not readable", message)

    def test_a_missing_referenced_derivation_fails(self):
        self.clean_store()
        missing = self.path("unwritten-1.drv")
        self.drv(SDK, [self.path(LEAF), missing])
        status, message = self.run_block()
        self.assertEqual(1, status)
        self.assertIn(missing, message)
        self.assertIn("is not readable", message)

    def test_a_reference_that_is_not_a_derivation_is_not_followed(self):
        self.clean_store()
        self.drv(SDK, [self.path(LEAF), self.path("source")])
        self.assertEqual(0, self.run_block()[0])

    def test_an_unset_store_fails(self):
        self.clean_store()
        status, message = self.run_block(env=lambda environment: {k: v for k, v in environment.items() if k != "NIX_STORE"})
        self.assertEqual(1, status)
        self.assertIn("NIX_STORE is not set", message)

    def test_a_derivation_path_outside_the_input_derivations_is_not_a_dependency(self):
        self.clean_store()
        unwritten = self.path("discarded-1.drv")
        self.drv(SDK, [self.path(LEAF)], args=["--exclude", unwritten], env=[("excluded", unwritten)])
        self.assertEqual(0, self.run_block()[0])

    def test_a_path_that_only_looks_like_an_input_derivation_is_not_followed(self):
        self.clean_store()
        self.drv(VMR)
        text = f'(\\"{self.path(VMR)}\\",[\\"out\\"])'
        self.drv(SDK, [self.path(LEAF)], env=[("note", text)])
        self.assertEqual(0, self.run_block()[0])

    def test_a_wide_level_does_not_exceed_the_argument_limit(self):
        self.clean_store()
        siblings = [self.drv(f"sibling-{number:05d}.drv", [self.path(LEAF)]) for number in range(5000)]
        self.drv(SDK, [self.path(LEAF), *siblings])
        status, message = self.run_block(prelude="ulimit -s 1024 2> /dev/null || true\n")
        self.assertEqual((0, ""), (status, message))
        self.drv(VMR)
        self.drv("sibling-04999.drv", [self.path(VMR)])
        status, message = self.run_block(prelude="ulimit -s 1024 2> /dev/null || true\n")
        self.assertEqual(1, status)
        self.assertIn(self.path(VMR), message)

    def test_a_reference_ending_drv_json_is_not_followed(self):
        self.clean_store()
        self.drv(SDK, [self.path(LEAF), self.path("schema.drv.json")])
        self.assertEqual(0, self.run_block()[0])


def derivation_sets(raw):
    """(input derivation basenames, input source basenames) of a `nix derivation show` document."""
    document = json.loads(raw)
    candidates = list(document.get("derivations", document).values()) if isinstance(document, dict) else []
    if len(candidates) != 1 or not isinstance(candidates[0], dict):
        raise AssertionError(f"unrecognised derivation document:\n{raw}")
    entry = candidates[0]
    inputs = entry.get("inputs") if isinstance(entry.get("inputs"), dict) else {}
    drvs = entry["inputDrvs"] if "inputDrvs" in entry else inputs.get("drvs")
    srcs = entry["inputSrcs"] if "inputSrcs" in entry else inputs.get("srcs")
    if drvs is None or srcs is None:
        raise AssertionError(f"unrecognised derivation document:\n{raw}")
    return ({os.path.basename(p) for p in drvs}, {os.path.basename(p) for p in srcs})


class FlakeWiringTest(unittest.TestCase):
    """The real flake outputs."""

    def test_every_evaluation_skips_the_evaluation_cache(self):
        command = evaluation_command("packages.x.y")
        self.assertIn("--no-eval-cache", command)
        self.assertEqual("eval", command[command.index("--no-eval-cache") - 1])

    def test_no_dotnet_build_reaches_the_source_built_sdk(self):
        for system in SYSTEMS:
            for template in ATTRIBUTES:
                attribute = template.format(s=system)
                with self.subTest(attribute=attribute):
                    drv = evaluate(f"{attribute}.drvPath")
                    requisites = nix("nix-store", "--query", "--requisites", drv).split()
                    vmr = [p for p in requisites if re.sub(r"^/nix/store/[0-9a-z]{32}-", "", p).startswith("dotnet-vmr-")]
                    self.assertEqual([], vmr)

    def test_the_checks_script_passes_on_each_systems_real_closures(self):
        for system in SYSTEMS:
            with self.subTest(system=system):
                evaluate(f"checks.{system}.{CHECK_NAME}.drvPath")
                script = evaluate(f"checks.{system}.{CHECK_NAME}.buildCommand")
                with tempfile.TemporaryDirectory() as tmp:
                    out = Path(tmp) / "out"
                    base = accounts_sandbox.unsandboxed_environment() or dict(os.environ)
                    env = {**base, "NIX_STORE": "/nix/store", "TMPDIR": tmp, "out": str(out)}
                    done = bash(script, env)
                    self.assertEqual(0, done.returncode, done.stderr)
                    self.assertTrue(out.exists())

    def test_the_check_builds_none_of_the_dotnet_builds(self):
        for system in SYSTEMS:
            with self.subTest(system=system):
                roots = {
                    "agent-tools-dotnet": evaluate(f"packages.{system}.agent-tools-dotnet.drvPath"),
                    "agent-tools-dotnet-tests": evaluate(f"checks.{system}.agent-tools-dotnet-tests.drvPath"),
                    "agent-platform.dotnet-tools": evaluate(f"packages.{system}.agent-platform.dotnet-tools.drvPath"),
                }
                check = f"checks.{system}.{CHECK_NAME}"
                check_drv = evaluate(f"{check}.drvPath")
                input_drvs, input_srcs = derivation_sets(nix(*NIX, "derivation", "show", check_drv))
                store = os.path.dirname(check_drv)
                for name, drv in roots.items():
                    base = os.path.basename(drv)
                    self.assertIn(base, input_srcs, f"{name} is not an input source")
                    self.assertNotIn(base, input_drvs, f"{name} is an input derivation")
                forbidden = {os.path.basename(drv) for drv in roots.values()}
                for input_drv in sorted(input_drvs):
                    for requisite in nix("nix-store", "--query", "--requisites", f"{store}/{input_drv}").split():
                        base = os.path.basename(requisite)
                        self.assertNotIn(base, forbidden, f"{input_drv} reaches {base}")
                        self.assertFalse(re.sub(r"^[0-9a-z]{32}-", "", base).startswith("dotnet-vmr-"), f"{input_drv} reaches {base}")
                lines = {line.strip() for line in evaluate(f"{check}.buildCommand").splitlines()}
                for name, drv in roots.items():
                    self.assertIn(f"lacks_vmr {name} {drv}", lines)
                done = subprocess.run(
                    [*NIX, "eval", "--no-eval-cache", "--json", f"{ROOT}#{check}.exportReferencesGraph"],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    timeout=EVAL_TIMEOUT,
                    env=accounts_sandbox.unsandboxed_environment(),
                )
                self.assertTrue(done.returncode != 0 or done.stdout.strip() == "null", done.stdout)

    def test_the_check_builds_on_this_system(self):
        current = nix(*NIX, "eval", "--impure", "--raw", "--expr", "builtins.currentSystem")
        self.assertIn(current, SYSTEMS)
        done = subprocess.run(
            [*NIX, "build", "--no-link", "--no-eval-cache", f"{ROOT}#checks.{current}.{CHECK_NAME}"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=EVAL_TIMEOUT,
            env=accounts_sandbox.unsandboxed_environment(),
        )
        self.assertEqual(0, done.returncode, done.stderr[-4000:])


if __name__ == "__main__":
    unittest.main()
