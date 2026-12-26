"""The eleven-m5 memory budget and the declarations held to it.

Reads the host through tests/host_readings.py, so it runs on any machine; new files must be
`git add`-ed first.
Run: just agent-workflow-tests
"""
import json
import re
import unittest
from pathlib import Path

try:
    from . import host_readings
except ImportError:  # run directly: no parent package, and tests/ is sys.path[0]
    import host_readings

from agent_tools.hosts import host_alerts
from agent_tools.hosts.memory_floor import JETSAM_PRIORITY_DEFAULT, JETSAM_PRIORITY_MAX

TIER = "integration"

ROOT = Path(__file__).resolve().parents[1]
HOST = ROOT / "hosts" / "darwin" / "eleven-m5"
DECLARATION = ROOT / "home" / "common" / "agent-skills" / "host-declarations" / "eleven-m5.json"
GUIDE = HOST / "README.md"


class MemoryBudgetTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.got = host_readings.read("eleven-m5", "memory-budget")
        cls.budget = cls.got["budget"]

    def text(self, name):
        return (HOST / name).read_text(encoding="utf-8")

    def test_the_budget_sums_under_the_host_memory_with_the_floor(self):
        b = self.budget
        others = (
            b["colimaGiB"] + b["colimaOverheadGiB"] + b["verifySlots"] * b["verifyRunGiB"]
            + b["ciRunners"] * b["ciJobGiB"] + b["macosGiB"] + b["agentSessionsGiB"]
        )
        self.assertEqual(b["totalGiB"], 256)
        self.assertLessEqual(others, b["othersBudgetGiB"])
        self.assertLessEqual(
            b["omlxCeilingGiB"] + b["omlxOverCeilingGiB"] + b["othersBudgetGiB"] + b["floorGiB"], b["totalGiB"]
        )

    def test_the_budget_counts_the_agent_sessions_and_declares_the_floor_numbers(self):
        b = self.budget
        allowances = (
            b["colimaGiB"] + b["colimaOverheadGiB"] + b["verifySlots"] * b["verifyRunGiB"]
            + b["ciRunners"] * b["ciJobGiB"] + b["macosGiB"] + b["agentSessionsGiB"]
        )
        self.assertEqual(allowances, 50)
        self.assertLessEqual(allowances, b["othersBudgetGiB"])
        for key, value in (
            ("floorSamples", 3), ("floorGraceSeconds", 5), ("fastSampleSeconds", 2), ("slowSampleSeconds", 10),
            ("floorMarginGiB", 16), ("floorFallGiB", 2), ("floorMinTreeGiB", 1), ("runBoundGiB", 24), ("agentSessionsGiB", 5),
            ("verifyRunGiB", 3), ("verifySlots", 4),
        ):
            with self.subTest(key=key):
                self.assertEqual(b[key], value)
        self.assertGreater(b["runBoundGiB"], b["verifyRunGiB"])
        self.assertGreater(b["runBoundGiB"], b["ciJobGiB"])
        self.assertLessEqual(b["runBoundGiB"], b["othersBudgetGiB"])
        self.assertGreaterEqual(b["floorSamples"], 2)
        self.assertLess(b["fastSampleSeconds"], b["slowSampleSeconds"])

    def test_the_others_budget_is_what_the_model_and_floor_leave(self):
        b = self.budget
        self.assertEqual(b["othersBudgetGiB"], b["totalGiB"] - b["omlxCeilingGiB"] - b["omlxOverCeilingGiB"] - b["floorGiB"])
        self.assertEqual(b["othersBudgetGiB"], 52)
        self.assertEqual(b["floorGiB"], 10)

    def test_colima_starts_with_the_budgeted_memory(self):
        flags = self.got["colimaFlags"]
        self.assertEqual(
            flags, ["--vm-type=vz", "--vz-rosetta", "--cpus=8", "--memory=8", "--disk=200", "--activate=false"]
        )
        memory = [flag for flag in flags if flag.startswith("--memory=")]
        self.assertEqual(memory, [f"--memory={self.budget['colimaGiB']}"])
        docker = self.text("docker.nix")
        self.assertIn('"--memory=${toString budget.colimaGiB}"', docker)
        self.assertNotIn('"--memory=8"', docker)

    def test_omlx_reads_its_ceiling_from_the_budget(self):
        ceiling = self.got["omlxCeiling"]
        self.assertEqual(ceiling, self.budget["omlxCeilingGiB"])
        self.assertIs(type(ceiling), int)
        omlx = self.text("omlx.nix")
        self.assertEqual(omlx.count("memory_guard_custom_ceiling_gb"), 1)
        self.assertRegex(omlx, r"memory\.memory_guard_custom_ceiling_gb = budget\.omlxCeilingGiB;")

    def test_the_budget_counts_every_verify_slot(self):
        declared = json.loads(DECLARATION.read_text(encoding="utf-8"))["verify_slots"]
        self.assertEqual(self.budget["verifySlots"], declared)
        text = self.text("memory-budget.nix")
        self.assertIn("host-declarations/eleven-m5.json", text)
        self.assertNotRegex(text, r"verifySlots\s*=\s*\d")

    def test_the_verify_memory_declaration_matches_the_budget_and_the_floor_record(self):
        member = json.loads(DECLARATION.read_text(encoding="utf-8"))["verify_memory"]
        self.assertEqual(member["default_run_gib"], self.budget["verifyRunGiB"])
        self.assertIn(f"--record {member['floor_record']}", self.text("memory-watch.nix"))

    def test_the_budget_counts_every_ci_runner(self):
        self.assertEqual(self.budget["ciRunners"], len(self.got["runners"]))
        self.assertNotIn("ciRunners", self.text("memory-budget.nix"))
        self.assertRegex(
            self.text("default.nix"),
            r"ciRunners = builtins\.length \(builtins\.attrNames config\.services\.github-runners\);",
        )

    def test_the_omlx_plist_drops_the_ignored_jetsam_key_and_the_floor_daemon_applies_it(self):
        self.assertNotIn("JetsamProperties", self.got["omlxPlist"])
        self.assertEqual(self.got["jetsamElsewhere"], [])
        self.assertIn(f"--omlx-jetsam-priority {self.budget['omlxJetsamPriority']} ", self.got["floor"]["command"])

    def test_the_declared_jetsam_priority_sits_above_the_kernel_default_band(self):
        declared = self.budget["omlxJetsamPriority"]
        self.assertTrue(JETSAM_PRIORITY_DEFAULT < declared <= JETSAM_PRIORITY_MAX, declared)
        self.assertEqual(declared, 190)

    def test_the_omlx_plist_keeps_its_launchd_job(self):
        plist = self.got["omlxPlist"]
        for needle in ("<string>org.nixos.omlx</string>", "<key>KeepAlive</key>", "/bin/wait4path /nix/store", "-omlx-serve"):
            with self.subTest(needle=needle):
                self.assertIn(needle, plist)

    def test_the_budget_bounds_fseventsd_inside_the_macos_share(self):
        self.assertEqual(self.budget["fseventsdLimitGiB"], 4)
        self.assertLess(self.budget["fseventsdLimitGiB"], self.budget["macosGiB"])
        self.assertEqual(self.budget["fseventsdRestartMinutes"], 60)


class WatcherDeclarationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.got = host_readings.read("eleven-m5", "memory-budget")
        cls.budget = cls.got["budget"]
        cls.watch = cls.got["watch"]
        cls.trim = cls.got["trim"]

    def test_the_watcher_samples_every_minute_as_the_owner(self):
        owner = self.got["owner"]
        self.assertEqual(self.watch["UserName"], owner)
        self.assertEqual(self.watch["StartInterval"], 60)
        self.assertIs(self.watch["RunAtLoad"], True)
        self.assertIn(self.watch["KeepAlive"], (None, False))
        self.assertEqual(self.watch["home"], f"/Users/{owner}")
        self.assertRegex(self.watch["command"], r"^/nix/store/[0-9a-z]{32}-agent-platform/bin/omlx-memory-watch sample ")

    def test_the_watcher_reaches_gh_through_the_owner_job_path(self):
        # The card of a restart deferred for a day is raised with gh, which a daemon finds only on its own PATH.
        watch = self.watch
        self.assertIsNotNone(watch["path"], "the watcher has no PATH, so gh is not on it")
        self.assertEqual(watch["home"], f"/Users/{self.got['owner']}")
        upkeep = self.got.get("upkeep")
        if upkeep is not None:
            self.assertEqual((watch["path"], watch["home"]), (upkeep["path"], upkeep["home"]))
        entries = watch["path"].split(":")
        self.assertRegex(entries[0], r"^/nix/store/[0-9a-z]{32}-gh-[^/]+/bin$")
        self.assertTrue(any(re.fullmatch(r"/nix/store/\S+-git-[^/]+/bin", e) for e in entries[:3]), entries)
        self.assertIn("/run/current-system/sw/bin", entries)
        self.assertIn("--card-repo fagenorn/nix-config ", watch["command"])
        self.assertNotIn("TOKEN", watch["command"].upper())
        for name in self.got["sopsSecrets"]:
            with self.subTest(secret=name):
                self.assertFalse({"gh", "github", "forge"} & set(name.lower().split("_")), name)

    def test_the_watcher_uses_the_budgeted_floor_priority_and_record(self):
        command, budget = self.watch["command"], self.budget
        owner = self.got["owner"]
        for needle in (
            f"--floor-gib {budget['floorGiB']} ",
            f"--others-budget-gib {budget['othersBudgetGiB']} ",
            f"--omlx-jetsam-priority {budget['omlxJetsamPriority']} ",
            f"--state-dir /Users/{owner}/.omlx/memory ",
            "--host eleven-m5 ",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, command)
        self.assertTrue(command.endswith("--fseventsd-record /var/db/memory-watch/fseventsd.json"))

    def test_the_watcher_passes_the_unowned_alert_line(self):
        self.assertEqual(self.budget["unownedAlertGiB"], 5)
        self.assertIn(f"--unowned-alert-gib {self.budget['unownedAlertGiB']} ", self.watch["command"])

    def test_the_watcher_passes_the_verify_alert_line(self):
        self.assertEqual(self.budget["verifyAlertGiB"], 2.5)
        self.assertLess(self.budget["verifyAlertGiB"], self.budget["verifyRunGiB"])
        match = re.search(r"--verify-alert-gib (\S+) ", self.watch["command"])
        self.assertIsNotNone(match)
        self.assertEqual(float(match.group(1)), self.budget["verifyAlertGiB"])

    def test_the_watcher_passes_the_reactive_restart_numbers(self):
        budget, command = self.budget, self.watch["command"]
        numbers = tuple(
            budget[key] for key in
            ("omlxRestartTriggerGiB", "omlxRestartSamples", "omlxRestartRoomGiB", "omlxRestartMinMinutes"))
        self.assertEqual(numbers, (25, 3, 16, 30))
        self.assertRegex(command, r"--restart-command /nix/store/[0-9a-z]{32}-omlx-restart/bin/omlx-restart ")
        for needle in ("--restart-trigger-gib 25 ", "--restart-samples 3 ", "--restart-room-gib 16 ",
                       "--restart-min-minutes 30 "):
            with self.subTest(needle=needle):
                self.assertIn(needle, command)
        for needle in ("--now", "--reactive"):
            with self.subTest(needle=needle):
                self.assertNotIn(needle, command)
        lines = (HOST / "memory-budget.nix").read_text(encoding="utf-8").splitlines()
        index = next(i for i, line in enumerate(lines) if line.strip().startswith("omlxRestartRoomGiB"))
        self.assertIn("138 of 160", lines[index - 1])
        self.assertIn("provisional", lines[index - 2] + lines[index - 1])

    def test_the_watcher_leaves_the_alert_settings_to_the_shared_module(self):
        for needle in ("--alert-settings", "--alert-log", "--telegram-api", "telegram.json", "sops", "--gh", "--repo"):
            with self.subTest(needle=needle):
                self.assertNotIn(needle, self.watch["command"])

    def test_no_sops_secret_is_added_for_alerts(self):
        names = self.got["sopsSecrets"]
        self.assertIn("hf_token", names)
        for name in names:
            with self.subTest(name=name):
                self.assertNotIn("telegram", name)
                self.assertNotIn("alert", name)

    def test_the_fseventsd_trim_runs_as_root_with_the_budgeted_limit(self):
        command, budget = self.trim["command"], self.budget
        self.assertIsNone(self.trim["UserName"])
        self.assertEqual(self.trim["StartInterval"], 60)
        self.assertIn(self.trim["KeepAlive"], (None, False))
        self.assertRegex(command, r"-agent-platform/bin/omlx-memory-watch fseventsd --record /var/db/memory-watch/fseventsd\.json ")
        self.assertIn(f"--limit-gib {budget['fseventsdLimitGiB']} ", command)
        self.assertIn(f"--min-restart-minutes {budget['fseventsdRestartMinutes']}", command)


    def test_the_census_runs_as_root_every_minute(self):
        census = self.got["census"]
        self.assertIsNone(census["UserName"])
        self.assertEqual(census["StartInterval"], 60)
        self.assertIs(census["RunAtLoad"], True)
        self.assertIn(census["KeepAlive"], (None, False))
        self.assertEqual(census["StandardOutPath"], "/var/log/memory-census.log")
        self.assertRegex(
            census["command"],
            r"^/nix/store/[0-9a-z]{32}-agent-platform/bin/omlx-memory-watch census --record /var/db/memory-watch/census\.json$")


class FloorDaemonTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.got = host_readings.read("eleven-m5", "memory-budget")
        cls.budget = cls.got["budget"]
        cls.floor = cls.got["floor"]

    def test_the_floor_daemon_runs_as_root_with_every_budgeted_number(self):
        command, budget = self.floor["command"], self.budget
        self.assertIsNone(self.floor["UserName"])
        self.assertIs(self.floor["KeepAlive"], True)
        self.assertIs(self.floor["RunAtLoad"], True)
        self.assertEqual(self.floor["StandardOutPath"], "/var/log/memory-floor.log")
        self.assertRegex(command, r"^/nix/store/[0-9a-z]{32}-agent-platform/bin/memory-floor enforce ")
        for flag, key in (
            ("floor-gib", "floorGiB"), ("floor-samples", "floorSamples"), ("grace-seconds", "floorGraceSeconds"),
            ("margin-gib", "floorMarginGiB"), ("fall-gib", "floorFallGiB"), ("min-tree-gib", "floorMinTreeGiB"), ("fast-seconds", "fastSampleSeconds"),
            ("slow-seconds", "slowSampleSeconds"), ("run-bound-gib", "runBoundGiB"),
            ("omlx-jetsam-priority", "omlxJetsamPriority"),
            ("pressure-gib", "floorPressureGiB"), ("pressure-gap-minutes", "floorPressureGapMinutes"),
        ):
            with self.subTest(flag=flag):
                self.assertIn(f"--{flag} {budget[key]} ", command)
        self.assertEqual((budget["floorPressureGiB"], budget["floorPressureGapMinutes"]), (115, 30))
        self.assertEqual(budget["floorPressureGapMinutes"], budget["omlxRestartMinMinutes"])
        declared = (ROOT / "hosts/darwin/eleven-m5/memory-budget.nix").read_text()
        self.assertIn("floorPressureGapMinutes = omlxRestartMinMinutes;", declared)
        self.assertIn("--census-record /var/db/memory-watch/census.json ", command)
        self.assertIn(f"--agent-user {self.got['owner']} ", command)
        for needle in ("--watch-log", ".omlx"):
            with self.subTest(needle=needle):
                self.assertNotIn(needle, command)
        self.assertTrue(command.endswith("--record /var/db/memory-watch/floor.json"))

    def test_the_floor_daemon_declares_the_agent_roots_and_every_runner_user(self):
        command, owner = self.floor["command"], self.got["owner"]
        for root in (
            f"'/Users/{owner}/Projects/*/.worktrees/*'",
            f"'/Users/{owner}/.workbench/worktrees/*/*'",
            "'/private/tmp/verify-pending-*'",
            "'/private/var/folders/*/*/T/verify-pending-*'",
        ):
            with self.subTest(root=root):
                self.assertIn(f"--agent-root {root} ", command)
        users = {"_github-runner" if user is None else user for user in self.got["runnerUsers"]}
        self.assertTrue(users)
        for user in users:
            with self.subTest(user=user):
                self.assertEqual(command.count(f"--runner-user {user} "), 1)
        self.assertEqual(command.count("--runner-user "), len(users))
        for session in ("claude", ".claude-unwrapped", "agy", "codex"):
            with self.subTest(session=session):
                self.assertEqual(command.count(f"--agent-session {session} "), 1)
        self.assertGreater(command.index("--agent-session "), command.rindex("--agent-root "))


class GuideTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.got = host_readings.read("eleven-m5", "memory-budget")
        cls.guide = GUIDE.read_text(encoding="utf-8")
        cls.section = cls.between(cls.guide, "## Memory budget", "\n## ")
        cls.alerts = cls.between(cls.section, "### Alerts", "\n### ")
        cls.restarts = cls.between(cls.guide, "## What else an activation restarts", "\n## ")

    @staticmethod
    def between(text, start, end):
        begin = text.find(start)
        if begin < 0:
            return ""
        finish = text.find(end, begin + len(start))
        return text[begin:] if finish < 0 else text[begin:finish]

    def test_the_guide_tables_every_budget_member(self):
        self.assertTrue(self.section, "the guide has no `## Memory budget` section")
        for key in self.got["budget"]:
            with self.subTest(key=key):
                self.assertIn(f"`{key}`", self.section)

    def test_the_guide_states_the_verify_slot_memory_wait(self):
        budget = self.between(self.section, "## Memory budget", "\n### ")
        for needle in ("verify_memory", "available_at"):
            with self.subTest(needle=needle):
                self.assertIn(needle, budget)

    def test_the_guide_says_what_to_do_for_a_new_workload(self):
        for needle in ("### When you add a workload", "memory-budget.nix", "tests/test_memory_budget.py", "memory-peaks.jsonl"):
            with self.subTest(needle=needle):
                self.assertIn(needle, self.section)

    def test_the_guide_marks_the_unmeasured_allowances_provisional(self):
        for key in ("verifyRunGiB", "ciJobGiB", "macosGiB", "verifyAlertGiB"):
            with self.subTest(key=key):
                lines = [line for line in self.section.splitlines() if line.startswith(f"| `{key}` |")]
                self.assertTrue(lines)
                for line in lines:
                    self.assertIn("provisional", line)
        for needle in ("peak_others_gib", "phys_footprint"):
            with self.subTest(needle=needle):
                self.assertIn(needle, self.section)

    def test_the_guide_tests_one_verify_run_by_tree_samples_not_the_day_line(self):
        self.assertNotIn("nobody has measured", self.section)
        row = next(line for line in self.section.splitlines() if line.startswith("| `verifyRunGiB` |"))
        self.assertIn("tree samples are the evidence", row)
        self.assertIn("tests only the aggregate others budget", row)
        paragraph = next(p for p in self.section.split("\n\n") if p.startswith("`verifyRunGiB`, `ciJobGiB`"))
        flat = " ".join(paragraph.split())
        self.assertIn("cannot show that one verification run stayed within `verifyRunGiB`", flat)
        self.assertIn("per-tree samples", flat)
        nix = (HOST / "memory-budget.nix").read_text()
        comment = nix.split("verifyRunGiB = 3;")[0].rsplit("One verification run", 1)[1]
        self.assertNotIn("checked against the day line", comment)

    def test_the_guide_names_the_sample_records(self):
        for needle in (
            "~/.omlx/memory/samples/<day>.jsonl", "peak_unowned_gib", "peak_unowned_at", "census_samples",
            "records_since", "14 days", "peak_verify_gib", "peak_verify_at", "verify_runs",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, self.section)

    def test_the_guide_says_a_run_peaked_on_another_day_is_not_counted(self):
        self.assertIn("whose peak is dated on another day", self.section)
        self.assertIn("counted in no `verify_runs`", self.section)

    def test_the_guide_names_the_recorded_events(self):
        for needle in (
            "ram_disk_attached", "vm_started", "floor_kill", "verify_run", "verify_started", "ci_job_started",
            "hdiutil info", "vz.pid", "between two samples", "tree_peak_bytes",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, self.section)

    def test_the_guide_names_the_alert_settings_file(self):
        self.assertTrue(self.alerts, "the guide has no `### Alerts` subsection")
        for needle in (
            f"~/{host_alerts.RELATIVE_SETTINGS}", f"~/{host_alerts.RELATIVE_LOG}", "0600", "enabled", "bot_token",
            "chat_id", "console",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, self.alerts)
        for needle in ("sops", "gh issue"):
            with self.subTest(needle=needle):
                self.assertNotIn(needle, self.alerts)

    def test_the_guide_lists_every_alert_kind(self):
        kinds = re.findall(r"^- `([a-z_]+)`:", self.alerts, re.MULTILINE)
        self.assertEqual(kinds, [
            "jetsam", "low_memory", "fseventsd_restarted", "fseventsd_held", "fseventsd_restart_failed",
            "memory_kill", "floor_unmet", "jetsam_priority_unset", "jetsam_priority_mismatch", "unowned_memory", "verify_tree",
            "omlx_restarted"])

    def test_the_guide_states_the_reactive_restart(self):
        restart = self.between(self.section, "### Reactive restart", "\n### ")
        self.assertTrue(restart, "the guide has no `### Reactive restart` subsection")
        for needle in (
            "omlx-restart --reactive", "/api/status", "active_requests", "waiting_requests",
            "~/.omlx/memory/omlx-restart.json", "~/.omlx/memory/omlx-restarts.jsonl", "omlx_restart outcome=",
            "--now", ".restart-needed",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, restart)

    def test_the_guide_tables_the_reactive_restart_numbers(self):
        budget = self.got["budget"]
        for key in ("omlxRestartTriggerGiB", "omlxRestartSamples", "omlxRestartRoomGiB", "omlxRestartMinMinutes"):
            with self.subTest(key=key):
                lines = [line for line in self.section.splitlines() if line.startswith(f"| `{key}` | {budget[key]} |")]
                self.assertEqual(len(lines), 1)
                if key == "omlxRestartRoomGiB":
                    self.assertIn("provisional", lines[0])
                    self.assertIn("138 of 160", lines[0])

    def test_the_guide_states_what_makes_fseventsd_grow(self):
        for needle in (
            "### What makes fseventsd grow", "JetsamEvent-2026-11-20-002944.ips", "51.53 GiB", "5210544", "node_modules",
            "exclusion", "fseventsd-trim",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, self.section)

    def test_the_guide_states_how_the_floor_ends_workloads_and_sets_the_priority(self):
        floor = self.between(self.section, "### The memory floor", "\n### ")
        self.assertTrue(floor, "the guide has no `### The memory floor` subsection")
        for needle in (
            "~/.omlx/logs/memory-watch.log", "/var/log/memory-floor.log", "/var/db/memory-watch/floor.json",
            "memory_kill", "reason=", "owner=", "root_pid=", "tree_gib=", "available_before_gib=",
            "available_after_gib=", "signals=", "launchd ignores", "without a restart",
            "JETSAM_PRIORITY_DEFAULT", "launchd's own", "never lowers", "floor_unmet", "floorMinTreeGiB",
            "agent_run", "verify_run", "agent_session", "ci_job", "refused_root", "launchd_service",
            "class=", "local_processes=", "floor_start", "ci-order",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, floor)
        for needle in ("memory_kill", "floor_unmet", "jetsam_priority_unset"):
            with self.subTest(alert=needle):
                self.assertIn(f"- `{needle}`:", self.alerts)

    def test_the_guide_states_the_floor_with_the_fastest_fall_and_the_reaction_time(self):
        floor = self.between(self.section, "### Why the floor is 10 GiB", "\n### ")
        self.assertTrue(floor, "the guide has no `### Why the floor is 10 GiB` subsection")
        prose = " ".join(floor.split())
        for needle in (
            "10 GiB", "three samples 2 s apart", "5 s SIGTERM grace", "24 Nov", "256 - 192 - 2 - 10 = 52 GiB",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, floor + self.section)
        # Each figure is read from the sentence that owns it, so a later sentence repeating it cannot satisfy the check.
        sentences = re.split(r"(?<=\.) ", prose.replace("`", ""))
        for anchor, figures in (
            ("The fastest fall in available memory", ("39 GiB in one minute", "an average over that minute")),
            ("nominally needs", ("about 11 s", "to SIGKILL")),
            ("That is about", ("about 7 GiB", "one-minute rate")),
            ("estimated", ("steady decline", "eligible workload", "10 GiB floor", "estimated 3 GiB of margin")),
        ):
            owners = [sentence for sentence in sentences if anchor in sentence]
            self.assertEqual(len(owners), 1, f"expected one sentence with {anchor!r}, got {owners}")
            for figure in figures:
                with self.subTest(anchor=anchor, figure=figure):
                    self.assertIn(figure, owners[0])
        for caveat in (
            "a shorter burst can fall faster", "more than 7 GiB in under 11 s", "no eligible workload",
            "scans processes after each sample",
        ):
            with self.subTest(caveat=caveat):
                self.assertIn(caveat, prose)
        self.assertNotRegex(prose, r"leaves about 3 GiB of margin")
        self.assertIn("| `floorGiB` | 10 |", self.section)
        self.assertIn("| `othersBudgetGiB` | 52 |", self.section)
        self.assertNotIn("16 GiB is kept back", self.section)

    def test_the_guide_lists_the_new_daemons_among_restarts(self):
        self.assertTrue(self.restarts)
        for needle in ("omlx-memory-watch", "fseventsd-trim", "memory-floor", "memory-census"):
            with self.subTest(needle=needle):
                self.assertIn(needle, self.restarts)

    def test_the_guide_states_how_unowned_memory_is_measured(self):
        unowned = self.between(self.section, "### Unowned memory", "\n### ")
        self.assertTrue(unowned, "the guide has no `### Unowned memory` subsection")
        for needle in (
            "sys_footprint", "total footprint", "/var/db/memory-watch/census.json", "/var/log/memory-census.log",
            "double-counts", "census_seconds", "incomplete census",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, unowned)


if __name__ == "__main__":
    unittest.main()
