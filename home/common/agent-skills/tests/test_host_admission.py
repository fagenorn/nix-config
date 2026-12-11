"""Host agent-slot admission (#150): the declaration module the conformance check reads."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from agent_tools.delivery import host_admission, suite_runner
from agent_tools.hosts import build_slot

REPO = Path(__file__).resolve().parents[4]
COMMITTED_DECLARATION = REPO / "home/common/agent-skills/host-declaration.json"
HOST_DECLARATIONS = REPO / "home/common/agent-skills/host-declarations"


# Core count of each host that has a declaration in HOST_DECLARATIONS, keyed by file stem.
HOST_CORES = {"eleven-m5": 36}


def declaration(**routes):
    return {"schema_version": 1, "routes": routes}


def effective_jobs(value, cores):
    """The jobs one suite starts on a `cores`-core host declared by `value`: the declared
    `suite_jobs`, else the runner's own fallback."""
    value = host_admission.validate_declaration(value)
    return suite_runner.default_jobs(
        cores, {}, declared=lambda: host_admission.suite_jobs(value))


def oversubscribed(value, cores):
    """True when `value` lets its verify slots start more suite workers than `cores`."""
    return host_admission.verify_slots(value) * effective_jobs(value, cores) > cores


class HostAdmissionTest(unittest.TestCase):
    def test_the_alternative_points_at_deliver_standard(self):
        self.assertEqual(host_admission.UNSUPPORTED_ALTERNATIVE, "/deliver-standard <issue>")

    def test_committed_declaration_is_the_designed_host_budget(self):
        committed = json.loads(COMMITTED_DECLARATION.read_text(encoding="utf-8"))
        self.assertEqual(committed, declaration(**{
            "claude-code": {"support": "supported", "agent_slots": 7},
            "engine": {"support": "supported", "agent_slots": 8},
            "codex": {"support": "unsupported"}}))
        self.assertEqual(host_admission.validate_declaration(committed), committed)
        self.assertEqual(host_admission.verify_slots(committed), 1)
        self.assertIsNone(host_admission.verify_budget_seconds(committed))
        self.assertNotIn("verify_repository_slots", committed)
        self.assertIsNone(host_admission.suite_jobs(committed))
        self.assertEqual(host_admission.route_slots(committed, host_admission.ENGINE_ROUTE), 8)

    def test_the_eleven_m5_declaration_has_four_verify_slots_and_lets_nix_config_hold_four_and_jarbird_two(self):
        eleven = json.loads((HOST_DECLARATIONS / "eleven-m5.json").read_text(encoding="utf-8"))
        shared = json.loads(COMMITTED_DECLARATION.read_text(encoding="utf-8"))
        self.assertEqual(host_admission.validate_declaration(eleven), eleven)
        self.assertEqual(host_admission.verify_slots(eleven), 4)
        self.assertEqual(host_admission.verify_budget_seconds(eleven), 600)
        self.assertEqual(host_admission.suite_jobs(eleven), 9)
        self.assertEqual(eleven["build_slots"], 4)  # kept for a host without the budget; the pool is 12 (below)
        self.assertIsNone(build_slot.count(shared))
        self.assertEqual(eleven["build_slot_wrapped_repositories"], ["fagenorn/nix-config"])
        self.assertEqual(eleven["verify_repository_slots"],
                         {"fagenorn/nix-config": 4, "elevenyellow/jarbird": 2})
        self.assertEqual(host_admission.repository_verify_slots(eleven, "fagenorn/nix-config"), 4)
        self.assertEqual(host_admission.repository_verify_slots(eleven, "elevenyellow/jarbird"), 2)
        self.assertEqual(host_admission.repository_verify_slots(eleven, "example/other"), 1)
        self.assertEqual({k: v for k, v in eleven.items()
                          if k not in ("verify_slots", "verify_budget_seconds",
                                       "verify_repository_slots", "verify_short_lane",
                                       "verify_memory", "suite_jobs", "build_slots",
                                       "build_slot_wrapped_repositories", "memory_budget_gib")}, shared)
        self.assertEqual(host_admission.verify_memory(eleven, "elevenyellow/nodocom"),
                         (Path("/var/db/memory-watch/floor.json"), 9))
        self.assertEqual(host_admission.verify_memory(eleven, "fagenorn/nix-config")[1], 3)

    def test_the_eleven_m5_declaration_states_a_30_gib_memory_budget_and_validates(self):
        eleven = json.loads((HOST_DECLARATIONS / "eleven-m5.json").read_text(encoding="utf-8"))
        self.assertEqual(host_admission.validate_declaration(eleven), eleven)
        self.assertEqual(host_admission.memory_budget_gib(eleven), 30)
        self.assertEqual(build_slot.count(eleven), 12)  # the pool, whatever `build_slots` says
        # CI stays outside the pool on today's count and memory gate
        self.assertEqual(host_admission.verify_slots(eleven), 4)
        self.assertEqual(host_admission.verify_memory(eleven, "fagenorn/nix-config")[1], 3)
        self.assertIsNone(host_admission.memory_budget_gib(json.loads(COMMITTED_DECLARATION.read_text(encoding="utf-8"))))

    def test_every_host_declaration_keeps_its_verify_slots_times_suite_jobs_within_its_cores(self):
        declarations = sorted(HOST_DECLARATIONS.glob("*.json"))
        self.assertTrue(declarations)
        for path in declarations:
            with self.subTest(path.stem):
                self.assertIn(path.stem, HOST_CORES, "record the host's core count in HOST_CORES")
                value = json.loads(path.read_text(encoding="utf-8"))
                self.assertFalse(oversubscribed(value, HOST_CORES[path.stem]),
                                 f"{host_admission.verify_slots(value)} slots of "
                                 f"{effective_jobs(value, HOST_CORES[path.stem])} jobs exceed "
                                 f"{HOST_CORES[path.stem]} cores")
        eleven = json.loads((HOST_DECLARATIONS / "eleven-m5.json").read_text(encoding="utf-8"))
        self.assertEqual(HOST_CORES["eleven-m5"], 36)
        planted = {**eleven, "verify_slots": 4, "suite_jobs": 16}
        self.assertTrue(oversubscribed(planted, HOST_CORES["eleven-m5"]))
        omitted = {"schema_version": 1, "verify_slots": 2, "routes": eleven["routes"]}
        self.assertEqual(effective_jobs(omitted, 8), 6)
        self.assertTrue(oversubscribed(omitted, 8))

    def test_suite_jobs_is_an_optional_plain_int_of_at_least_one(self):
        base = declaration(**{"claude-code": {"support": "supported", "agent_slots": 7}})
        for n in (1, 16):
            valid = host_admission.validate_declaration({**base, "suite_jobs": n})
            self.assertEqual(host_admission.suite_jobs(valid), n)
        self.assertIsNone(host_admission.suite_jobs(base))
        for bad in (0, -1, True, 1.5, "16", None):
            with self.subTest(bad=bad):
                with self.assertRaises(host_admission.DeclarationError) as raised:
                    host_admission.validate_declaration({**base, "suite_jobs": bad})
                self.assertEqual(raised.exception.reason_code, "declaration_invalid")
                self.assertEqual(str(raised.exception), "suite_jobs")

    def test_verify_memory_is_validated_exactly(self):
        supported = {"claude-code": {"support": "supported", "agent_slots": 7}}
        good = {"floor_record": "/var/db/floor.json", "default_run_gib": 4,
                "repository_run_gib": {"example/big": 9}}
        rows = {
            "missing key": {k: v for k, v in good.items() if k != "repository_run_gib"},
            "extra key": {**good, "extra": 1},
            "relative floor_record": {**good, "floor_record": "floor.json"},
            "zero default": {**good, "default_run_gib": 0},
            "bool default": {**good, "default_run_gib": True},
            "fractional bound": {**good, "repository_run_gib": {"example/big": 1.5}},
            "uppercase key": {**good, "repository_run_gib": {"Example/Big": 9}},
        }
        for name, member in rows.items():
            with self.subTest(name):
                with self.assertRaises(host_admission.DeclarationError) as raised:
                    host_admission.validate_declaration(
                        {**declaration(**supported), "verify_memory": member})
                self.assertEqual(raised.exception.reason_code, "declaration_invalid")
        valid = host_admission.validate_declaration({**declaration(**supported), "verify_memory": good})
        self.assertEqual(host_admission.verify_memory(valid, "example/big"),
                         (Path("/var/db/floor.json"), 9))
        self.assertEqual(host_admission.verify_memory(valid, None)[1], 4)
        shared = json.loads(COMMITTED_DECLARATION.read_text(encoding="utf-8"))
        self.assertIsNone(host_admission.verify_memory(shared, "x/y"))

    def test_the_eleven_m5_declaration_makes_nix_config_lint_short_at_30_seconds_and_conformance_at_90_each_with_its_prepare(self):
        eleven = json.loads((HOST_DECLARATIONS / "eleven-m5.json").read_text(encoding="utf-8"))
        shared = json.loads(COMMITTED_DECLARATION.read_text(encoding="utf-8"))
        short = host_admission.short_command
        self.assertEqual(host_admission.validate_declaration(eleven), eleven)
        self.assertEqual(short(eleven, "fagenorn/nix-config", ["just", "lint"]), (1, 30, ["just", "lint-tools"]))
        self.assertEqual(short(eleven, "fagenorn/nix-config", ["just", "conformance"]),
                         (1, 90, ["just", "conformance-tools"]))
        self.assertIsNone(short(eleven, "elevenyellow/jarbird", ["just", "conformance"]))
        for repository, argv in (("fagenorn/nix-config", ["just", "test-touched"]),
                                 ("fagenorn/nix-config", ["just", "test"]),
                                 ("elevenyellow/jarbird", ["just", "lint"])):
            with self.subTest(repository, argv=argv):
                self.assertIsNone(short(eleven, repository, argv))
        self.assertIsNone(short(shared, "fagenorn/nix-config", ["just", "lint"]))

    def test_a_declared_short_command_is_matched_by_repository_and_exact_argv(self):
        supported = {"claude-code": {"support": "supported", "agent_slots": 7}}
        value = {**declaration(**supported), "verify_short_lane": {
            "slots": 2, "bound_seconds": 9,
            "commands": {"example/alpha": [["just", "lint"], ["make", "fmt"]]}}}
        self.assertEqual(host_admission.validate_declaration(value), value)
        short = host_admission.short_command
        self.assertEqual(short(value, "example/alpha", ["just", "lint"]), (2, 9, None))
        self.assertEqual(short(value, "example/alpha", ("make", "fmt")), (2, 9, None))
        for repository, argv in (("example/alpha", ["just"]),
                                 ("example/alpha", ["just", "lint", "--fix"]),
                                 ("example/beta", ["just", "lint"]),
                                 (None, ["just", "lint"])):
            with self.subTest(repository, argv=argv):
                self.assertIsNone(short(value, repository, argv))
        self.assertIsNone(short(declaration(**supported), "example/alpha", ["just", "lint"]))

    def test_a_short_command_may_carry_its_own_bound_over_the_lane_bound(self):
        supported = {"claude-code": {"support": "supported", "agent_slots": 7}}
        value = {**declaration(**supported), "verify_short_lane": {
            "slots": 2, "bound_seconds": 9,
            "commands": {"example/alpha": [
                ["just", "lint"], {"argv": ["just", "slow"], "bound_seconds": 90}]}}}
        self.assertEqual(host_admission.validate_declaration(value), value)
        short = host_admission.short_command
        self.assertEqual(short(value, "example/alpha", ["just", "lint"]), (2, 9, None))
        self.assertEqual(short(value, "example/alpha", ["just", "slow"]), (2, 90, None))
        self.assertIsNone(short(value, "example/alpha", ["just", "slow", "--x"]))
        self.assertIsNone(short(value, "example/beta", ["just", "slow"]))
        for order in ([["just", "slow"], {"argv": ["just", "slow"], "bound_seconds": 90}],
                      [{"argv": ["just", "slow"], "bound_seconds": 90}, ["just", "slow"]],
                      [{"argv": ["just", "slow"], "bound_seconds": 60},
                       {"argv": ["just", "slow"], "bound_seconds": 90}]):
            conflicting = {**declaration(**supported), "verify_short_lane": {
                "slots": 1, "bound_seconds": 9, "commands": {"example/alpha": order}}}
            with self.subTest(order), self.assertRaises(host_admission.DeclarationError) as raised:
                host_admission.validate_declaration(conflicting)
            self.assertEqual(str(raised.exception), "verify_short_lane")
        agreeing = {**declaration(**supported), "verify_short_lane": {
            "slots": 1, "bound_seconds": 9, "commands": {
                "example/alpha": [["just", "slow"], {"argv": ["just", "slow"], "bound_seconds": 9}],
                "example/beta": [{"argv": ["just", "slow"], "bound_seconds": 90}]}}}
        self.assertEqual(host_admission.validate_declaration(agreeing), agreeing)
        prepared = {**declaration(**supported), "verify_short_lane": {
            "slots": 2, "bound_seconds": 9, "commands": {"example/alpha": [
                {"argv": ["just", "lint"], "prepare": ["just", "lint-tools"]},
                {"argv": ["just", "slow"], "bound_seconds": 90, "prepare": ["just", "slow-tools"]}]}}}
        self.assertEqual(host_admission.validate_declaration(prepared), prepared)
        self.assertEqual(short(prepared, "example/alpha", ["just", "lint"]), (2, 9, ["just", "lint-tools"]))
        self.assertEqual(short(prepared, "example/alpha", ["just", "slow"]), (2, 90, ["just", "slow-tools"]))
        for order in ([{"argv": ["just", "slow"], "prepare": ["a"]}, {"argv": ["just", "slow"], "prepare": ["b"]}],
                      [{"argv": ["just", "slow"], "prepare": ["a"]}, ["just", "slow"]]):
            conflicting = {**declaration(**supported), "verify_short_lane": {
                "slots": 1, "bound_seconds": 9, "commands": {"example/alpha": order}}}
            with self.subTest(order), self.assertRaises(host_admission.DeclarationError) as raised:
                host_admission.validate_declaration(conflicting)
            self.assertEqual(str(raised.exception), "verify_short_lane")
        good = {"slots": 1, "bound_seconds": 30, "commands": {}}
        cases = [("missing bound", {"argv": ["just", "slow"]}),
                 ("missing argv", {"bound_seconds": 90}),
                 ("extra member", {"argv": ["just", "slow"], "bound_seconds": 90, "live": True}),
                 ("empty argv", {"argv": [], "bound_seconds": 90}),
                 ("word not a string", {"argv": ["just", 1], "bound_seconds": 90}),
                 ("empty prepare", {"argv": ["just", "slow"], "prepare": []}),
                 ("prepare word not a string", {"argv": ["just", "slow"], "prepare": ["just", 1]}),
                 ("prepare not a list", {"argv": ["just", "slow"], "prepare": "just tools"}),
                 ("prepare without argv", {"prepare": ["just", "tools"]})]
        cases += [(f"bound {bad!r}", {"argv": ["just", "slow"], "bound_seconds": bad})
                  for bad in (0, -1, True, "90", int(threading.TIMEOUT_MAX) + 1)]
        for label, entry in cases:
            bad = {**good, "commands": {"example/alpha": [entry]}}
            with self.subTest(label), self.assertRaises(host_admission.DeclarationError) as raised:
                host_admission.validate_declaration({**declaration(**supported), "verify_short_lane": bad})
            self.assertEqual(str(raised.exception), "verify_short_lane")

    def test_a_verify_short_lane_that_is_not_the_declared_shape_is_refused(self):
        supported = {"claude-code": {"support": "supported", "agent_slots": 7}}
        good = {"slots": 1, "bound_seconds": 30, "commands": {"example/alpha": [["just", "lint"]]}}
        lane = lambda **change: {**good, **change}
        self.assertEqual(host_admission.validate_declaration(
            {**declaration(**supported), "verify_short_lane": good}),
            {**declaration(**supported), "verify_short_lane": good})
        largest = {**declaration(**supported),
                   "verify_short_lane": lane(bound_seconds=int(threading.TIMEOUT_MAX))}
        self.assertEqual(host_admission.validate_declaration(largest), largest)
        cases = [("not an object", "just lint"),
                 ("missing commands", {"slots": 1, "bound_seconds": 30}),
                 ("extra member", lane(live=True))]
        cases += [(f"slots {bad!r}", lane(slots=bad)) for bad in (0, True, "1", 1.5)]
        cases += [(f"bound {bad!r}", lane(bound_seconds=bad)) for bad in (0, -1, True, int(threading.TIMEOUT_MAX) + 1, 10 ** 310)]
        cases += [("commands a list", lane(commands=[["just", "lint"]]))]
        cases += [(f"key {key!r}", lane(commands={key: [["just", "lint"]]}))
                  for key in ("Example/Alpha", "alpha", "example/..")]
        cases += [(f"value {bad!r}", lane(commands={"example/alpha": bad}))
                  for bad in ([], [[]], [["just", 1]], [["just", ""]], "just lint")]
        for label, bad in cases:
            with self.subTest(label), self.assertRaises(host_admission.DeclarationError) as raised:
                host_admission.validate_declaration({**declaration(**supported), "verify_short_lane": bad})
            self.assertEqual(raised.exception.reason_code, "declaration_invalid")
            self.assertEqual(str(raised.exception), "verify_short_lane")

    def test_every_host_declaration_names_a_flake_host_and_validates(self):
        flake = (REPO / "flake.nix").read_text(encoding="utf-8")
        files = sorted(HOST_DECLARATIONS.glob("*.json"))
        self.assertTrue(files)
        for path in files:
            with self.subTest(path.name):
                self.assertIn(f'hostname = "{path.stem}";', flake)
                value = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(host_admission.validate_declaration(value), value)

    def test_the_engine_route_counts_one_slot_per_live_session(self):
        one = declaration(engine={"support": "supported", "agent_slots": 1})
        self.assertEqual(host_admission.validate_declaration(one), one)
        self.assertEqual(host_admission.route_slots(one, "engine"), 1)
        self.assertEqual(host_admission.minimum_slots("engine"),
                         host_admission.ENGINE_SESSION_SLOTS)
        self.assertEqual(host_admission.ENGINE_SESSION_SLOTS, 1)
        self.assertEqual(host_admission.minimum_slots("claude-code"),
                         host_admission.MINIMUM_SUPPORTED_SLOTS)
        self.assertEqual(host_admission.MINIMUM_SUPPORTED_SLOTS, 4)
        for bad in (0, True):
            value = declaration(engine={"support": "supported", "agent_slots": bad})
            with self.subTest(bad), self.assertRaises(host_admission.DeclarationError) as raised:
                host_admission.validate_declaration(value)
            self.assertEqual(raised.exception.reason_code, "declaration_invalid")

    def test_route_slots_names_why_a_route_is_not_admitted(self):
        value = declaration(**{"claude-code": {"support": "supported", "agent_slots": 7},
                               "codex": {"support": "unsupported"}})
        self.assertEqual(host_admission.route_slots(value, "claude-code"), 7)
        for route, code in (("engine", "route_undeclared"), ("codex", "declared_unsupported")):
            with self.subTest(route), self.assertRaises(host_admission.DeclarationError) as raised:
                host_admission.route_slots(value, route)
            self.assertEqual(raised.exception.reason_code, code)

    def test_verify_slots_is_an_optional_top_level_count(self):
        supported = {"support": "supported", "agent_slots": 7}
        with_slots = {**declaration(**{"claude-code": supported}), "verify_slots": 3}
        without = declaration(**{"claude-code": supported})
        self.assertEqual(host_admission.validate_declaration(with_slots), with_slots)
        self.assertEqual(host_admission.validate_declaration(without), without)
        self.assertEqual(host_admission.verify_slots(with_slots), 3)
        self.assertEqual(host_admission.verify_slots(without), 1)
        self.assertEqual(host_admission.DEFAULT_VERIFY_SLOTS, 1)

    def test_a_verify_slots_that_is_not_a_positive_int_is_refused(self):
        supported = {"support": "supported", "agent_slots": 7}
        for bad in (0, -1, True, 1.5, "2"):
            value = {**declaration(**{"claude-code": supported}), "verify_slots": bad}
            with self.subTest(bad), self.assertRaises(host_admission.DeclarationError) as raised:
                host_admission.validate_declaration(value)
            self.assertEqual(raised.exception.reason_code, "declaration_invalid")

    def test_build_slots_is_an_optional_plain_int_of_one_or_more(self):
        supported = {"support": "supported", "agent_slots": 7}
        base = declaration(**{"claude-code": supported})
        with_slots = {**base, "build_slots": 2}
        self.assertEqual(host_admission.validate_declaration(with_slots), with_slots)
        self.assertEqual(build_slot.count(with_slots), 2)
        self.assertIsNone(build_slot.count(base))
        for bad in (0, True, "2"):
            with self.subTest(bad), self.assertRaises(host_admission.DeclarationError) as raised:
                host_admission.validate_declaration({**base, "build_slots": bad})
            self.assertEqual(raised.exception.reason_code, "declaration_invalid")

    def test_memory_budget_gib_is_an_optional_positive_number_that_changes_no_other_member(self):
        eleven = json.loads((HOST_DECLARATIONS / "eleven-m5.json").read_text())
        for budget in (30, 0.5, 30.5):
            with self.subTest(budget):
                with_budget = {**eleven, "memory_budget_gib": budget}
                self.assertEqual(host_admission.validate_declaration(with_budget), with_budget)
                self.assertEqual(host_admission.verify_slots(with_budget), host_admission.verify_slots(eleven))
                self.assertEqual(host_admission.suite_jobs(with_budget), host_admission.suite_jobs(eleven))
                self.assertEqual(host_admission.verify_memory(with_budget, "elevenyellow/nodocom"),
                                 host_admission.verify_memory(eleven, "elevenyellow/nodocom"))
        for bad in (0, -1, -0.5, True, False, "30", None, [30], {"gib": 30}, float("nan"), float("inf")):
            with self.subTest(bad), self.assertRaises(host_admission.DeclarationError) as raised:
                host_admission.validate_declaration({**eleven, "memory_budget_gib": bad})
            self.assertEqual((raised.exception.reason_code, str(raised.exception)),
                             ("declaration_invalid", "memory_budget_gib"))

    def test_verify_repository_slots_is_an_optional_map_of_repository_to_count(self):
        supported = {"support": "supported", "agent_slots": 7}
        named = {**declaration(**{"claude-code": supported}),
                 "verify_repository_slots": {"example/alpha": 2, "example/beta": 1,
                                             "example/.github": 3}}
        empty = {**declaration(**{"claude-code": supported}), "verify_repository_slots": {}}
        without = declaration(**{"claude-code": supported})
        self.assertEqual(host_admission.validate_declaration(named), named)
        self.assertEqual(host_admission.validate_declaration(empty), empty)
        self.assertEqual(host_admission.validate_declaration(without), without)
        self.assertEqual(host_admission.repository_verify_slots(named, "example/alpha"), 2)
        self.assertEqual(host_admission.repository_verify_slots(named, "example/beta"), 1)
        self.assertEqual(host_admission.repository_verify_slots(named, "example/gamma"), 1)
        self.assertEqual(host_admission.repository_verify_slots(named, "example/.github"), 3)
        self.assertEqual(host_admission.repository_verify_slots(empty, "example/alpha"), 1)
        self.assertEqual(host_admission.repository_verify_slots(without, "example/alpha"), 1)
        self.assertEqual(host_admission.DEFAULT_REPOSITORY_VERIFY_SLOTS, 1)

    def test_a_verify_repository_slots_that_is_not_a_map_of_owner_repo_to_a_positive_int_is_refused(self):
        supported = {"support": "supported", "agent_slots": 7}
        for bad in ([], "example/alpha", 2, {"example/alpha": 0}, {"example/alpha": -1},
                    {"example/alpha": True}, {"example/alpha": 1.5}, {"example/alpha": "2"},
                    {"Example/Alpha": 2}, {"alpha": 2}, {"a/b/c": 2}, {"/alpha": 2}, {"": 1},
                    {"example/.": 1}, {"example/..": 1}, {".example/alpha": 1}):
            value = {**declaration(**{"claude-code": supported}), "verify_repository_slots": bad}
            with self.subTest(bad=bad), self.assertRaises(host_admission.DeclarationError) as raised:
                host_admission.validate_declaration(value)
            self.assertEqual(raised.exception.reason_code, "declaration_invalid")
            self.assertEqual(str(raised.exception), "verify_repository_slots")

    def test_invalid_declarations_are_refused(self):
        supported = {"support": "supported", "agent_slots": 7}
        for label, value in (
                ("below the floor", declaration(**{"claude-code": {
                    "support": "supported", "agent_slots": 3}})),
                ("boolean slots", declaration(**{"claude-code": {
                    "support": "supported", "agent_slots": True}})),
                ("host metric", {**declaration(**{"claude-code": supported}), "cpu": 8}),
                ("route member", declaration(**{"claude-code": {**supported, "memory": 1}})),
                ("unsupported with slots", declaration(codex={
                    "support": "unsupported", "agent_slots": 4})),
                ("reserved direct", declaration(direct=supported)),
                ("bad route name", declaration(**{"Claude Code": supported})),
                ("no routes", declaration()),
                ("schema two", {"schema_version": 2, "routes": {"claude-code": supported}})):
            with self.subTest(label), self.assertRaises(host_admission.DeclarationError) as raised:
                host_admission.validate_declaration(value)
            self.assertEqual(raised.exception.reason_code, "declaration_invalid")

    def test_load_reads_the_installed_file(self):
        with tempfile.TemporaryDirectory() as raw, \
                mock.patch.dict(os.environ, {"HOME": raw}):
            target = Path(raw) / ".agents/share/host-declaration.json"
            with self.assertRaises(host_admission.DeclarationError) as missing:
                host_admission.load_declaration()
            self.assertEqual(missing.exception.reason_code, "declaration_missing")
            target.parent.mkdir(parents=True)
            for label, text in (
                    ("not json", "{"),
                    ("duplicate key", '{"schema_version": 1, "schema_version": 1, "routes": '
                                      '{"claude-code": {"support": "supported", "agent_slots": 7}}}')):
                with self.subTest(label), self.assertRaises(host_admission.DeclarationError) as invalid:
                    target.write_text(text, encoding="utf-8")
                    host_admission.load_declaration()
                self.assertEqual(invalid.exception.reason_code, "declaration_invalid")
            target.unlink()
            for label, make in (("directory", lambda: target.mkdir()),
                                ("dangling symlink", lambda: target.symlink_to(Path(raw) / "nowhere"))):
                with self.subTest(label), self.assertRaises(host_admission.DeclarationError) as unusable:
                    make()
                    host_admission.load_declaration()
                self.assertEqual(unusable.exception.reason_code, "declaration_invalid")
                if target.is_dir():
                    target.rmdir()
                else:
                    target.unlink()
            committed = json.loads(COMMITTED_DECLARATION.read_text(encoding="utf-8"))
            target.write_text(COMMITTED_DECLARATION.read_text(encoding="utf-8"), encoding="utf-8")
            self.assertEqual(host_admission.load_declaration(), committed)

    def test_load_optional_is_none_when_missing_and_raises_when_invalid(self):
        with tempfile.TemporaryDirectory() as raw, \
                mock.patch.dict(os.environ, {"HOME": raw}):
            target = Path(raw) / ".agents/share/host-declaration.json"
            self.assertIsNone(host_admission.load_optional_declaration())
            target.parent.mkdir(parents=True)
            target.write_text("{", encoding="utf-8")
            with self.assertRaises(host_admission.DeclarationError) as invalid:
                host_admission.load_optional_declaration()
            self.assertEqual(invalid.exception.reason_code, "declaration_invalid")
            committed = json.loads(COMMITTED_DECLARATION.read_text(encoding="utf-8"))
            target.write_text(COMMITTED_DECLARATION.read_text(encoding="utf-8"), encoding="utf-8")
            self.assertEqual(host_admission.load_optional_declaration(), committed)

    def test_load_names_a_declaration_it_cannot_inspect_invalid_not_missing(self):
        with tempfile.TemporaryDirectory() as raw, \
                mock.patch.dict(os.environ, {"HOME": raw}):
            target = Path(raw) / ".agents/share/host-declaration.json"
            target.parent.mkdir(parents=True)
            target.write_text(COMMITTED_DECLARATION.read_text(encoding="utf-8"), encoding="utf-8")
            target.parent.chmod(0)
            try:
                if os.access(target, os.R_OK):
                    self.skipTest("the process bypasses directory permissions")
                with self.assertRaises(host_admission.DeclarationError) as raised:
                    host_admission.load_declaration()
            finally:
                target.parent.chmod(0o700)
            self.assertEqual(raised.exception.reason_code, "declaration_invalid")

    def test_verify_budget_seconds_is_an_optional_top_level_count(self):
        supported = {"support": "supported", "agent_slots": 7}
        with_budget = {**declaration(**{"claude-code": supported}), "verify_budget_seconds": 600}
        without = declaration(**{"claude-code": supported})
        self.assertEqual(host_admission.validate_declaration(with_budget), with_budget)
        self.assertEqual(host_admission.validate_declaration(without), without)
        self.assertEqual(host_admission.verify_budget_seconds(with_budget), 600)
        self.assertIsNone(host_admission.verify_budget_seconds(without))

    def test_a_verify_budget_seconds_that_is_not_a_positive_int_is_refused(self):
        supported = {"support": "supported", "agent_slots": 7}
        for bad in (0, -1, True, 1.5, "600"):
            value = {**declaration(**{"claude-code": supported}), "verify_budget_seconds": bad}
            with self.subTest(bad), self.assertRaises(host_admission.DeclarationError) as raised:
                host_admission.validate_declaration(value)
            self.assertEqual(raised.exception.reason_code, "declaration_invalid")


if __name__ == "__main__":
    unittest.main()
