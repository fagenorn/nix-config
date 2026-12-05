"""The hold-reason lint of look-lint (issue 2272): an after-merge `human` or `evidence` criterion needs a reason."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery import look_lint

TIER = "fast"

HEAD = "## Acceptance criteria\n\n"
DEMO = "the lead confirms on eleven-m5 that the page shows X"
ACCEPTED = {
    "production": "- [ ] [human] the owner confirms on production that the page shows X — measured: the owner, on production",
    "money": "- [ ] [evidence] the monthly bill stays flat after the change — measured: the invoice, command: lint",
    "customer": "- [ ] [human] the customer who reported the fault confirms it is gone — measured: the customer, by reply",
    "threshold": "- [ ] [evidence] the p95 latency is under 300 ms after a deploy — measured: the metric, command: lint",
    "count of changes": "- [ ] [evidence] every run passes over the next 20 changes — measured: the runner, command: lint",
    "count with a negation": "- [ ] [evidence] no failures over the next 10 changes — measured: command: lint",
    "literal money": "- [ ] [human] the transfer moves real money to the account — measured: the owner, on the bank page",
    "currency amount": "- [ ] [evidence] the refund is under $5 — measured: the ledger, command: lint",
}
REFUSED = {
    "demo": f"- [ ] [human] {DEMO} — measured: the lead, on eleven-m5",
    "internal tooling": "- [ ] [human] the owner confirms the console looks right — measured: the owner",
    "host setting": "- [ ] [evidence] the host has the new setting — measured: the setting is present, command: lint",
    "shell variable": "- [ ] [evidence] the host has the new setting — measured: the file exists, command: `test -d $HOME/.config`",
}


def lint(line):
    path = Path(tempfile.mkdtemp()) / "body.md"
    path.write_text(HEAD + line + "\n", encoding="utf-8")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = look_lint.main(["--body-file", str(path)])
    return code, json.loads(out.getvalue())


class HoldReasonLintTest(unittest.TestCase):
    def test_four_accepted_and_three_refused_shapes(self):
        for name, line in ACCEPTED.items():
            with self.subTest(accepted=name):
                code, out = lint(line)
                self.assertEqual((code, out["verdict"], out["refused"]), (0, "ok", []))
        for name, line in REFUSED.items():
            with self.subTest(refused=name):
                code, out = lint(line)
                self.assertEqual((code, out["verdict"]), (1, "refused"))
                self.assertEqual(len(out["refused"]), 1)
                found = out["refused"][0]
                self.assertEqual((found["line"], found["text"], found["reason"]),
                                 (3, line.split("] ", 2)[2], "no_hold_reason"))
                for reason in ("production, money or a customer", "a number with a threshold"):
                    self.assertIn(reason, found["detail"])
        self.assertIn(DEMO, lint(REFUSED["demo"])[1]["refused"][0]["text"])

    def test_evidence_without_a_gathering_command_is_refused(self):
        bare = "- [ ] [evidence] the p95 latency is under 300 ms after a deploy — measured: the metric"
        code, out = lint(bare)
        self.assertEqual((code, out["verdict"]), (1, "refused"))
        self.assertEqual([(found["line"], found["reason"]) for found in out["refused"]], [(3, "no_gathering_command")])
        self.assertIn("named command", out["refused"][0]["detail"])
        for command in ("lint", "`just lint --all`"):
            with self.subTest(command=command):
                code, out = lint(bare + f", command: {command}")
                self.assertEqual((code, out["verdict"], out["refused"]), (0, "ok", []))
        both = "- [ ] [evidence] the host has the new setting — measured: the setting is present"
        code, out = lint(both)
        self.assertEqual(sorted(found["reason"] for found in out["refused"]), ["no_gathering_command", "no_hold_reason"])
        human = "- [ ] [human] the customer confirms the fault is gone — measured: the customer, by reply"
        self.assertEqual(lint(human)[0], 0)


if __name__ == "__main__":
    unittest.main()
