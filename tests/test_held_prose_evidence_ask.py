"""Issue 2183: an `[evidence]` criterion whose command only a person can perform is held as an owner ask and asked.

The close-out hold admits a kind human `ask` check for an evidence criterion whose `command:` part is prose
(`holding.gate`), and one pass of the runner over the held issue posts the `verify-ask` prompt once its trigger
has fired, with the claim ended and no sprint or run state anywhere. `command_clause` reads the shared fixture table
`tests/fixtures/command_clause_cases.json`, which the Workflow program's port reads as well."""
import json
from pathlib import Path

from agent_tools.claims import forge_markers as fm
from agent_tools.claims import forge_owner_action as foa
from agent_tools.claims import issue_body
from agent_tools.delivery import holding

from .test_verify_pending import ISSUE, MERGE, RETIRED, line, stored_comment
from .test_verify_pending_owner import OwnerBase

TIER = "fast"

CASES = Path(__file__).resolve().parent / "fixtures" / "command_clause_cases.json"
PROSE = "a sign-up and a second sign-in with an owner-controlled Google account"
BODY = ("Sign in with Google.\n\n## Acceptance criteria\n\n"
        f"- [ ] [evidence] A new account can sign up and sign in again. measured: a held check; command: {PROSE}\n")
ASK = {"ac": "AC1", "kind": "human", "host": "mbp", "when": {"not_before": "2026-01-01T00:00:00+00:00"},
       "run": {"ask": "Sign up with an owner-controlled Google account, sign out and sign in again."},
       "reason": "credentials"}


class HeldProseEvidenceAskTest(OwnerBase):
    def test_a_prose_evidence_criterion_is_held_as_an_ask_and_asked_in_one_pass_after_its_run_and_sprint_ended(self):
        gate = holding.gate(criteria=holding.criteria(BODY), posted=[], blocks=[], answered=[],
                            written=[{"ac": "AC1", "check": json.dumps(ASK)}], merge=MERGE, issue=ISSUE,
                            declared=list(self.project.bindings["commands"]))
        self.assertEqual((gate["verdict"], gate["block"]["checks"]), ("ready", [ASK]))

        claim = stored_comment(5, fm.render("claim", {"issue": str(ISSUE)}, "Claimed."))
        ended = stored_comment(6, fm.end_body(5, "done"))
        self.hold(*gate["block"]["checks"], extra=[claim, ended])
        self.assertEqual(self.run_pass(), [line(0, "AC1", "pending", "owner_asked")])

        asked, = self.prompts("verify-ask")
        self.assertEqual((asked.fields["check"], asked.fields["block"].split(".")[0]), ("0", "10"))
        self.assertEqual(foa.marker_sentence(asked), "AC1: the owner's answer is needed.")
        self.assertIn(ASK["run"]["ask"], asked.body)
        ends = [m for m in self.markers("end")]
        self.assertEqual([(m.fields["of"], m.fields["reason"]) for m in ends], [("5", "done")])
        files = sorted(str(path.relative_to(self.world.checkout)) for path in self.world.checkout.rglob("*") if path.is_file())
        self.assertEqual(files, ["scripts/check.sh"])  # no sprint or run state is read or written

        for row in json.loads(CASES.read_text(encoding="utf-8")):
            with self.subTest(text=row["text"]):
                found = issue_body.command_clause(row["text"])
                self.assertEqual(None if found is None else (found.command, found.shape),
                                 None if row["command"] is None else (row["command"], row["shape"]))

    def test_a_prose_ask_bound_to_any_host_is_asked_by_the_successor_of_a_retired_host_in_one_pass(self):
        self.hold({**ASK, "host": "any"})
        self.assertEqual(self.run_pass("new-box", retired=RETIRED), [line(0, "AC1", "pending", "owner_asked")])
        asked, = self.prompts("verify-ask")
        self.assertEqual(asked.fields["check"], "0")
