"""The release command: profile (#124 spec §5), adapter and deploy inspection (issue 465), transaction (#128).

Run: just agent-workflow-tests
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_tools.console import event_log, release_card
from agent_tools.release import release

from . import forge_world
from . import release_test_support as support
from .actions_world import MERGE
from .forge_world import CANONICAL, ROWS, ForgeWorld

REPO = Path(__file__).resolve().parents[1]
PYTHON = REPO / "python"
SHARE = REPO / "home/common/agent-skills"

TIER = "integration"  # git worlds and fake-forge children, over the release driver


class ReleaseCommandCase(unittest.TestCase):
    """Runs `python -m agent_tools.release.release` against a temporary copy of this repository's
    contract under a temporary HOME holding the committed platform manifest, as the
    resolver suite's `install_home` does."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve() / "home"
        (self.home / ".agents/share").mkdir(parents=True)
        for name in ("platform-manifest.json", "host-declaration.json"):
            shutil.copy(SHARE / name, self.home / ".agents/share" / name)
        self.root = Path(tmp.name).resolve() / "project"
        (self.root / ".agents").mkdir(parents=True)
        shutil.copytree(REPO / ".agents/instructions", self.root / ".agents/instructions")
        for name in ("AGENTS.md", "CLAUDE.md"):
            shutil.copy(REPO / name, self.root / name)
        self.write_contract(json.loads((REPO / ".agents/project.json").read_text("utf-8")))
        subprocess.run(["git", "init", "--quiet"], cwd=self.root, check=True)
        self.host_store = Path(tmp.name).resolve() / "host/.agents/state/console/events.sqlite3"

    def run_in_process(self, *args, cwd=None):
        """`release.main` in this process, with the host console store patched to
        `self.host_store` (never under `self.home`); returns (code, document, stderr)."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, {"HOME": str(self.home)}))
            stack.enter_context(mock.patch.object(release_card, "host_store",
                                                  return_value=self.host_store))
            if cwd is not None:
                stack.enter_context(contextlib.chdir(cwd))
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            code = release.main([*args, "--repo-root", str(self.root)])
        return code, json.loads(out.getvalue()), err.getvalue()

    def card(self, commit, version, answer=None, store=None):
        """Post a release card to `store` (the host store by default) and optionally answer it."""
        path = store or self.host_store
        path.parent.mkdir(parents=True, exist_ok=True)
        log = event_log.EventLog(path)
        try:
            (posted,) = log.append([release_card.posted_row(commit, version)])
            if answer is not None:
                log.append([release_card.answered_row(posted.seq, answer)])
        finally:
            log.close()
        return posted.seq

    def write_contract(self, contract):
        (self.root / ".agents/project.json").write_text(json.dumps(contract), encoding="utf-8")

    def contract(self):
        return json.loads((self.root / ".agents/project.json").read_text("utf-8"))

    def run_release(self, *args, env=None, repo_root=True, cwd=None):
        env = dict(os.environ, PYTHONPATH=str(PYTHON), HOME=str(self.home), **(env or {}))
        tail = ["--repo-root", str(self.root)] if repo_root else []
        result = subprocess.run([sys.executable, "-m", "agent_tools.release.release", *args, *tail],
                                capture_output=True, text=True, env=env, timeout=120,
                                cwd=cwd)
        return result.returncode, json.loads(result.stdout), result.stderr

class ProfileInspectTest(ReleaseCommandCase):
    def test_reports_exactly_seven_members_for_nix_config(self):
        code, report, err = self.run_release("profile", "inspect", "github-release")
        self.assertEqual(code, 0, err)
        self.assertEqual(sorted(report), ["bindings", "conformance", "graphs", "profile",
                                          "repairs", "schema_version", "subject"])
        self.assertEqual(report["schema_version"], 1)
        self.assertTrue(report["profile"]["admissible"])
        self.assertEqual([n["id"] for n in report["graphs"]["publication"]], ["tag", "github-release"])
        self.assertEqual(report["graphs"]["handoffs"],
                         [{"from": "publication", "to": "activation", "receipt": "activation_not_applicable"}])
        derived = [o for o in report["graphs"]["proof"] if o["derived"]]
        self.assertEqual([(o["class"], o["predicate"], o["roots"]) for o in derived],
                         [("published_artifact_identity", "publication_visible", "tag"),
                          ("published_artifact_identity", "publication_visible", "github-release")])
        self.assertEqual(sorted(report["conformance"]["checks"]),
                         ["repository.release_profile.observation_deadline",
                          "repository.release_profile.restore_anchor",
                          "repository.release_profile.rolled_back_reachable"])
        for check in report["conformance"]["checks"].values():
            self.assertEqual(check, {"status": "passed", "reason_code": None})
        self.assertEqual(report["bindings"]["adapters"]["forge"]["adapter"], "github-forge")
        self.assertEqual(report["subject"]["project_id"], "fagenorn/nix-config")

    def test_an_inadmissible_profile_still_reports_in_full(self):
        contract = self.contract()
        del contract["release"]["profiles"]["github-release"]["publication"]["actions"][0][
            "observation_deadline_ms"]
        self.write_contract(contract)
        code, report, err = self.run_release("profile", "inspect", "github-release")
        self.assertEqual(code, 0, err)
        self.assertFalse(report["profile"]["admissible"])
        check = report["conformance"]["checks"]["repository.release_profile.observation_deadline"]
        self.assertEqual(check, {"status": "failed", "reason_code": "observation_deadline_optional"})
        self.assertIn({"repair_id": "release_profile.deadline.require",
                       "pointer": "/release/profiles/github-release/publication/actions/0",
                       "safety_class": "user_action"}, report["repairs"])

    def test_typed_errors_and_resolver_refusals(self):
        code, payload, _ = self.run_release("profile", "inspect", "nope")
        self.assertEqual((code, payload["error"]["code"]), (2, "profile_unknown"))
        contract = self.contract()
        contract["release"] = "unsupported"
        # The replaced release no longer holds the profile that production.release_profile names.
        contract.pop("production", None)
        self.write_contract(contract)
        code, payload, _ = self.run_release("profile", "inspect", "github-release")
        self.assertEqual((code, payload["error"]["code"]), (2, "release_unsupported"))
        del contract["release"]
        self.write_contract(contract)
        code, payload, _ = self.run_release("profile", "inspect", "github-release")
        self.assertEqual((code, payload["error"]["code"]), (2, "invalid_contract"))

class PublicationFreeInspectTest(ReleaseCommandCase):
    """A publication-free profile is a declared profile: reported, with nothing in it (#368 D7)."""

    def test_reports_empty_graphs_and_no_handoff(self):
        contract = self.contract()
        profile = json.loads((REPO / "tests/fixtures/release/publication-free-profile.json")
                             .read_text("utf-8"))
        contract["release"] = {"profiles": {"forge-target": profile}}
        contract.pop("production", None)
        self.write_contract(contract)
        code, report, err = self.run_release("profile", "inspect", "forge-target")
        self.assertEqual(code, 0, err)
        self.assertEqual(sorted(report), ["bindings", "conformance", "graphs", "profile",
                                          "repairs", "schema_version", "subject"])
        self.assertTrue(report["profile"]["admissible"])
        self.assertEqual(report["profile"]["deadlines"], {})
        self.assertEqual(report["graphs"], {
            "phases": ["publication", "activation"], "publication": [], "activation": [],
            "handoffs": [], "proof": [], "recovery": []})
        self.assertEqual(report["bindings"]["targets"], profile["bindings"]["targets"])
        self.assertEqual(report["bindings"]["adapters"]["forge"]["adapter"], "github-forge")
        self.assertEqual(report["bindings"]["adapters"]["forge"]["config"], {})
        self.assertEqual(report["conformance"]["adapters"]["forge"]["modes"], {})
        self.assertEqual(report["conformance"]["findings"], [])
        for check in report["conformance"]["checks"].values():
            self.assertEqual(check, {"status": "passed", "reason_code": None})
        code, payload, _ = self.run_release("profile", "inspect", "github-release")
        self.assertEqual((code, payload["error"]["code"]), (2, "profile_unknown"))

class AdapterInspectTest(ReleaseCommandCase):
    """`release adapter inspect` resolves no project, so it runs without `--repo-root`."""

    def adapter(self, *args, env=None):
        return self.run_release("adapter", "inspect", *args, env=env, repo_root=False)

    def test_typed_errors(self):
        code, payload, _ = self.adapter("nope", "tag", "--parameters", "{}")
        self.assertEqual((code, payload["error"]["code"], payload["error"]["repair_id"]),
                         (2, "adapter_unknown", "release.adapter.unknown"))
        code, payload, _ = self.adapter("github-forge", "merge", "--parameters", "{}")
        self.assertEqual((code, payload["error"]["code"], payload["error"]["repair_id"]),
                         (2, "operation_unknown", "release.adapter.operation_unknown"))
        for text in ("[1]", "{"):
            code, payload, _ = self.adapter("github-forge", "tag", "--parameters", text)
            self.assertEqual((code, payload["error"]["code"], payload["error"]["repair_id"]),
                             (2, "parameters_invalid", "release.adapter.parameters_invalid"))

    def test_reads_a_live_pull_request_through_the_adapter(self):
        world = ForgeWorld(self)
        world.respond_json("gh", ROWS["pr_merge.view"]["argv"][1:], {
            "state": "OPEN", "baseRefName": CANONICAL["branch"], "headRefName": "topic",
            "headRefOid": CANONICAL["commit"], "mergeCommit": None,
            "url": "https://github.com/fagenorn/nix-config/pull/336", "statusCheckRollup": []})
        world.respond_json("gh", ROWS["pr_merge.base_ref"]["argv"][1:],
                           {"object": {"sha": CANONICAL["base_tip"]}})
        world.respond_json("gh", ROWS["pr_merge.protection"]["argv"][1:], forge_world.FLOOR_PROTECTION)
        parameters = {"target": {"kind": "github_repository", "repository": CANONICAL["slug"],
                                 "branch": CANONICAL["branch"]},
                      "candidate": {"version": CANONICAL["tag"], "commit": CANONICAL["commit"],
                                    "merge": {"pr": CANONICAL["pr"], "base_tip": CANONICAL["base_tip"]}}}
        code, observation, err = self.adapter("github-forge", "pr_merge", "--parameters",
                                              json.dumps(parameters), env=world.env())
        self.assertEqual(code, 0, err)
        self.assertEqual(observation["outcome"], "absent")
        self.assertEqual(observation["facts"]["protection"]["status"], "protected")
        self.assertIs(observation["facts"]["protection"]["strict"], True)
        self.assertTrue(world.calls())
        self.assertFalse(any(call["token_visible"] for call in world.calls()))

class DeployInspectRemovedTest(ReleaseCommandCase):
    """Platform 2.0.0 removes `release deploy inspect`: the subcommand is not a choice."""

    def test_the_deploy_subcommand_is_an_invalid_choice(self):
        env = dict(os.environ, PYTHONPATH=str(PYTHON), HOME=str(self.home))
        result = subprocess.run(
            [sys.executable, "-m", "agent_tools.release.release", "deploy", "inspect",
             "--commit", MERGE, "--repo-root", str(self.root)],
            capture_output=True, text=True, env=env, timeout=120)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("invalid choice", result.stderr)


class CandidateCommandCase(ReleaseCommandCase):
    """A world, a notes file and the candidate flags of nix-config's own profile."""

    def setUp(self):
        super().setUp()
        self.world = ForgeWorld(self)
        self.world.verification_ready()
        notes = tempfile.TemporaryDirectory()
        self.addCleanup(notes.cleanup)
        self.notes = Path(notes.name) / "notes.md"
        self.notes.write_text("notes body\n", encoding="utf-8")

    def candidate(self):
        return ["--commit", CANONICAL["commit"], "--version", CANONICAL["tag"],
                "--title", CANONICAL["title"], "--notes-file", str(self.notes)]

    def store_exists(self):
        return (self.root / ".git/agent-release").exists()

    def preview(self):
        code, document, err = self.run_release("transaction", "preview", *self.candidate())
        self.assertEqual(code, 0, err)
        return document

    def run_with(self, tokens):
        confirms = [part for token in tokens for part in ("--confirm", token)]
        return self.run_in_process("transaction", "run", *self.candidate(), *confirms,
                                   cwd=self.root)


class TransactionCommandTest(CandidateCommandCase):
    """`release transaction` against nix-config's own profile (#128 spec §1, §4–§7)."""

    def setUp(self):
        super().setUp()
        self.card(CANONICAL["commit"], CANONICAL["tag"], release_card.APPROVE)

    def test_preview_names_tag_and_release(self):
        document = self.preview()
        self.assertEqual([c["action"] for c in document["confirmations"]], ["tag", "github-release"])
        self.assertEqual({c["version"] for c in document["confirmations"]}, {CANONICAL["tag"]})
        self.assertFalse(self.store_exists())

    def test_run_without_every_current_token_writes_nothing(self):
        tokens = [c["token"] for c in self.preview()["confirmations"]]
        for code, supplied in (("confirmation_required", []),
                               ("confirmation_required", tokens[:1]),
                               ("confirmation_stale", ["tag:000000000000", tokens[1]])):
            with self.subTest(supplied=supplied):
                exit_code, document, err = self.run_with(supplied)
                self.assertEqual((exit_code, document["error"]["code"]), (3, code), err)
        self.assertFalse(self.store_exists())

    def test_status_shows_a_nonterminal_release(self):
        self.world.invoke_ready(guard_exit=1)
        self.world.not_found("gh", ROWS["tag.ref"]["argv"][1:])
        self.world.not_found("gh", ROWS["release.view"]["argv"][1:])
        tokens = [c["token"] for c in self.preview()["confirmations"]]
        exit_code, result, err = self.run_with(tokens)
        self.assertEqual((exit_code, result["next"]), (0, "attention"), err)
        code, status, err = self.run_release("transaction", "status")
        self.assertEqual(code, 0, err)
        release = status["release"]
        self.assertEqual((release["state"], release["terminal"]), ("attention_required", None))
        self.assertEqual([(a["name"], a["status"], a["attempts"]) for a in release["actions"]],
                         [("tag", "absent", 1), ("github-release", None, 0)])
        self.assertEqual(sorted(g["grant_id"] for g in release["grants"]), sorted(tokens))

    def test_a_release_already_on_the_forge_runs_to_done(self):
        self.world.canonical()
        # canonical() overwrote the tip and protection reads.
        self.world.verification_ready()
        tokens = [c["token"] for c in self.preview()["confirmations"]]
        exit_code, result, err = self.run_with(tokens)
        self.assertEqual((exit_code, result["state"], result["next"]), (0, "succeeded", "done"), err)
        code, status, err = self.run_release("transaction", "status")
        self.assertIsNotNone(status["release"]["receipt"])
        self.assertFalse(any(c["argv"][:2] == ["release", "create"] for c in self.world.calls()))

    def test_a_release_parked_after_an_effect_is_disposed_by_preview_then_run(self):
        """Issue 1050: the tag is published, the GitHub release can never be created."""
        self.world.invoke_ready(create_exit=1, create_stderr="gh: HTTP 422")
        self.world.not_found("gh", ROWS["tag.ref"]["argv"][1:])
        self.world.not_found("gh", ROWS["release.view"]["argv"][1:])
        self.run_with([c["token"] for c in self.preview()["confirmations"]])
        self.world.respond_json("gh", ROWS["tag.ref"]["argv"][1:],
                                {"object": {"type": "tag", "sha": CANONICAL["tag_object"]}})
        self.world.respond_json("gh", ROWS["tag.object"]["argv"][1:],
                                {"object": {"type": "commit", "sha": CANONICAL["commit"]}})
        _, resume, _ = self.run_release("transaction", "preview")
        confirms = [part for c in resume["confirmations"] for part in ("--confirm", c["token"])]
        code, result, err = self.run_in_process("transaction", "run", *confirms, cwd=self.root)
        self.assertEqual((code, result["next"]), (0, "attention"), err)
        code, document, _ = self.run_release("transaction", "preview", *self.candidate())
        self.assertEqual((code, document["error"]["code"]), (3, "release_in_flight"))
        self.assertIn("--dispose no_recovery_path", document["error"]["detail"])
        dispose = ["--dispose", "no_recovery_path"]
        for argv, refusal in (([*dispose], "reference_required"),
                              (["--reference", "why"], "dispose_invalid"),
                              ([*dispose, "--reference", "why", *self.candidate()],
                               "dispose_invalid")):
            code, document, _ = self.run_release("transaction", "preview", *argv)
            self.assertEqual((code, document["error"]["code"]), (3, refusal))
        dispose += ["--reference", "the release can never be created"]
        code, document, err = self.run_release("transaction", "preview", *dispose)
        self.assertEqual((code, document["mode"]), (0, "dispose"), err)
        token = document["confirmations"][0]["token"]
        code, refused, _ = self.run_in_process("transaction", "run", *dispose, cwd=self.root)
        self.assertEqual((code, refused["error"]["code"]), (3, "confirmation_required"))
        code, result, err = self.run_in_process("transaction", "run", *dispose, "--confirm",
                                                token, cwd=self.root)
        self.assertEqual((code, result["state"], result["next"]), (0, "failed", "disposed"), err)
        _, status, _ = self.run_release("transaction", "status")
        self.assertEqual((status["release"]["state"], status["release"]["disposition"]["reference"]),
                         ("failed", "the release can never be created"))

    def test_typed_refusals(self):
        code, document, _ = self.run_release("transaction", "preview", "--commit", "1" * 40)
        self.assertEqual((code, document["error"]["code"]), (3, "candidate_required"))
        code, document, _ = self.run_release("transaction", "abandon", cwd=self.world.checkout)
        self.assertEqual((code, document["error"]["code"]), (3, "cwd_mismatch"))

    def test_an_unexpected_failure_keeps_the_envelope_and_logs_the_original_error(self):
        tokens = [c["token"] for c in self.preview()["confirmations"]]
        (self.root / ".git/agent-release").write_text("not a directory", encoding="utf-8")
        exit_code, document, err = self.run_with(tokens)
        self.assertEqual((exit_code, document["error"]["code"]), (2, "resolver_failure"))
        self.assertIn("Traceback", err)
        self.assertRegex(err, r"(FileExistsError|NotADirectoryError)")

    def test_an_unadopted_repository_gets_the_resolver_refusal_byte_for_byte(self):
        bare = self.root.parent / "bare"
        (bare / ".git").mkdir(parents=True)
        env = dict(os.environ, PYTHONPATH=str(PYTHON), HOME=str(self.home))
        def raw(*argv):
            return subprocess.run([sys.executable, "-m", *argv, "--repo-root", str(bare)],
                                  capture_output=True, env=env, timeout=120)
        ours = raw("agent_tools.release.release", "transaction", "status")
        theirs = raw("agent_tools.project_contract.resolve_project", "resolve", "--require", "release")
        self.assertEqual((ours.returncode, ours.stdout), (2, theirs.stdout))
        self.assertEqual(theirs.returncode, 2)


class ApprovalCommandTest(CandidateCommandCase):
    """The run is refused unless the host console records an approved card of the candidate."""

    def reaches_done(self):
        self.world.canonical()
        self.world.verification_ready()  # canonical() overwrote the tip and protection reads.

    def tokens(self):
        return [c["token"] for c in self.preview()["confirmations"]]

    def test_a_run_with_no_card_or_no_console_is_refused_in_one_line_and_writes_nothing(self):
        tokens = self.tokens()
        code, document, err = self.run_with(tokens)
        self.assertEqual((code, document["error"]["code"]), (3, "approval_unreadable"), err)
        self.assertNotIn("\n", document["error"]["detail"])
        self.card("f" * 40, "v0.0.1")
        code, document, err = self.run_with(tokens)
        self.assertEqual((code, document["error"]["code"]), (3, "release_unapproved"), err)
        self.assertNotIn("\n", document["error"]["detail"])
        self.assertFalse(self.store_exists())

    def test_an_approval_of_another_candidate_does_not_count(self):
        tokens = self.tokens()
        self.card(CANONICAL["commit"], "v0.0.1", release_card.APPROVE)
        self.card("f" * 40, CANONICAL["tag"], release_card.APPROVE)
        self.card(CANONICAL["commit"], CANONICAL["tag"], release_card.DECLINE)
        self.card(CANONICAL["commit"], CANONICAL["tag"])
        code, document, err = self.run_with(tokens)
        self.assertEqual((code, document["error"]["code"]), (3, "release_unapproved"), err)
        self.assertFalse(self.store_exists())

    def test_the_owners_approval_of_the_leads_card_lets_the_run_proceed(self):
        self.reaches_done()
        self.card(CANONICAL["commit"], CANONICAL["tag"], release_card.APPROVE)
        code, result, err = self.run_with(self.tokens())
        self.assertEqual((code, result["state"], result["next"]), (0, "succeeded", "done"), err)

    def test_only_the_host_consoles_store_decides(self):
        self.reaches_done()
        tokens = self.tokens()
        caller = self.home / ".agents/state/console/events.sqlite3"
        self.card(CANONICAL["commit"], CANONICAL["tag"], release_card.APPROVE, store=caller)
        self.card("f" * 40, "v0.0.1", store=self.host_store)
        code, document, err = self.run_with(tokens)
        self.assertEqual((code, document["error"]["code"]), (3, "release_unapproved"), err)
        self.card(CANONICAL["commit"], CANONICAL["tag"], release_card.APPROVE)
        caller.unlink()
        self.card(CANONICAL["commit"], CANONICAL["tag"], release_card.DECLINE, store=caller)
        code, result, err = self.run_with(tokens)
        self.assertEqual((code, result["state"]), (0, "succeeded"), err)

    def parked(self):
        """Run an approved release until it parks; returns its status release member."""
        self.card(CANONICAL["commit"], CANONICAL["tag"], release_card.APPROVE)
        self.world.invoke_ready(guard_exit=1)
        self.world.not_found("gh", ROWS["tag.ref"]["argv"][1:])
        self.world.not_found("gh", ROWS["release.view"]["argv"][1:])
        code, result, err = self.run_with(self.tokens())
        self.assertEqual((code, result["next"]), (0, "attention"), err)
        return self.status()

    def status(self):
        code, document, err = self.run_release("transaction", "status")
        self.assertEqual(code, 0, err)
        release = document["release"]
        return release["state"], [(a["name"], a["status"]) for a in release["actions"]]

    def resume(self):
        code, resume, err = self.run_release("transaction", "preview")
        self.assertEqual(code, 0, err)
        confirms = [part for c in resume["confirmations"] for part in ("--confirm", c["token"])]
        return self.run_in_process("transaction", "run", *confirms, cwd=self.root)

    def test_a_parked_release_resumes_only_while_the_console_approves_its_candidate(self):
        parked = self.parked()
        self.host_store.unlink()
        code, document, err = self.resume()
        self.assertEqual((code, document["error"]["code"]), (3, "approval_unreadable"), err)
        self.assertEqual(self.status(), parked)
        self.card(CANONICAL["commit"], CANONICAL["tag"], release_card.DECLINE)
        code, document, err = self.resume()
        self.assertEqual((code, document["error"]["code"]), (3, "release_unapproved"), err)
        self.assertEqual(self.status(), parked)
        self.card(CANONICAL["commit"], CANONICAL["tag"], release_card.APPROVE)
        code, result, err = self.resume()
        self.assertEqual((code, result["next"]), (0, "attention"), err)
        self.assertNotIn("error", result)

    def test_a_missing_passwd_entry_breaks_only_the_run(self):
        tokens = self.tokens()
        self.card(CANONICAL["commit"], CANONICAL["tag"], release_card.APPROVE)

        def main(*args):
            out = io.StringIO()
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.dict(os.environ, {"HOME": str(self.home)}))
                stack.enter_context(mock.patch.object(
                    release_card.pwd, "getpwuid", side_effect=KeyError("uid not found")))
                stack.enter_context(contextlib.chdir(self.root))
                stack.enter_context(contextlib.redirect_stdout(out))
                code = release.main([*args, "--repo-root", str(self.root)])
            return code, json.loads(out.getvalue())

        code, document = main("transaction", "status")
        self.assertEqual(code, 0, document)
        code, document = main("transaction", "abandon")
        self.assertNotEqual(document.get("error", {}).get("code"), "approval_unreadable", document)
        confirms = [part for token in tokens for part in ("--confirm", token)]
        code, document = main("transaction", "run", *self.candidate(), *confirms)
        self.assertEqual((code, document["error"]["code"]), (3, "approval_unreadable"), document)
        self.assertIn("uid not found", document["error"]["detail"])
        self.assertNotIn("\n", document["error"]["detail"])
        self.assertFalse(self.store_exists())


class ParserCommandTest(ReleaseCommandCase):
    """Options are never abbreviated, so an abbreviation cannot reach a dispose or a run."""

    def raw(self, *args):
        env = dict(os.environ, PYTHONPATH=str(PYTHON), HOME=str(self.home))
        result = subprocess.run([sys.executable, "-m", "agent_tools.release.release", *args,
                                 "--repo-root", str(self.root)],
                                capture_output=True, text=True, env=env, timeout=120)
        return result.returncode, result.stdout, result.stderr

    def test_an_abbreviated_option_is_refused_before_anything_runs(self):
        for args in (("transaction", "run", "--disp", "no_recovery_path", "--reference", "x",
                      "--confirm", "tok"),
                     ("transaction", "preview", "--disp", "no_recovery_path", "--reference", "x"),
                     ("transaction", "run", "--commi", "a" * 40, "--version", "v1.2.0",
                      "--confirm", "tok")):
            with self.subTest(args=args):
                code, out, err = self.raw(*args)
                self.assertEqual((code, out), (2, ""), err)
                self.assertIn("unrecognized arguments", err)
        self.assertFalse((self.root / ".git/agent-release").exists())


class ReadOnlyParserTest(unittest.TestCase):
    def parse(self, *args):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as caught:
            release.build_parser().parse_args(list(args))
        return caught.exception.code, stderr.getvalue()

    def test_read_only_belongs_to_preview_and_excludes_dispose(self):
        parsed = release.build_parser().parse_args(["transaction", "preview", "--read-only"])
        self.assertIs(parsed.read_only, True)
        code, err = self.parse("transaction", "preview", "--read-only", "--dispose",
                               "no_recovery_path")
        self.assertEqual(code, 2)
        self.assertIn("not allowed with argument", err)
        code, _ = self.parse("transaction", "run", "--read-only")
        self.assertEqual(code, 2)


class LegacyCommandTest(TransactionCommandTest):
    """Cutover refuses while a legacy release is in flight (#128 AC6)."""

    def legacy(self, text):
        path = self.root / ".superpowers/workflows/ship-release/state.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_in_flight_and_unreadable_refuse_and_touch_nothing(self):
        in_flight = json.dumps({"headSha": "1" * 40, "pr": 7, "prUrl": "u", "mergeSha": None,
                                "tag": None, "releaseUrl": None, "deployState": "pending"})
        for text in (in_flight, "not json"):
            with self.subTest(text=text[:10]):
                path = self.legacy(text)
                for argv, cwd in ((["preview", *self.candidate()], None),
                                  (["run", *self.candidate()], self.root)):
                    code, document, err = self.run_release("transaction", *argv, cwd=cwd)
                    self.assertEqual((code, document["error"]["code"]),
                                     (3, "legacy_release_in_flight"), err)
                self.assertEqual(path.read_text(encoding="utf-8"), text)
                code, status, _ = self.run_release("transaction", "status")
                self.assertEqual(code, 0)
                self.assertIn(status["legacy"]["class"], ("in_flight", "unreadable"))
        self.assertFalse(self.store_exists())



class HostLocalInspectTest(ReleaseCommandCase):
    """Issue 547 AC1: the Argus-shaped profile reports in full through `profile inspect`."""

    def test_the_argus_shaped_profile_is_admissible(self):
        fixtures = REPO / "tests/fixtures/release"
        contract = self.contract()
        contract["release"] = {"profiles": {
            "argus": json.loads((fixtures / "argus-shaped-profile.json").read_text("utf-8")),
            "forge-target": json.loads((fixtures / "publication-free-profile.json")
                                       .read_text("utf-8"))}}
        contract.pop("production", None)
        self.write_contract(contract)
        code, report, err = self.run_release("profile", "inspect", "argus")
        self.assertEqual(code, 0, err)
        self.assertTrue(report["profile"]["admissible"])
        self.assertEqual(report["conformance"]["findings"], [])
        graphs = report["graphs"]
        self.assertEqual(([n["id"] for n in graphs["publication"]],
                          [n["id"] for n in graphs["activation"]]), (["notifier"], ["daemon"]))
        self.assertEqual(graphs["handoffs"], [
            {"from": "publication", "to": "activation", "receipt": "publication_receipt"}])
        self.assertEqual([(o["id"], o["predicate"]) for o in graphs["proof"]], [
            ("derived:published_artifact_identity:notifier", "publication_visible"),
            ("derived:running_subject_identity:daemon", "running_subject_identity"),
            ("daemon-live", "agent_running")])
        self.assertEqual(report["bindings"]["adapters"]["bundle"]["adapter"], "codesigned-artifact")
        self.assertEqual(report["conformance"]["adapters"]["launchd"]["modes"],
                         {"activate": "supported"})


class TwoBranchCommandTest(ReleaseCommandCase):
    """Issue 554 row 11: the command prints the merge observation's refusal in its document."""

    def setUp(self):
        super().setUp()
        contract = self.contract()
        contract["bindings"]["vcs"]["integration_branch"] = "dev"
        contract["release"]["profiles"] = {"github-release": support.merge_profile()}
        self.write_contract(contract)
        self.world = ForgeWorld(self)
        self.world.verification_ready(integration="dev")
        notes = tempfile.TemporaryDirectory()
        self.addCleanup(notes.cleanup)
        self.notes = Path(notes.name) / "notes.md"
        self.notes.write_text("notes body\n", encoding="utf-8")
        self.card(CANONICAL["commit"], CANONICAL["tag"], release_card.APPROVE)

    def test_preview_refuses_a_missing_release_pr(self):
        self.world.merge_observation_ready(prs=[])
        code, document, err = self.run_release(
            "transaction", "preview", "--commit", CANONICAL["commit"], "--version", CANONICAL["tag"],
            "--title", CANONICAL["title"], "--notes-file", str(self.notes))
        self.assertEqual((code, document["runnable"], document["refusal"]["code"]),
                         (3, False, "release_pr_missing"), err)
        self.assertEqual([a["name"] for a in document["actions"]][:3], ["merge", "tag", "github-release"])
        self.assertEqual(document["confirmations"], [])  # issue 845: none while not runnable
        self.assertIsNone(document["verification"])
        self.assertFalse((self.root / ".git/agent-release").exists())

    def test_a_lock_lost_after_the_preview_prints_the_refusal_and_creates_nothing(self):
        """Issue 875: the lock was gone, so `run` took it and refuses instead of merging."""
        self.world.merge_observation_ready()
        self.world.land_lock_ready(lock=None)
        candidate = ["--commit", CANONICAL["commit"], "--version", CANONICAL["tag"],
                     "--title", CANONICAL["title"], "--notes-file", str(self.notes)]
        code, document, err = self.run_release("transaction", "preview", *candidate)
        self.assertEqual(code, 0, err)
        self.assertEqual(document["lock"]["verdict"], "acquired")
        self.world.set_ref(forge_world.LAND_LOCK.format(branch="dev"), None)
        confirms = [part for entry in document["confirmations"] for part in ("--confirm", entry["token"])]
        code, result, err = self.run_in_process("transaction", "run", *candidate, *confirms,
                                                cwd=self.root)
        self.assertEqual((code, result["error"]["code"], result["error"]["repair_id"]),
                         (3, "land_lock_lost", None), err)
        self.assertIn("preview again", result["error"]["detail"])
        self.assertFalse((self.root / ".git/agent-release").exists())

    def test_an_unapproved_candidate_is_refused_before_the_land_lock_is_taken(self):
        self.world.merge_observation_ready()
        self.world.land_lock_ready(lock=None)
        candidate = ["--commit", CANONICAL["commit"], "--version", CANONICAL["tag"],
                     "--title", CANONICAL["title"], "--notes-file", str(self.notes)]
        code, document, err = self.run_release("transaction", "preview", *candidate)
        self.assertEqual(code, 0, err)
        self.world.set_ref(forge_world.LAND_LOCK.format(branch="dev"), None)
        self.host_store.unlink()
        self.card(CANONICAL["commit"], CANONICAL["tag"], release_card.DECLINE)
        confirms = [part for entry in document["confirmations"]
                    for part in ("--confirm", entry["token"])]
        before = len(self.world.calls())
        code, result, err = self.run_in_process("transaction", "run", *candidate, *confirms,
                                                cwd=self.root)
        self.assertEqual((code, result["error"]["code"]), (3, "release_unapproved"), err)
        self.assertFalse([call for call in self.world.calls()[before:] if "-X" in call["argv"]])
        self.assertFalse((self.root / ".git/agent-release").exists())

    def test_a_finished_release_prints_its_sync_and_a_rerun_prints_it_again(self):
        """Issue 845: `run` reports the sync, and a bare `run` on the finished release re-reads it."""
        self.world.canonical()
        self.world.respond_json("gh", ROWS["tag.object"]["argv"][1:],
                                {"object": {"type": "commit", "sha": CANONICAL["merge_commit"]}})
        self.world.verification_ready(integration="dev")
        self.world.merge_observation_ready()
        self.world.sync_ready(branch_tip=CANONICAL["merge_commit"], prs=[forge_world.sync_pull()])
        self.world.land_lock_ready()
        candidate = ["--commit", CANONICAL["commit"], "--version", CANONICAL["tag"],
                     "--title", CANONICAL["title"], "--notes-file", str(self.notes)]
        code, document, err = self.run_release("transaction", "preview", *candidate)
        self.assertEqual(code, 0, err)
        confirms = [part for entry in document["confirmations"] for part in ("--confirm", entry["token"])]
        code, result, err = self.run_in_process("transaction", "run", *candidate, *confirms,
                                                cwd=self.root)
        self.assertEqual((code, result["state"], result["next"]), (0, "succeeded", "done"), err)
        sync = {"status": "done", "branch": forge_world.SYNC["branch"], "pr": forge_world.SYNC["pr"],
                "url": forge_world.SYNC_URL, "reason": None, "manual": []}
        self.assertEqual(result["sync"], sync)
        self.assertEqual(result["lock"], {"verdict": "released", "lock_sha": None, "detail": None})
        code, rerun, err = self.run_in_process("transaction", "run", cwd=self.root)
        self.assertEqual((code, rerun["state"], rerun["next"], rerun["sync"], rerun["lock"]),
                         (0, "succeeded", "done", sync, None), err)
        self.assertEqual(rerun["transaction_id"], result["transaction_id"])
        self.assertFalse(any(c["argv"][:2] in (["pr", "create"], ["push", "origin"])
                             for c in self.world.calls()))


if __name__ == "__main__":
    unittest.main()
