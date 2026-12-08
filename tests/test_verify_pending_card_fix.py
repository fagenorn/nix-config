"""File a fix on a failed or expired held check's card files one linked fix issue per held block version (#2290).

Runner passes over a held issue against ForgeWorld; the card and its fix line are read back by the console's own inbox
reader.
Run: just agent-workflow-tests
"""
import json
from unittest import mock

from agent_tools.claims import forge_markers as fm
from agent_tools.console import sprint
from agent_tools.system import forge_api
from agent_tools.verification import verify_card, verify_card_flow, verify_run as vr

from .test_verify_pending import ISSUE, SLUG, check
from .test_verify_pending_failure_card import FailureCardBase
from .test_verify_pending_owner import post_end

TIER = "integration"  # its cases run PassBase passes against ForgeWorld and spawn real children

HELD = ["api", f"repos/{SLUG}/issues/{ISSUE}"]
BLOCKERS = ["api", "--paginate", "--slurp", f"repos/{SLUG}/issues/{ISSUE}/dependencies/blocked_by?per_page=100"]
FIX_READ = ["api", f"repos/{SLUG}/issues/500"]
LINK = ["api", "--method", "POST", f"repos/{SLUG}/issues/{ISSUE}/dependencies/blocked_by", "-F", "issue_id=9001"]
TITLE = "Fix a failed check of #7: Faster boot"
LINE = f"Fix filed as #500: {TITLE}."
OPEN_SPRINT = {"number": 3, "state": "open"}


class FixTest(FailureCardBase):
    def setUp(self):
        super().setUp()
        self.world.respond("gh", ["api", "-X", "POST", f"repos/{SLUG}/labels", "-f", "name=verification-fix",
                                  "-f", "color=1D76DB"])

    def card_after_failure(self):
        """A failing `check-bad` held, counted on its third pass, and the card that pass posts."""
        self.hold(check(run={"command": "check-bad"}))
        self.earlier_fails()
        self.run_pass()
        card, = self.prompts("verify-failure")
        return card

    def serve(self, milestone=OPEN_SPRINT, blockers=((),), link_exit=0):
        """The tracker's answers a fix needs: the held issue, its blockers, the fix it reads and the link."""
        self.world.respond_json("gh", HELD, {"number": ISSUE, "state": "open", "title": "Faster boot",
                                             "milestone": milestone})
        self.world.respond_json("gh", BLOCKERS, [list(page) for page in blockers])
        self.world.respond_json("gh", FIX_READ, {"number": 500, "id": 9001})
        self.world.respond("gh", LINK, exit=link_exit, stderr="gh: Server Error (HTTP 500)" if link_exit else "")

    def created(self):
        return self.world.issue()["created"]

    def links(self):
        return [argv for argv in self.world.argvs("gh") if argv == LINK]

    def filed(self):
        return self.markers("verify-fix-filed")

    def test_fix_files_one_issue_under_the_open_sprint_linked_to_the_held_one_and_the_card_names_it(self):
        card = self.card_after_failure()
        self.serve()
        self.tick(card.comment_id, "File a fix")
        stored = next(c["body"] for c in self.world.stored() if c["id"] == card.comment_id)
        self.run_pass()
        fix, = self.created()
        self.assertEqual((fix["number"], fix["labels"], fix["milestone"], fix["title"]), (500, ["verification-fix"], 3, TITLE))
        tag = fm.parse({"id": 500, "body": fix["body"], "updated_at": fix["updated_at"]})
        self.assertEqual((tag.kind, tag.fields), ("verify-fix-of", {"issue": str(ISSUE), "block": card.fields["block"]}))
        self.assertIn("verify-bad ran", fix["body"])
        self.assertEqual(len(self.links()), 1)
        filed, = self.filed()
        self.assertEqual((filed.fields["fix"], filed.fields["block"]), ("500", card.fields["block"]))
        self.assertEqual(filed.body.split("\n")[1], LINE)
        self.assertEqual([p.comment_id for p in self.live_prompts()], [card.comment_id])
        self.assertEqual(next(c["body"] for c in self.world.stored() if c["id"] == card.comment_id), stored)
        item, = self.inbox_items()
        self.assertTrue(item["detail"].endswith(LINE))
        self.assertEqual(item["answers"], ["rerun", "accept"])

    def test_a_fixed_period_card_files_its_fix_and_then_offers_only_accept(self):
        script = self.world.checkout / "scripts" / "fixed.sh"
        script.write_bytes(b"#!/bin/sh\n# verify-period: fixed\nexit 1\n")
        script.chmod(0o755)
        self.hold(check(run={"script": "scripts/fixed.sh"}))
        self.earlier_fails()
        self.run_pass()
        card, = self.prompts("verify-failure")
        self.serve()
        self.tick(card.comment_id, "File a fix")
        self.run_pass()
        self.assertEqual((len(self.created()), len(self.links()), len(self.filed())), (1, 1, 1))
        self.assertEqual(self.world.issue()["state"], "open")
        item, = self.inbox_items()
        self.assertEqual(item["answers"], ["accept"])
        self.assertTrue(item["detail"].endswith(LINE))

    def test_a_closed_sprint_or_none_files_the_fix_under_no_milestone(self):
        for milestone in ({"number": 3, "state": "closed"}, None):
            with self.subTest(milestone=milestone):
                self.setUp()
                card = self.card_after_failure()
                self.serve(milestone)
                self.tick(card.comment_id, "File a fix")
                self.run_pass()
                fix, = self.created()
                self.assertIsNone(fix["milestone"])
                self.assertEqual(len(self.links()), 1)

    def test_a_fix_asked_while_the_last_failed_check_passes_is_filed_before_the_issue_closes(self):
        card = self.card_after_failure()
        self.serve()
        self.world.respond("verify-bad", [], exit=0)  # the recheck of the only failed check now passes
        real = verify_card_flow.answer_card

        def answer_then_tick(run):
            real(run)  # the runner has read the card's answers: no fix is asked yet
            self.tick(card.comment_id, "File a fix")

        with mock.patch.object(verify_card_flow, "answer_card", answer_then_tick):
            self.run_pass()
        self.assertEqual(self.world.issue()["state"], "open")
        self.assertEqual(self.markers("verify-closed"), [])
        self.assertEqual([p.comment_id for p in self.live_prompts()], [card.comment_id])
        self.run_pass()
        fix, = self.created()
        self.assertEqual(fix["title"], TITLE)  # the card was about a failure, whatever the check says now
        self.assertEqual(len(self.filed()), 1)
        self.assertEqual(self.world.issue()["state"], "closed")
        self.assertEqual(self.live_prompts(), [])

    def test_a_second_pass_files_no_second_fix_and_links_once(self):
        card = self.card_after_failure()
        self.serve()
        self.tick(card.comment_id, "File a fix")
        for _ in range(3):
            self.run_pass()
        self.assertEqual(len(self.created()), 1)
        self.assertEqual(len(self.links()), 1)
        self.assertEqual(len(self.filed()), 1)

    def test_a_link_on_a_later_page_is_not_added_again(self):
        card = self.card_after_failure()
        self.serve(blockers=([{"id": 1, "number": 12}], [{"id": 9001, "number": 500}]))
        self.tick(card.comment_id, "File a fix")
        self.run_pass()
        self.assertEqual(self.links(), [])
        self.assertEqual(len(self.filed()), 1)

    def test_another_repositorys_issue_of_the_same_number_is_not_the_link(self):
        card = self.card_after_failure()
        self.serve(blockers=([{"id": 4242, "number": 500, "repository_url": "https://api.github.com/repos/other/repo"}],))
        self.tick(card.comment_id, "File a fix")
        self.run_pass()
        self.assertEqual(len(self.links()), 1)
        self.assertEqual(len(self.filed()), 1)

    def test_two_overlapping_runs_file_one_fix(self):
        card = self.card_after_failure()
        self.serve()
        self.tick(card.comment_id, "File a fix")
        path = self.world.state / "store.json"
        store = json.loads(path.read_text("utf-8"))
        store["schedule"] = ["post:agent:verify-run", "post:agent:verify-run", "list", "list"]
        store["cursor"] = 0
        path.write_text(json.dumps(store), encoding="utf-8")
        node, = vr.list_held(SLUG)
        self.race(node, "mbp", "mbp")
        self.assertEqual(len(self.created()), 1)
        self.assertEqual(len(self.filed()), 1)
        self.assertEqual(self.leases(), [])

    def test_the_card_names_the_fix_only_after_the_link_stands(self):
        card = self.card_after_failure()
        self.serve(link_exit=1)
        self.tick(card.comment_id, "File a fix")
        self.assertEqual(self.run_pass()[-1]["reason"], "forge_error")
        self.assertEqual(len(self.created()), 1)
        self.assertEqual(self.filed(), [])
        item, = self.inbox_items()
        self.assertFalse(item["detail"].endswith(LINE))
        self.assertIn("fix", item["answers"])
        self.serve()
        self.run_pass()
        self.assertEqual(len(self.created()), 1)
        self.assertEqual(len(self.filed()), 1)
        self.assertEqual(len(self.links()), 2)

    def test_an_answer_written_while_the_fix_is_filed_stands(self):
        card = self.card_after_failure()
        self.serve()
        self.tick(card.comment_id, "File a fix")
        real = forge_api.add_blocked_by

        def link_then_answer(*args):
            real(*args)
            self.tick(card.comment_id, "Run it again")
        with mock.patch.object(forge_api, "add_blocked_by", side_effect=link_then_answer):
            self.run_pass()
        body = next(c["body"] for c in self.world.stored() if c["id"] == card.comment_id)
        self.assertTrue(verify_card.ticked(body, "File a fix"))
        self.assertTrue(verify_card.ticked(body, "Run it again"))
        patches = [a for a in self.world.argvs("gh") if a[:3] == ["api", "-X", "PATCH"]
                   and a[3] == f"repos/{SLUG}/issues/comments/{card.comment_id}"]
        self.assertEqual(len(patches), 2)
        self.run_pass()
        rerun, = [m for m in self.markers("verify-result") if m.fields["state"] == "rerun"]
        self.assertEqual(rerun.fields["owner"], str(card.comment_id))

    def test_after_a_fix_the_card_still_takes_run_again(self):
        card = self.card_after_failure()
        self.serve()
        self.tick(card.comment_id, "File a fix")
        self.run_pass()
        self.tick(card.comment_id, "Run it again")
        self.run_pass()
        self.assertEqual(self.results()[:2], ["fail", "rerun"])
        self.assertIn(post_end(card.comment_id, "answered"), self.world.argvs("gh"))

    def test_the_fix_title_and_line_use_plain_words(self):
        for states in (["fail"], ["fail", "fail"], ["expired"], ["expired", "expired"], ["fail", "expired"]):
            with self.subTest(states=states):
                title = verify_card.fix_title(7, "Faster boot", states)
                self.assertEqual(sprint.words_found(title), [])
                self.assertEqual(sprint.words_found(verify_card.fix_line(500, title)), [])
        self.assertEqual(verify_card.fix_title(7, "Faster boot", ["fail"]), TITLE)
        self.assertEqual(verify_card.fix_title(7, "T", ["fail", "fail"]), "Fix 2 failed checks of #7: T")
        self.assertEqual(verify_card.fix_title(7, "T", ["expired"]), "Fix a check that ran out of time of #7: T")
        self.assertEqual(verify_card.fix_title(7, "T", ["expired", "expired"]), "Fix 2 checks that ran out of time of #7: T")
        self.assertEqual(verify_card.fix_title(7, "T", ["fail", "expired"]), "Fix 2 checks that failed or ran out of time of #7: T")
