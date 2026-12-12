"""`sprint problem` reports a problem as one counted key, never a card (#2489, ADR-console-135).

Run: just agent-workflow-tests
"""
import json

from agent_tools.console import problems

from . import console_test_support as support
from .test_console_answer import view_of
from .test_console_sprint_command import run_sprint
from .test_console_writes import Case
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)

TIER = "integration"  # every call runs the `sprint` command as a child process against a live fixture console

WHAT = "gh token expired"


class SprintProblemTest(Case):
    def open(self):
        support.write_registry(self.registry, support.entries(2))
        return self.start()

    def secret_file(self, sid):
        return self.store.parent / "sprint-secrets" / sid

    def problem(self, svc, sid, *flags):
        return run_sprint("problem", "--sprint", sid, "--secret-file", self.secret_file(sid),
                          "--port", str(svc.address[1]), *flags)

    def report(self, svc, sid, kind="credential", what=WHAT, evidence="gh auth status: 401"):
        return self.problem(svc, sid, "--kind", kind, "--what", what, "--evidence", evidence)

    def rows(self, kind):
        return [row for row in support.log_rows(self.store) if row[2] == kind]

    def test_each_report_is_one_event_a_repeat_is_counted_a_closed_key_leaves_and_cards_stay(self):
        svc = self.open()
        sid = svc.state_goal("owner/p01", "make the importer resumable")
        cards = view_of(svc)["inbox"]

        first = self.report(svc, sid, evidence="gh auth status: 401")
        second = self.report(svc, sid, evidence="gh auth status: token expired 12:10")
        rows = self.rows("problem.reported")
        self.assertEqual(len(rows), 2)
        opened = rows[0][0]
        self.assertEqual((first.returncode, first.stdout, first.stderr),
                         (0, f"sprint: problem {opened} reported, count 1\n", ""))
        self.assertEqual((second.returncode, second.stdout, second.stderr),
                         (0, f"sprint: problem {opened} reported, count 2\n", ""))
        self.assertEqual(json.loads(rows[1][4]), {
            "sprint_id": sid, "goal": "make the importer resumable",
            "problem": {"kind": "credential", "what": WHAT,
                        "evidence": "gh auth status: token expired 12:10"}})
        entries = problems.open_entries(svc._problems)
        self.assertEqual([(e.problem_id, e.kind, e.what, e.count, e.evidence, e.sprints)
                          for e in entries],
                         [(opened, "credential", WHAT, 2, "gh auth status: token expired 12:10",
                           frozenset({sid}))])
        self.assertEqual(view_of(svc)["inbox"], cards)

        closed = self.problem(svc, sid, "--closed", str(opened))
        self.assertEqual((closed.returncode, closed.stdout, closed.stderr),
                         (0, f"sprint: problem {opened} closed\n", ""))
        self.assertEqual(len(self.rows("problem.closed")), 1)
        self.assertEqual(problems.open_entries(svc._problems), [])
        again = self.problem(svc, sid, "--closed", str(opened))
        self.assertEqual(again.returncode, 1)
        self.assertEqual(len(self.rows("problem.closed")), 1)

        reopened = self.report(svc, sid)
        new_id = self.rows("problem.reported")[-1][0]
        self.assertNotEqual(new_id, opened)
        self.assertEqual(reopened.stdout, f"sprint: problem {new_id} reported, count 1\n")
        self.assertEqual([(e.problem_id, e.count) for e in problems.open_entries(svc._problems)],
                         [(new_id, 1)])

        before = len(support.log_rows(self.store))
        weather = self.report(svc, sid, kind="weather")
        self.assertNotEqual(weather.returncode, 0)
        self.assertEqual(len(support.log_rows(self.store)), before)
        self.assertEqual(view_of(svc)["inbox"], cards)
