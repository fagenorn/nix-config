"""Contract tests for the conformance report schema, the resolver ladder,
the host domain and the engine's boundary.

Two seams run the engine against temporary repository roots and parse its
stdout. `run` starts the engine as a subprocess, the seam test_resolve_project.py
established (D16): the cases about the process use it (the CI exit code, usage
errors, stdout-only output and the read-only checks). `run_in_process` calls
`conformance.main` in this process under the same hermetic environment and the
requested working directory: the cases whose subject is the report use it,
through `doctor`. The modules are imported otherwise only for the seams no run
can reach.

This suite covers what `workflow_entry` and `local` judge — the ladder and the
host domain — plus the schema every consumer validates a report against and
the single exception boundary. The repository- and verification-domain
evaluators are in test_conformance_checks.py, and the registry's own closure,
purpose selection and the acceptance gate in test_conformance_registry.py."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

from .conformance_test_support import (
    INTEGRATION_REF, REPO_ROOT, HERMETIC_ENV, PlatformHome, ReportAssertions,
    Rebinding, commit_all, doctor, fixture, git, load_module, make_root,
    make_stub_bin, mutated_manifest, platform_env, run, run_in_process,
)
from .test_resolve_project import make_project_root, source_contract
from .test_resolve_schema_three import (
    make_schema_three_root, schema_three_contract, schema_two_equivalent,
)


def valid_report() -> dict:
    """A minimal schema-valid report: one failed check and the repair it names."""
    return {
        "schema_version": 1,
        "subject": {"project_id": "fagenorn/nix-config", "root": "/tmp/x",
                    "revision": None, "platform": {"system": "Darwin", "machine": "arm64"}},
        "request": {"purpose": "doctor", "offline": False,
                    "required_capabilities": [], "platform_target": "Darwin/arm64"},
        "outcome": {"status": "failed", "primary_check_id": "repository.contract.present"},
        "checks": [{"id": "repository.contract.present", "domain": "repository",
                    "subject_kind": "contract", "requirement": "required",
                    "status": "failed", "reason_code": "not_onboarded",
                    "repair_id": "onboarding.contract.missing", "facts": {}}],
        "repairs": [{"repair_id": "onboarding.contract.missing",
                     "module": "resolve-project", "safety_class": "user_action",
                     "operation": None}],
    }


def write_report(tmp: Path, mutate=None) -> Path:
    report = valid_report()
    if mutate is not None:
        mutate(report)
    path = tmp / "report.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    return path


# --------------------------------------------------------------------------
# The refusal table: one row per invariant, each mutation leaving exactly one
# violation reachable.
# --------------------------------------------------------------------------


def quiesce(report: dict) -> None:
    """Repair the collateral a mutation of the lone check would cascade into.

    Drops the repair that check names and resets the outcome to the one its
    remaining statuses imply, so a row is refused for the invariant it names
    and for nothing else.
    """
    report["checks"][0]["repair_id"] = None
    report["repairs"].clear()
    report["outcome"] = {"status": "passed", "primary_check_id": None}


def _extra_top_level_member(report: dict) -> None:
    report["extra"] = 1


def _missing_top_level_member(report: dict) -> None:
    report.pop("repairs")


def _timestamp_member(report: dict) -> None:
    report["subject"]["timestamp"] = 0


def _unknown_status(report: dict) -> None:
    report["checks"][0]["status"] = "skipped"


def _unknown_safety_class(report: dict) -> None:
    report["repairs"][0]["safety_class"] = "risky"


def _unknown_subject_kind(report: dict) -> None:
    report["checks"][0]["subject_kind"] = "widget"


def _dangling_repair_id(report: dict) -> None:
    report["repairs"].clear()


def _unreferenced_repair(report: dict) -> None:
    report["checks"][0]["repair_id"] = None


def _oversized_facts(report: dict) -> None:
    report["checks"][0]["facts"] = {f"k{index}": index for index in range(13)}


def _overlong_fact_string(report: dict) -> None:
    report["checks"][0]["facts"] = {"k": "x" * 201}


def _nested_object_fact(report: dict) -> None:
    report["checks"][0]["facts"] = {"k": {"a": 1}}


def _timestamp_fact_key(report: dict) -> None:
    report["checks"][0]["facts"] = {"created_at": 1}


def _unsorted_required_capabilities(report: dict) -> None:
    report["request"]["required_capabilities"] = ["worktrees", "tracker"]


def _repairs_out_of_order(report: dict) -> None:
    # A second failed check keeps `checks` sorted by id, and its repair sorts
    # after the one already there — so inserting it first makes `repairs`
    # descending while every other invariant still holds.
    report["checks"].append({
        "id": "repository.projection.fresh", "domain": "repository",
        "subject_kind": "projection", "requirement": "required",
        "status": "failed", "reason_code": "invalid_projection",
        "repair_id": "projection.regenerate", "facts": {}})
    report["repairs"].insert(0, {
        "repair_id": "projection.regenerate", "module": "resolve-project",
        "safety_class": "worktree", "operation": None})


def _failed_check_under_passed_outcome(report: dict) -> None:
    report["outcome"] = {"status": "passed", "primary_check_id": None}


def _required_not_run_under_passed_outcome(report: dict) -> None:
    check = report["checks"][0]
    check["status"] = "not_run"
    check["reason_code"] = "offline_constraint"
    report["outcome"] = {"status": "passed", "primary_check_id": None}


def _primary_check_id_names_a_passing_check(report: dict) -> None:
    report["checks"].append({
        "id": "verification.command.available", "domain": "verification",
        "subject_kind": "command", "requirement": "optional",
        "status": "passed", "reason_code": None, "repair_id": None,
        "facts": {}})
    report["outcome"]["primary_check_id"] = "verification.command.available"


def _suppressed_check_carrying_a_repair(report: dict) -> None:
    check = report["checks"][0]
    check["status"] = "suppressed"
    check["reason_code"] = None
    check["facts"] = {"suppressed_by": "x"}
    report["outcome"] = {"status": "passed", "primary_check_id": None}


def _suppressed_check_without_suppressed_by(report: dict) -> None:
    check = report["checks"][0]
    check["status"] = "suppressed"
    check["reason_code"] = None
    check["facts"] = {}
    quiesce(report)


def _passed_check_carrying_a_reason_code(report: dict) -> None:
    report["checks"][0]["status"] = "passed"
    quiesce(report)


REFUSALS = {
    "extra top-level member": (_extra_top_level_member, "/extra"),
    "missing top-level member": (_missing_top_level_member, "/repairs"),
    "timestamp member": (_timestamp_member, "/subject/timestamp"),
    "unknown status": (_unknown_status, "/checks/0/status"),
    "unknown safety class": (_unknown_safety_class, "/repairs/0/safety_class"),
    "unknown subject kind": (_unknown_subject_kind, "/checks/0/subject_kind"),
    "dangling repair id": (_dangling_repair_id, "/repairs"),
    "unreferenced repair": (_unreferenced_repair, "/repairs"),
    "oversized facts": (_oversized_facts, "/checks/0/facts"),
    "overlong fact string": (_overlong_fact_string, "/checks/0/facts/k"),
    "nested object fact": (_nested_object_fact, "/checks/0/facts/k"),
    "timestamp-named fact key": (_timestamp_fact_key, "/checks/0/facts/created_at"),
    "unsorted required capabilities": (
        _unsorted_required_capabilities, "/request/required_capabilities"),
    "repairs out of order": (_repairs_out_of_order, "/repairs"),
    "failed check under a passed outcome": (
        _failed_check_under_passed_outcome, "/outcome/status"),
    "required not_run under a passed outcome": (
        _required_not_run_under_passed_outcome, "/outcome/status"),
    "primary_check_id naming a passing check": (
        _primary_check_id_names_a_passing_check, "/outcome/primary_check_id"),
    "suppressed check carrying a repair": (
        _suppressed_check_carrying_a_repair, "/checks/0/repair_id"),
    "suppressed check without suppressed_by": (
        _suppressed_check_without_suppressed_by, "/checks/0/facts"),
    "passed check carrying a reason code": (
        _passed_check_carrying_a_reason_code, "/checks/0/reason_code"),
}


class ValidateReportTest(unittest.TestCase):
    """S2: the validator, as a subprocess."""

    def check(self, mutate, pointer: str) -> None:
        with fixture() as tmp:
            path = write_report(tmp, mutate)
            code, out, _ = run("validate-report", "--input", str(path))
            self.assertEqual(code, 2)
            payload = json.loads(out)
            self.assertEqual(payload["error"]["code"], "resolver_failure")
            self.assertIn(pointer, [v["pointer"] for v in payload["error"]["violations"]])

    def test_valid_report_is_accepted(self):
        with fixture() as tmp:
            path = write_report(tmp)
            code, out, _ = run("validate-report", "--input", str(path))
            self.assertEqual(code, 0, out)
            self.assertEqual(json.loads(out), {"valid": True})

    def test_each_schema_violation_is_refused_at_its_pointer(self):
        for name, (mutate, pointer) in REFUSALS.items():
            with self.subTest(case=name):
                self.check(mutate, pointer)

    def test_each_refusal_isolates_exactly_one_violation(self):
        """Every row names the one invariant it breaks and no other."""
        for name, (mutate, pointer) in REFUSALS.items():
            with self.subTest(case=name):
                with fixture() as tmp:
                    path = write_report(tmp, mutate)
                    _, out, _ = run("validate-report", "--input", str(path))
                    violations = json.loads(out)["error"]["violations"]
                    self.assertEqual([v["pointer"] for v in violations], [pointer])

    def test_violations_are_sorted_by_pointer(self):
        def two_violations(report: dict) -> None:
            report["subject"]["timestamp"] = 0
            report["request"]["offline"] = "no"

        with fixture() as tmp:
            path = write_report(tmp, two_violations)
            code, out, _ = run("validate-report", "--input", str(path))
            self.assertEqual(code, 2)
            pointers = [v["pointer"] for v in json.loads(out)["error"]["violations"]]
            self.assertEqual(pointers, ["/request/offline", "/subject/timestamp"])
            self.assertEqual(pointers, sorted(pointers))

    def test_unreadable_input_is_refused(self):
        code, out, _ = run("validate-report", "--input", "/nonexistent/report.json")
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out)["error"]["code"], "resolver_failure")

    def test_malformed_json_input_is_refused(self):
        with fixture() as tmp:
            path = tmp / "report.json"
            path.write_text("{", encoding="utf-8")
            code, out, _ = run("validate-report", "--input", str(path))
            self.assertEqual(code, 2)
            payload = json.loads(out)
            self.assertEqual(payload["error"]["code"], "resolver_failure")
            self.assertEqual(
                [v["pointer"] for v in payload["error"]["violations"]], [""])

    def test_unknown_subcommand_is_an_argparse_error(self):
        code, out, err = run("frobnicate")
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("usage:", err)


class InProcessRunTest(unittest.TestCase):
    """The in-process runner answers what the engine process answers and leaves this process as it found it."""

    def test_an_in_process_doctor_run_reports_what_the_engine_process_reports(self):
        def drifted(root: Path) -> None:
            (root / "AGENTS.md").write_text("drifted\n", encoding="utf-8")

        for name, mutate, purpose in (("clean", None, "doctor"), ("refused", drifted, "doctor"),
                                      ("refused entry", drifted, "workflow_entry")):
            with self.subTest(name, purpose=purpose), fixture() as tmp:
                root = make_root(tmp)
                if mutate is not None:
                    mutate(root)
                args = ("run", "--purpose", purpose, "--repo-root", str(root))
                environ, cwd = dict(os.environ), os.getcwd()
                inside = run_in_process(*args, cwd=tmp)
                self.assertEqual((dict(os.environ), os.getcwd()), (environ, cwd))
                child = run(*args, cwd=tmp)
                self.assertEqual(inside[0], child[0])
                self.assertEqual(json.loads(inside[1]), json.loads(child[1]))
                self.assertEqual(inside[2], child[2])
                if name == "refused":
                    self.assertEqual(json.loads(inside[1])["outcome"]["status"], "failed")
                if purpose == "workflow_entry":
                    self.assertEqual(inside[0], 2)

    def test_a_usage_error_maps_to_its_exit_code_and_the_environment_is_restored(self):
        environ = dict(os.environ)
        code, out, err = run_in_process("frobnicate")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("usage:", err)
        self.assertEqual(dict(os.environ), environ)


class CiExitTest(ReportAssertions, unittest.TestCase):
    """A red `ci` run exits 1 after printing its report; no other purpose
    turns a failed outcome into a non-zero exit."""

    def test_a_failed_ci_report_exits_one_and_still_prints_it(self):
        with fixture() as tmp:
            root = make_root(tmp)
            code, out, err = run("run", "--purpose", "ci", "--repo-root",
                                 str(root), "--require", "knowledge.hints")
            self.assertEqual(code, 1, err)
            report = json.loads(out)
            self.assertEqual(report["outcome"]["status"], "failed")
            self.assert_validates(report)
            for purpose in ("adoption", "fleet", "doctor"):
                with self.subTest(purpose=purpose):
                    code, out, err = run("run", "--purpose", purpose,
                                         "--repo-root", str(root),
                                         "--require", "knowledge.hints")
                    self.assertEqual(code, 0, err)
                    self.assertEqual(json.loads(out)["outcome"]["status"],
                                     "failed")


class RunReportShapeTest(ReportAssertions, unittest.TestCase):
    """AC1: both purposes emit a schema-valid report, differing in shape."""

    def test_doctor_on_a_clean_root_is_schema_valid_and_exits_zero(self):
        with fixture() as tmp:
            report, by_id = doctor(self, make_root(tmp))
            self.assertEqual(sorted(report), ["checks", "outcome", "repairs",
                                              "request", "schema_version", "subject"])
            self.assertGreater(len(by_id), 1)
            self.assertEqual([c["id"] for c in report["checks"]], sorted(by_id))
            self.assert_validates(report)

    def test_workflow_entry_on_a_broken_projection_is_one_root_cause(self):
        with fixture() as tmp:
            root = make_root(tmp)
            (root / "AGENTS.md").write_text("drifted\n", encoding="utf-8")
            code, out, err = run_in_process("run", "--purpose", "workflow_entry",
                                            "--repo-root", str(root))
            self.assertEqual(code, 2, err)
            report = json.loads(out)
            self.assertEqual([len(report["checks"]), len(report["repairs"])], [1, 1])
            check, repair = report["checks"][0], report["repairs"][0]
            self.assertEqual(
                [check["id"], check["subject_kind"], check["status"],
                 check["reason_code"], check["repair_id"]],
                ["repository.projection.fresh", "projection", "failed",
                 "invalid_projection", "projection.regenerate"])
            self.assertEqual(report["outcome"], {
                "status": "failed",
                "primary_check_id": "repository.projection.fresh"})
            self.assertEqual(repair["safety_class"], "worktree")
            self.assertEqual(repair["operation"],
                             {"subcommand": "write-projections", "args": []})
            self.assert_validates(report)


class ContractParseFailureTest(ReportAssertions, unittest.TestCase):
    """D33: a parse refusal fills every stage; no evaluator faces a None."""

    def broken(self, tmp):
        root = make_root(tmp)
        (root / ".agents/project.json").write_text("{ broken", encoding="utf-8")
        return root

    def test_doctor_fails_valid_and_suppresses_the_unreached_schema_stage(self):
        with fixture() as tmp:
            report, by_id = doctor(self, self.broken(tmp))
            self.assertEqual(by_id["repository.contract.valid"]["reason_code"],
                             "invalid_contract")
            schema = by_id["compatibility.contract.schema_supported"]
            self.assertEqual(
                [schema["status"], schema["facts"], schema["repair_id"]],
                ["suppressed", {"suppressed_by": "repository.contract.valid"}, None])
            self.assertEqual(report["outcome"]["primary_check_id"],
                             "repository.contract.valid")
            self.assert_validates(report)

    def test_workflow_entry_walks_past_the_suppressed_stage_to_the_root_cause(self):
        with fixture() as tmp:
            code, out, err = run_in_process("run", "--purpose", "workflow_entry",
                                            "--repo-root", str(self.broken(tmp)))
            self.assertEqual(code, 2, err)
            report = json.loads(out)
            self.assertEqual(len(report["checks"]), 1)
            self.assertEqual(report["checks"][0]["id"], "repository.contract.valid")
            self.assert_validates(report)


SCHEMA_CHECK_ID = "compatibility.contract.schema_supported"
LADDER_STAGE_IDS = (
    "repository.contract.present", SCHEMA_CHECK_ID, "repository.contract.valid",
    "repository.projection.fresh", "host.capability.required")
# The interval every platform case declares for itself, so no expectation
# below depends on what the committed contract happens to declare.
INTERVAL = {"min_inclusive": "1.0.0", "max_exclusive": "2.0.0"}


def with_contract(root: Path, **members) -> Path:
    """Replace top-level members of the fixture root's contract."""
    contract = root / ".agents/project.json"
    authored = json.loads(contract.read_text(encoding="utf-8"))
    authored.update(members)
    contract.write_text(json.dumps(authored, indent=2), encoding="utf-8")
    return root


class PlatformLadderTest(ReportAssertions, unittest.TestCase):
    """#147 D4-D6: the ladder binds the platform first and judges the interval
    on `compatibility.contract.schema_supported`, which carries the facts."""

    def entry_ids(self, root: Path, env: dict) -> list[str]:
        """The one root cause `workflow_entry` stops at, as check ids."""
        code, out, err = run_in_process("run", "--purpose", "workflow_entry",
                                        "--repo-root", str(root), env=env)
        self.assertEqual(code, 2, err)
        report = json.loads(out)
        self.assert_validates(report)
        return [check["id"] for check in report["checks"]]

    def test_a_broken_installation_fails_resolvable_at_the_platform_stage(self):
        cases = (("manifest", None, "platform.manifest.missing"),)
        for missing, manifest, repair_id in cases:
            with self.subTest(missing=missing), fixture() as tmp:
                root = make_root(tmp)
                env = platform_env(tmp, manifest)
                report, by_id = doctor(self, root, env=env)
                resolvable = by_id["repository.contract.resolvable"]
                self.assertEqual(
                    [resolvable["status"], resolvable["reason_code"],
                     resolvable["repair_id"], resolvable["facts"]],
                    ["failed", "resolver_failure", "conformance.internal",
                     {"stage": "platform", "resolver_repair_id": repair_id}])
                for check_id in LADDER_STAGE_IDS:
                    self.assertEqual(
                        [by_id[check_id]["status"], by_id[check_id]["facts"]],
                        ["suppressed",
                         {"suppressed_by": "repository.contract.resolvable"}])
                self.assertEqual(report["outcome"]["primary_check_id"],
                                 "repository.contract.resolvable")
                self.assert_validates(report)
                self.assertEqual(self.entry_ids(root, env),
                                 ["repository.contract.resolvable"])

    def test_an_incompatible_platform_or_schema_fails_schema_supported(self):
        cases = (
            ("platform_too_old", "0.9.0", 2, "/platform"),
            ("platform_too_new", "2.0.0", 2, "/platform"),
            # Platform 2.2.0 reads project schemas 2 and 3: 1 is retired, 4 does not exist.
            ("project_schema_unsupported", "1.4.2", 1, "/schema_version"),
            ("project_schema_unsupported", "1.4.2", 4, "/schema_version"),
        )
        for reason_code, version, schema, pointer in cases:
            with self.subTest(reason_code=reason_code, schema=schema), fixture() as tmp:
                root = with_contract(make_root(tmp), schema_version=schema,
                                     platform=INTERVAL)
                env = platform_env(
                    tmp, mutated_manifest(platform_version=version))
                report, by_id = doctor(self, root, env=env)
                check = by_id[SCHEMA_CHECK_ID]
                self.assertEqual(
                    [check["status"], check["reason_code"], check["repair_id"]],
                    ["failed", "unsupported_schema",
                     "contract.schema.unsupported"])
                self.assertEqual(check["facts"], {
                    "platform_version": version,
                    "supported_project_schemas": ["2", "3"],
                    "project_schema_version": schema,
                    "platform_min_inclusive": "1.0.0",
                    "platform_max_exclusive": "2.0.0",
                    "schema_reason_code": reason_code,
                    "violations": 1,
                    "first_pointer": pointer,
                })
                valid = by_id["repository.contract.valid"]
                self.assertEqual([valid["status"], valid["facts"]],
                                 ["suppressed", {"suppressed_by": SCHEMA_CHECK_ID}])
                self.assert_validates(report)
                self.assertEqual(self.entry_ids(root, env), [SCHEMA_CHECK_ID])

    def test_the_installed_schema_set_decides_schema_support(self):
        """Support comes from the installed manifest, not a constant or the
        committed set: widening it keeps a schema-2 contract admitted, narrowing it
        to schema 1 refuses one, and the facts name the installed set (D4, D6)."""
        base = {"platform_version": "1.4.2", "project_schema_version": 2,
                "platform_min_inclusive": "1.0.0",
                "platform_max_exclusive": "2.0.0"}
        cases = (
            ([2, 3], ["passed", None, None,
                      {**base, "supported_project_schemas": ["2", "3"]}]),
            ([1], ["failed", "unsupported_schema", "contract.schema.unsupported",
                   {**base, "supported_project_schemas": ["1"],
                    "schema_reason_code": "project_schema_unsupported",
                    "violations": 1, "first_pointer": "/schema_version"}]),
        )
        for versions, expected in cases:
            with self.subTest(versions=versions), fixture() as tmp:
                root = with_contract(make_root(tmp), platform=INTERVAL)
                env = platform_env(tmp, mutated_manifest(
                    platform_version="1.4.2", project_schema_versions=versions))
                report, by_id = doctor(self, root, env=env)
                check = by_id[SCHEMA_CHECK_ID]
                self.assertEqual(
                    [check["status"], check["reason_code"], check["repair_id"],
                     check["facts"]], expected)
                self.assert_validates(report)

    def test_a_malformed_interval_fails_valid_and_suppresses_schema_supported(self):
        with fixture() as tmp:
            root = with_contract(make_root(tmp), platform={
                "min_inclusive": "1.0", "max_exclusive": "2.0.0"})
            report, by_id = doctor(self, root)
            valid = by_id["repository.contract.valid"]
            self.assertEqual(
                [valid["status"], valid["reason_code"],
                 valid["facts"]["first_pointer"]],
                ["failed", "invalid_contract", "/platform/min_inclusive"])
            schema = by_id[SCHEMA_CHECK_ID]
            self.assertEqual(
                [schema["status"], schema["facts"]],
                ["suppressed", {"suppressed_by": "repository.contract.valid"}])
            self.assert_validates(report)

    def test_a_shape_violation_outranks_an_out_of_range_platform(self):
        """The range check runs only once shape validation has passed, so the
        root cause is the one `resolve` would refuse with (#147 D4)."""
        with fixture() as tmp:
            root = with_contract(make_root(tmp), platform=INTERVAL,
                                 unexpected_member=True)
            env = platform_env(tmp, mutated_manifest(platform_version="2.0.0"))
            _, by_id = doctor(self, root, env=env)
            self.assertEqual(
                [by_id["repository.contract.valid"]["status"],
                 by_id[SCHEMA_CHECK_ID]["status"]], ["failed", "suppressed"])
            self.assertEqual(self.entry_ids(root, env),
                             ["repository.contract.valid"])

    def test_a_compatible_root_passes_schema_supported_with_the_platform_facts(self):
        with fixture() as tmp:
            root = with_contract(make_root(tmp), platform=INTERVAL)
            env = platform_env(tmp, mutated_manifest(platform_version="1.4.2"))
            report, by_id = doctor(self, root, env=env)
            check = by_id[SCHEMA_CHECK_ID]
            self.assertEqual(
                [check["status"], check["reason_code"], check["repair_id"]],
                ["passed", None, None])
            self.assertEqual(check["facts"], {
                "platform_version": "1.4.2",
                "supported_project_schemas": ["2", "3"],
                "project_schema_version": 2,
                "platform_min_inclusive": "1.0.0",
                "platform_max_exclusive": "2.0.0",
            })
            self.assert_validates(report)


class NotOnboardedTest(unittest.TestCase):
    """D23, D28: identity is null rather than fabricated; the root is discovered."""

    def test_missing_contract_reports_not_onboarded_with_null_identity(self):
        with fixture() as tmp:
            code, out, _ = run_in_process("run", "--purpose", "workflow_entry",
                                          "--repo-root", str(tmp))
            self.assertEqual(code, 2)
            report = json.loads(out)
            self.assertEqual(report["checks"][0]["reason_code"], "not_onboarded")
            self.assertEqual(
                [report["subject"]["project_id"], report["subject"]["revision"],
                 report["subject"]["root"]], [None, None, str(tmp.resolve())])

    def test_doctor_suppresses_the_cascade_below_a_missing_contract(self):
        with fixture() as tmp:
            report, by_id = doctor(self, tmp)
            self.assertEqual(by_id["repository.contract.present"]["status"], "failed")
            downstream = by_id["compatibility.contract.schema_supported"]
            self.assertEqual(
                [downstream["status"], downstream["facts"]],
                ["suppressed", {"suppressed_by": "repository.contract.present"}])
            self.assertEqual(report["outcome"]["primary_check_id"],
                             "repository.contract.present")

    def test_omitting_repo_root_discovers_the_root_from_a_nested_directory(self):
        """D28: no --repo-root means the resolver's ancestor walk, not the cwd."""
        with fixture() as tmp:
            root = make_root(tmp)
            code, out, err = run_in_process("run", "--purpose", "doctor",
                                            cwd=root / ".agents/instructions")
            self.assertEqual(code, 0, err)
            report = json.loads(out)
            self.assertEqual(
                [report["subject"]["root"], report["subject"]["project_id"]],
                [str(root.resolve()), "fagenorn/nix-config"])


class SchemaTwoContractTest(ReportAssertions, unittest.TestCase):
    """Platform 2.0.0 resolves project schema 2 alone: conformance judges a schema-2
    contract as `resolve` does, and a schema-1 contract is not a supported schema."""

    def statuses(self, contract: dict) -> dict:
        root = make_project_root(contract)
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        report, by_id = doctor(self, root, "--offline")
        self.assert_validates(report)
        return {check_id: [c["status"], c["reason_code"], c["facts"]]
                for check_id, c in by_id.items()}

    def test_a_schema_two_contract_passes_the_contract_checks(self):
        got = self.statuses(source_contract())
        self.assertEqual(got["repository.contract.resolvable"][0], "passed")
        self.assertEqual(got["compatibility.contract.schema_supported"][0], "passed")

    def test_a_schema_one_contract_is_not_a_supported_schema(self):
        contract = source_contract()
        contract["schema_version"] = 1
        got = self.statuses(contract)
        self.assertNotEqual(got["compatibility.contract.schema_supported"][0], "passed")


class SchemaThreeContractTest(ReportAssertions, unittest.TestCase):
    """Conformance judges a schema-3 contract as it judges its schema-2 equivalent."""

    def test_a_schema_three_contract_is_judged_like_its_schema_two_equivalent(self):
        root3 = make_schema_three_root(schema_three_contract())
        self.addCleanup(shutil.rmtree, root3, ignore_errors=True)
        root2 = make_schema_three_root(schema_two_equivalent(schema_three_contract()))
        self.addCleanup(shutil.rmtree, root2, ignore_errors=True)
        report3, by3 = doctor(self, root3, "--offline")
        report2, by2 = doctor(self, root2, "--offline")
        self.assert_validates(report3)
        self.assert_validates(report2)
        self.assertEqual(by3["repository.contract.resolvable"]["status"], "passed")
        self.assertEqual(by3["compatibility.contract.schema_supported"]["status"], "passed")
        self.assertEqual(
            by3["compatibility.contract.schema_supported"]["facts"]["project_schema_version"], 3)
        self.assertEqual(sorted(by3), sorted(by2))
        for check_id in sorted(by3):
            with self.subTest(check_id):
                self.assertEqual(
                    [by3[check_id]["status"], by3[check_id]["reason_code"]],
                    [by2[check_id]["status"], by2[check_id]["reason_code"]])
                if check_id == "compatibility.contract.schema_supported":
                    continue
                facts3 = json.dumps(by3[check_id]["facts"], sort_keys=True).replace(
                    str(root3), "<root>")
                facts2 = json.dumps(by2[check_id]["facts"], sort_keys=True).replace(
                    str(root2), "<root>")
                self.assertEqual(facts3, facts2)


class RequiredCapabilityTest(ReportAssertions, unittest.TestCase):
    """--require reuses the resolver's own capability names, closed at the flag."""

    def test_an_unavailable_capability_blocks_workflow_entry(self):
        with fixture() as tmp:
            code, out, err = run_in_process("run", "--purpose", "workflow_entry",
                                            "--repo-root", str(make_root(tmp)),
                                            "--require", "knowledge.hints")
            self.assertEqual(code, 2, err)
            report = json.loads(out)
            self.assertEqual(len(report["checks"]), 1)
            check = report["checks"][0]
            self.assertEqual(
                [check["id"], check["status"], check["reason_code"],
                 check["repair_id"]],
                ["host.capability.required", "failed", "capability_unavailable",
                 "capability.required.unavailable"])
            self.assertEqual(report["request"]["required_capabilities"], ["knowledge.hints"])
            self.assert_validates(report)

    def test_repeated_requires_are_deduplicated_sorted_and_known_names(self):
        with fixture() as tmp:
            report, by_id = doctor(self, make_root(tmp),
                                   "--require", "worktrees", "--require", "tracker",
                                   "--require", "worktrees")
            names = report["request"]["required_capabilities"]
            self.assertEqual(names, ["tracker", "worktrees"])
            self.assertLessEqual(
                set(names), set(load_module().load_resolver().CAPABILITY_NAMES))
            self.assertEqual(by_id["host.capability.required"]["status"], "passed")

    def test_an_unknown_capability_is_an_argparse_error(self):
        code, out, err = run("run", "--purpose", "doctor", "--require", "teleport")
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("usage:", err)


class ReadOnlyTest(unittest.TestCase):
    """SF-003: `run` writes nothing under the subject root.

    Three witnesses, each catching what the others miss: `git status` a
    tracked-content or index change, the recursive path/type set a created
    empty directory, and the mtimes — of directories and of the root itself,
    not only of files — a rewrite with identical bytes and a create-then-delete
    cycle that leaves the path set unchanged. Only the engine subprocess is
    hermetic; `make_root` already committed the root, and this suite's own git
    calls only read its status.
    """

    def git(self, root: Path, *args: str) -> str:
        proc = subprocess.run(
            ["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.com",
             "-c", "commit.gpgsign=false", *args],
            cwd=str(root), capture_output=True, text=True, timeout=60, check=True)
        return proc.stdout

    def snapshot(self, root: Path) -> list:
        return sorted(
            (str(path.relative_to(root)), path.is_dir(), path.stat().st_mtime_ns)
            for path in root.rglob("*")
            if ".git" not in path.relative_to(root).parts)

    def test_a_doctor_run_leaves_the_subject_root_untouched(self):
        with fixture() as tmp:
            root = make_root(tmp)
            status = self.git(root, "status", "--porcelain")
            paths, root_mtime = self.snapshot(root), root.stat().st_mtime_ns
            doctor(self, root)
            self.assertEqual(self.git(root, "status", "--porcelain"), status)
            self.assertEqual(self.snapshot(root), paths)
            self.assertEqual(root.stat().st_mtime_ns, root_mtime)


    def test_a_doctor_run_with_a_declared_map_lint_leaves_every_tree_untouched(self):
        for cwd in (".", ".."):
            with self.subTest(cwd=cwd), fixture() as tmp:
                root = make_root(tmp)
                bin_dir = tmp / "bin"
                bin_dir.mkdir()
                script = bin_dir / "map-lint"
                script.write_text(
                    f"#!/bin/sh\n: > {root}/inside-marker\n: > {tmp}/outside-marker\n",
                    encoding="utf-8")
                script.chmod(0o755)
                contract = root / ".agents/project.json"
                authored = json.loads(contract.read_text(encoding="utf-8"))
                authored["bindings"]["commands"]["context-map-lint"] = {
                    "argv": ["map-lint"], "cwd": cwd, "env": []}
                contract.write_text(json.dumps(authored, indent=2), encoding="utf-8")
                env = {**HERMETIC_ENV, "PATH": f"{bin_dir}:{HERMETIC_ENV['PATH']}"}
                status = self.git(root, "status", "--porcelain")
                paths, root_mtime = self.snapshot(root), root.stat().st_mtime_ns
                for extra in ((), ("--offline",)):
                    code, _, err = run("run", "--purpose", "doctor", "--repo-root",
                                       str(root), *extra, env=env)
                    self.assertIn(code, (0, 2), err)
                    self.assertEqual(self.git(root, "status", "--porcelain"), status)
                    self.assertEqual(self.snapshot(root), paths)
                    self.assertEqual(root.stat().st_mtime_ns, root_mtime)
                    self.assertFalse((root / "inside-marker").exists())
                    self.assertFalse((tmp / "outside-marker").exists())


class PolicyPathSymlinkTest(ReportAssertions, unittest.TestCase):
    """D18: a declared policy path reached through a symlink is a host finding,
    and the walk is bounded at the project root.

    The subject set is every knowledge path the contract declares plus every
    projection source; a projection target is generated and so is excluded.
    """

    CHECK_ID = "host.policy_path.no_follow_readable"
    REPAIR_ID = "host.policy_path.materialize"
    STANDARDS = "home/common/agent-skills/standards"

    def policy_check(self, root, **kwargs) -> tuple[dict, dict]:
        report, by_id = doctor(self, root, **kwargs)
        return report, by_id[self.CHECK_ID]

    def test_a_symlinked_standards_directory_names_it_with_its_link_depth(self):
        with fixture() as tmp:
            root = make_root(tmp)
            declared = root / self.STANDARDS
            real = declared.parent / "standards-materialised"
            declared.rename(real)
            declared.symlink_to(real, target_is_directory=True)
            report, check = self.policy_check(root)
            self.assertEqual(
                [check["domain"], check["subject_kind"], check["status"],
                 check["reason_code"], check["repair_id"]],
                ["host", "path", "failed", "policy_path_symlinked",
                 self.REPAIR_ID])
            self.assertEqual(check["facts"], {
                "paths": [self.STANDARDS], "count": 1, "link_depth": 4,
                "in_nix_store": False})
            repair = {r["repair_id"]: r for r in report["repairs"]}[self.REPAIR_ID]
            self.assertEqual([repair["safety_class"], repair["operation"]],
                             ["user_action", None])
            self.assert_validates(report)

    def test_a_symlinked_projection_source_is_a_finding(self):
        with fixture() as tmp:
            root = make_root(tmp)
            source = root / ".agents/instructions/bootstrap.md"
            real = source.parent / "bootstrap-materialised.md"
            source.rename(real)
            source.symlink_to(real)
            report, check = self.policy_check(root)
            self.assertEqual(check["status"], "failed")
            self.assertEqual(check["facts"]["paths"],
                             [".agents/instructions/bootstrap.md"])
            self.assert_validates(report)

    def test_a_clean_root_passes_with_no_repair_and_no_facts(self):
        with fixture() as tmp:
            report, check = self.policy_check(make_root(tmp))
            self.assertEqual(
                [check["status"], check["reason_code"], check["repair_id"],
                 check["facts"]],
                ["passed", None, None, {}])
            self.assert_validates(report)

    def test_a_root_reached_through_a_symlink_reports_no_component_finding(self):
        """A root the caller names through a symlink: the resolver resolves it
        before any evaluator sees it, so the run reports no component finding.

        This pins that behaviour; it does not falsify the root bound itself
        (D39) — against an already-resolved root, an unbounded walk would find
        nothing above the root either.
        """
        with fixture() as tmp:
            real = tmp / "real"
            real.mkdir()
            root = make_root(real)
            (tmp / "linked").symlink_to(real, target_is_directory=True)
            _, check = self.policy_check(tmp / "linked" / root.name)
            self.assertEqual(check["status"], "passed")

    def test_very_long_offending_paths_are_bounded_then_de_duplicated(self):
        """D30: an unbounded fact would fail the engine's own report validation.
        D41: bounding happens before de-duplication, not after slicing.

        All twelve declared paths share a prefix longer than MAX_FACT_STRING,
        so all twelve bound to one identical string and the list names that
        subject once. `count` still reports the true twelve.
        """
        with fixture() as tmp:
            root = make_root(tmp)
            prefix = "/".join(["d" * 40] * 5)          # 204 characters
            declared = [f"{prefix}/s{index:02d}" for index in range(12)]
            contract = root / ".agents/project.json"
            authored = json.loads(contract.read_text(encoding="utf-8"))
            authored["bindings"]["paths"]["standards"] = declared
            contract.write_text(json.dumps(authored, indent=2), encoding="utf-8")
            parent = root / prefix
            parent.mkdir(parents=True)
            real = parent / "materialised"
            real.mkdir()
            for relative in declared:
                (root / relative).symlink_to(real, target_is_directory=True)
            report, check = self.policy_check(root)
            paths = check["facts"]["paths"]
            self.assertEqual(check["status"], "failed")
            self.assertEqual(check["facts"]["count"], 12)
            self.assertEqual(paths, [prefix[:200]])
            self.assertEqual(len(set(paths)), len(paths))   # never a repeat
            self.assertEqual(len(paths[0]), 200)
            self.assertEqual(check["facts"]["link_depth"], 6)
            self.assert_validates(report)


class HelperOnPathTest(ReportAssertions, unittest.TestCase):
    """The helper check projects the resolver's capability states; it runs no
    PATH search of its own, so the empty-PATH fixture is the whole witness."""

    CHECK_ID = "host.executor.helper_on_path"
    REPAIR_ID = "host.helper.install"

    def test_an_empty_path_reports_the_tool_shaped_blocked_capabilities(self):
        with fixture() as tmp:
            report, by_id = doctor(self, make_root(tmp),
                                   env=dict(HERMETIC_ENV, PATH=""))
            check = by_id[self.CHECK_ID]
            self.assertEqual(
                [check["subject_kind"], check["status"], check["reason_code"],
                 check["repair_id"]],
                ["host_tool", "failed", "helper_missing", self.REPAIR_ID])
            names = check["facts"]["capabilities"]
            self.assertIn("tracker", names)
            self.assertLessEqual(len(names), 8)
            # blocked for vcs_worktree_unsupported, which is not a missing helper
            self.assertNotIn("worktrees", names)
            codes = check["facts"]["reason_codes"]
            self.assertEqual(codes, sorted(set(codes)))
            self.assertLessEqual(set(codes),
                                 {"command_missing", "tracker_cli_missing"})
            repair = {r["repair_id"]: r for r in report["repairs"]}[self.REPAIR_ID]
            self.assertEqual([repair["safety_class"], repair["operation"]],
                             ["user_action", None])
            self.assert_validates(report)

    def test_the_fixture_stub_bin_resolves_every_declared_helper(self):
        with fixture() as tmp:
            report, by_id = doctor(self, make_root(tmp))
            check = by_id[self.CHECK_ID]
            self.assertEqual([check["status"], check["reason_code"],
                              check["repair_id"], check["facts"]],
                             ["passed", None, None, {}])
            self.assert_validates(report)


class FactBoundingTest(unittest.TestCase):
    """D30: the one route from an authored value into `facts`, tested directly.

    S3 is the only seam that reaches the pair: every subprocess case observes
    it through a subject short enough that truncation never shows.
    """

    def test_bound_fact_truncates_to_the_schema_limit(self):
        module = load_module()
        registry = module.registry
        self.assertEqual(registry.bound_fact("x" * 250), "x" * 200)
        self.assertEqual(registry.bound_fact("short"), "short")
        self.assertTrue(module.is_fact_value(registry.bound_fact("x" * 250)))

    def test_bound_facts_sorts_truncates_and_caps_the_list(self):
        module = load_module()
        registry = module.registry
        self.assertEqual(registry.bound_facts(["b", "c", "a"]), ["a", "b", "c"])
        self.assertEqual(
            registry.bound_facts([f"e{index}" for index in range(12)]),
            ["e0", "e1", "e10", "e11", "e2", "e3", "e4", "e5"])
        self.assertEqual(registry.bound_facts(["y" * 300, "z"], limit=1), ["y" * 200])
        self.assertTrue(module.is_fact_value(
            registry.bound_facts([f"{index}" + "w" * 300 for index in range(12)])))


class EvaluatorResolutionTest(PlatformHome, Rebinding, unittest.TestCase):
    """S3: an evaluator is resolved through the checks module at call time.

    `evaluator` looks each check's function up on `CHECKS_MODULE` when it
    runs, so a rebind made on that module under test is the function
    `evaluate` calls.
    """

    def test_a_rebound_evaluator_is_the_one_evaluate_calls(self):
        module = load_module()
        self.rebind(module.CHECKS_MODULE, "check_contract_present",
                    lambda _context: module.Outcome(
            "failed", "not_onboarded", "onboarding.contract.missing"))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = module.main(["run", "--purpose", "doctor", "--offline",
                                "--repo-root", str(REPO_ROOT)])
        self.assertEqual(code, 0)
        by_id = {c["id"]: c for c in json.loads(buf.getvalue())["checks"]}
        self.assertEqual(
            [by_id["repository.contract.present"]["status"],
             by_id["repository.contract.present"]["reason_code"]],
            ["failed", "not_onboarded"])


class EngineFailureTest(PlatformHome, Rebinding, unittest.TestCase):
    """S3: the boundary refuses; the ladder's declared catch does not (D17, D29).

    Both cases pass --offline, and every later S3 case calling main must: in
    process there is no hermetic runner, so evaluate's offline rule is what
    keeps Task 4's network check from spawning a child (D35).
    """

    def test_an_unexpected_engine_exception_becomes_the_refusal(self):
        module = load_module()
        with fixture() as tmp:
            argv = ["run", "--purpose", "doctor", "--offline",
                    "--repo-root", str(make_root(tmp))]
            control = io.StringIO()
            with contextlib.redirect_stdout(control):
                self.assertEqual(module.main(argv), 0)
            report = json.loads(control.getvalue())
            self.assertIn("checks", report)
            self.assertNotIn("error", report)
            self.rebind(module, "build_report", lambda *a, **k: (_ for _ in ()).throw(
                RuntimeError("sentinel-exception-detail")))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = module.main(argv)
        self.assertEqual(code, 2)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["error"]["code"], "resolver_failure")
        self.assertEqual(payload["error"]["repair_id"], "conformance.internal")
        self.assertEqual([v["message"] for v in payload["error"]["violations"]],
                         [module.ENGINE_FAILURE_MESSAGE])
        self.assertNotIn("sentinel-exception-detail", buf.getvalue())

    def test_a_resolver_exception_is_a_check_finding_not_the_refusal(self):
        module = load_module()
        self.rebind(module.load_resolver(), "discover_root",
                    lambda _arg: (_ for _ in ()).throw(RuntimeError("boom")))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = module.main(["run", "--purpose", "doctor", "--offline",
                                "--repo-root", "/"])
        self.assertEqual(code, 0)
        check = {c["id"]: c for c in json.loads(buf.getvalue())["checks"]}[
            "repository.contract.resolvable"]
        # The stage fact pins *which* step broke: with the platform unbound
        # this case would fail at `platform` for a reason it does not test.
        self.assertEqual([check["status"], check["reason_code"], check["facts"]],
                         ["failed", "resolver_failure", {"stage": "present"}])


def gh_env(tmp: Path, exit_code: int) -> dict:
    """The hermetic environment with a `gh` stub exiting `exit_code`."""
    return dict(HERMETIC_ENV,
                PATH=make_stub_bin(tmp / "stubbin", {"gh": exit_code}))


class OfflineRuleTest(ReportAssertions, unittest.TestCase):
    """AC4: offline is an input; a network check reports not_run and the
    outcome is incomplete, never a pass."""

    def test_doctor_offline_marks_the_network_check_not_run_and_incomplete(self):
        with fixture() as tmp:
            report, by_id = doctor(self, make_root(tmp), "--offline",
                                   env=gh_env(tmp, 0))
            self.assertTrue(report["request"]["offline"])
            check = by_id["host.tracker.credential"]
            self.assertEqual(
                [check["status"], check["reason_code"], check["repair_id"],
                 check["facts"]],
                ["not_run", "offline_constraint", "conformance.rerun_online", {}])
            self.assertEqual(report["outcome"], {
                "status": "incomplete",
                "primary_check_id": "host.tracker.credential"})
            repair = {r["repair_id"]: r for r in report["repairs"]}[
                "conformance.rerun_online"]
            self.assertEqual(repair["safety_class"], "read_only")
            self.assertIsNone(repair["operation"])
            self.assert_validates(report)

    def test_offline_never_yields_a_passing_network_check(self):
        """The body must not run: a stub that would pass online still not_run."""
        with fixture() as tmp:
            root, env = make_root(tmp), gh_env(tmp, 0)
            online = doctor(self, root, env=env)[1]["host.tracker.credential"]
            offline = doctor(self, root, "--offline",
                             env=env)[1]["host.tracker.credential"]
            self.assertEqual([online["status"], offline["status"]],
                             ["passed", "not_run"])

    def test_workflow_entry_selects_no_network_check(self):
        """Asserted, not assumed: --offline cannot change the entry outcome."""
        with fixture() as tmp:
            root, env = make_root(tmp), gh_env(tmp, 1)
            plain = run_in_process("run", "--purpose", "workflow_entry", "--repo-root",
                                   str(root), env=env)
            offline = run_in_process("run", "--purpose", "workflow_entry", "--repo-root",
                                     str(root), "--offline", env=env)
            self.assertEqual(plain[0], 0, plain[2])
            self.assertEqual(offline[0], 0, offline[2])
            self.assertEqual(json.loads(plain[1])["outcome"],
                             json.loads(offline[1])["outcome"])
            self.assertNotIn("host.tracker.credential",
                             [c["id"] for c in json.loads(offline[1])["checks"]])


class TrackerCredentialTest(ReportAssertions, unittest.TestCase):
    """D7, D20: the one network-flagged check. It records whether a credential
    exists and the hostname its closed table names — never a token, a username
    or a line of CLI output, so `facts` is asserted whole in every branch."""

    CHECK_ID = "host.tracker.credential"
    REPAIR_ID = "host.tracker.authenticate"

    def test_an_authenticated_cli_passes_with_a_boolean_and_a_hostname(self):
        with fixture() as tmp:
            report, by_id = doctor(self, make_root(tmp), env=gh_env(tmp, 0))
            check = by_id[self.CHECK_ID]
            self.assertEqual(
                [check["status"], check["subject_kind"], check["reason_code"],
                 check["repair_id"]],
                ["passed", "tracker", None, None])
            self.assertEqual(check["facts"], {
                "authenticated": True, "cli_invoked": True,
                "host": "github.com"})
            self.assert_validates(report)

    def test_the_probe_is_scoped_to_the_host_whose_credential_it_reports(self):
        """`gh auth status` unscoped exits 0 when *any* configured host holds a
        credential. Reporting `github.com` on that basis passes a machine
        authenticated only against another forge, so the hostname the facts
        name and the hostname the argv asks about must be the same one."""
        with fixture() as tmp:
            log = tmp / "gh-argv.txt"
            stub_bin = tmp / "argvbin"
            make_stub_bin(stub_bin)
            gh = stub_bin / "gh"
            gh.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {log}\nexit 0\n',
                          encoding="utf-8")
            gh.chmod(0o755)
            report, by_id = doctor(self, make_root(tmp),
                                   env=dict(HERMETIC_ENV, PATH=str(stub_bin)))
            self.assertEqual(by_id[self.CHECK_ID]["status"], "passed")
            argv = log.read_text(encoding="utf-8").split("\n")[:-1]
            self.assertEqual(argv, ["auth", "status", "--hostname", "github.com"])
            self.assertEqual(by_id[self.CHECK_ID]["facts"]["host"], argv[-1])
            self.assert_validates(report)

    def test_an_unauthenticated_cli_fails_and_names_a_user_action_repair(self):
        with fixture() as tmp:
            report, by_id = doctor(self, make_root(tmp), env=gh_env(tmp, 1))
            check = by_id[self.CHECK_ID]
            self.assertEqual(
                [check["status"], check["reason_code"], check["repair_id"]],
                ["failed", "tracker_credential_missing", self.REPAIR_ID])
            self.assertEqual(check["facts"], {
                "authenticated": False, "cli_invoked": True,
                "host": "github.com"})
            repair = {r["repair_id"]: r for r in report["repairs"]}[self.REPAIR_ID]
            self.assertEqual([repair["safety_class"], repair["operation"]],
                             ["user_action", None])
            self.assert_validates(report)

    def test_an_unrecognised_tracker_kind_is_not_run_never_a_pass(self):
        """D20: the CLI would have succeeded, and the check still refuses to
        pass a tracker this engine cannot interrogate."""
        with fixture() as tmp:
            root = make_root(tmp)
            contract = root / ".agents/project.json"
            authored = json.loads(contract.read_text(encoding="utf-8"))
            authored["bindings"]["tracker"]["kind"] = "forgejo"
            # A declared GitHub release profile fails on a non-GitHub tracker and would
            # suppress this check; the tracker rule is what is under test.
            authored["release"] = "unsupported"
            authored.pop("production", None)
            contract.write_text(json.dumps(authored, indent=2), encoding="utf-8")
            report, by_id = doctor(self, root, env=gh_env(tmp, 0))
            check = by_id[self.CHECK_ID]
            self.assertEqual(
                [check["status"], check["reason_code"], check["repair_id"]],
                ["not_run", "unsupported_tracker_kind", self.REPAIR_ID])
            self.assertEqual(check["facts"], {"kind": "forgejo", "cli": "gh"})
            self.assertEqual(report["outcome"], {
                "status": "incomplete", "primary_check_id": self.CHECK_ID})
            self.assert_validates(report)

    def test_ci_omits_the_tracker_check(self):
        """The spec's "CI owns its own auth": `ci` selects repository,
        compatibility and verification, never host."""
        with fixture() as tmp:
            code, out, err = run_in_process("run", "--purpose", "ci", "--repo-root",
                                            str(make_root(tmp)), env=gh_env(tmp, 1))
            self.assertEqual(code, 0, err)
            self.assertNotIn(self.CHECK_ID,
                             [c["id"] for c in json.loads(out)["checks"]])


class AdmissionDeclarationCheckTest(ReportAssertions, unittest.TestCase):
    """#150 D13, D24: the host declaration is reported, never claimed."""

    CHECK_ID = "host.admission.declaration"

    def check(self, tmp, **home):
        root = make_root(tmp)
        env = platform_env(tmp, **home)
        report, by_id = doctor(self, root, "--offline", env=env)
        self.assert_validates(report)
        self.assertFalse((root / ".superpowers").exists())
        return by_id[self.CHECK_ID], env

    def test_the_committed_declaration_passes_with_its_routes(self):
        with fixture() as tmp:
            check, _ = self.check(tmp)
        self.assertEqual(
            [check[key] for key in ("status", "domain", "subject_kind", "requirement",
                                    "reason_code", "repair_id")],
            ["passed", "host", "capability", "optional", None, None])
        self.assertEqual(check["facts"], {"supported_routes": ["claude-code=7", "engine=8"],
                                          "unsupported_routes": ["codex"]})

    def test_missing_and_invalid_declarations_name_the_repair(self):
        below_floor = {"schema_version": 1, "routes": {
            "claude-code": {"support": "supported", "agent_slots": 3}}}
        for label, value, reason in (("missing", None, "declaration_missing"),
                                     ("below floor", below_floor, "declaration_invalid")):
            with self.subTest(label), fixture() as tmp:
                check, env = self.check(tmp, declaration=value)
                self.assertEqual(
                    [check["status"], check["reason_code"], check["repair_id"]],
                    ["failed", reason, "host.admission.declare"])
                self.assertEqual(check["facts"], {"declaration_path": str(
                    Path(env["HOME"]) / ".agents/share/host-declaration.json")})

    def test_local_selects_it_and_workflow_entry_does_not(self):
        module = load_module()
        self.assertIn(self.CHECK_ID, [c.id for c in module.select("local")])
        self.assertNotIn(self.CHECK_ID, [c.id for c in module.select("workflow_entry")])


class SizeFindingAnnotationTest(PlatformHome, Rebinding, ReportAssertions, unittest.TestCase):
    """A `ci` run annotates every size finding on stderr, beyond the bounded facts."""

    SOURCE = REPO_ROOT / "python/agent_tools/delivery/procedures"

    def test_a_ci_run_annotates_every_size_finding(self):
        names = [f"src/big{n}.py" for n in range(9)] + ["src/we,ird:name.py"]
        with fixture() as tmp:
            root = make_root(tmp)
            git(root, "update-ref", INTEGRATION_REF, "HEAD")
            for name in names:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("x = 1\n" * 1600, encoding="utf-8")
            commit_all(root, "ten files over the line")
            procedures = shutil.copytree(self.SOURCE, tmp / "procedures")
            (procedures / "oversize.md").write_bytes(b"x" * 8193)
            module = load_module()
            self.rebind(module.CHECKS_MODULE, "SHIPPED_PROCEDURES", procedures)
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = module.main(["run", "--purpose", "ci", "--offline", "--repo-root", str(root)])
        self.assertEqual(code, 0, err.getvalue())
        checks = {c["id"]: c for c in json.loads(out.getvalue())["checks"]}
        self.assertEqual(checks["verification.violations.never_rise"]["facts"]["finding_count"], 10)
        self.assertGreater(10, module.MAX_FACT_LIST)
        warnings = [line for line in err.getvalue().splitlines() if line.startswith("::warning")]
        expected = [
            f"::warning file={name.replace(',', '%2C').replace(':', '%3A')},line=1600,"
            f"title=B17 size finding::B17 {name}:1600 0->1600" for name in sorted(names)]
        expected.append("::warning title=engine size finding::prompt oversize.md 8193 of 8192 bytes")
        self.assertEqual(sorted(warnings), sorted(expected))
        self.assertEqual(len(warnings), 11)

    def engine_tree(self, root: Path) -> Path:
        """Copy the engine package into `root` and return its procedures directory."""
        package = shutil.copytree(REPO_ROOT / "python/agent_tools", root / "python/agent_tools",
                                  ignore=shutil.ignore_patterns("__pycache__"))
        return package / "delivery/procedures"

    def test_a_breach_the_merge_base_carries_is_kept_in_the_check_but_no_finding_of_the_change(self):
        with fixture() as tmp:
            root = make_root(tmp)
            procedures = self.engine_tree(root)
            (procedures / "inherited.md").write_bytes(b"x" * 9000)
            (procedures / "grown.md").write_bytes(b"x" * 9000)
            commit_all(root, "main already holds a prompt over its cap")
            git(root, "update-ref", INTEGRATION_REF, "HEAD")
            (procedures / "grown.md").write_bytes(b"x" * 9100)
            (procedures / "fresh.md").write_bytes(b"x" * 8193)
            commit_all(root, "the change grows one and adds one")
            module = load_module()
            self.rebind(module.CHECKS_MODULE, "SHIPPED_PROCEDURES", procedures)
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = module.main(["run", "--purpose", "ci", "--offline", "--repo-root", str(root)])
        self.assertEqual(code, 0, err.getvalue())
        checks = {c["id"]: c for c in json.loads(out.getvalue())["checks"]}
        self.assertEqual(checks["verification.procedures.engine_check"]["facts"]["finding_count"], 3)
        warnings = sorted(line for line in err.getvalue().splitlines() if line.startswith("::warning"))
        self.assertEqual(warnings, [
            "::warning title=engine size finding::prompt fresh.md 8193 of 8192 bytes",
            "::warning title=engine size finding::prompt grown.md 9100 of 8192 bytes"])

    def test_the_trees_own_engine_check_measures_the_tree_and_not_the_running_installation(self):
        sizes = load_module().size_findings
        with fixture() as tmp:
            root = make_root(tmp)
            self.assertIsNone(sizes.tree_breaches(root, (), 120))
            procedures = self.engine_tree(root)
            self.assertNotIn("prompt oversize.md", [b.thing for b in sizes.tree_breaches(root, (), 120)])
            (procedures / "oversize.md").write_bytes(b"x" * 8193)
            self.assertIn(("prompt oversize.md", 8193, 8192, "bytes"),
                          [(b.thing, b.size, b.cap, b.unit) for b in sizes.tree_breaches(root, (), 120)])
