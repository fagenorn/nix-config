"""The shape of `look.json` and `deliver.json` read as data: how land hands a head back to the look, the look's stops and
stages, its bounds and answer routes, and the mapping of every look stop to the deliver stop of the same name."""

from __future__ import annotations

import json
import unittest

from tests.engine_procedure_copies import PROCEDURES

TIER = "fast"  # reads the shipped procedure files and runs no engine


# the steps ADR-delivery-056 deleted from the look with its check wait:
# the gate, the required read and what only they reached
DELETED = ("gate", "required", "stalled", "unsettled", "pending", "red", "stale", "ci-fix", "ci-fixed", "ci-review")


def procedure(name: str) -> dict:
    return json.loads((PROCEDURES / f"{name}.json").read_text("utf-8"))


def steps_of(name: str) -> dict[str, dict]:
    return {step["id"]: step for step in procedure(name)["steps"]}


class LookShapeTest(unittest.TestCase):
    def test_land_hands_a_head_needing_a_look_to_awaiting_look(self):
        attempt, land = procedure("land-attempt"), procedure("land")
        recheck = steps_of("land-attempt")["recheck"]
        self.assertEqual((recheck["on"]["look"], recheck["on"]["look-refused"]), ("awaiting-look", "land"))
        self.assertEqual(recheck["in"], ["run.repo", "prepare.integration_branch", "expect.head", "run.holder",
                                         "run.issue", "opened.pr"])
        self.assertEqual(attempt["stops"]["awaiting-look"], {"need": "owner-look", "reenter": "renew"})
        self.assertEqual(steps_of("land")["release"]["on"]["awaiting-look"], "awaiting-look")
        self.assertEqual(steps_of("land")["attempt"]["on"]["awaiting-look"], "release")
        self.assertEqual(land["stops"]["awaiting-look"], {"need": "owner-look", "reenter": "attempt"})
        deliver = steps_of("deliver")
        # a head land hands back is looked at again by the look run, which verifies it and syncs it with no check wait
        # before it stops at awaiting-look, so the owner is never asked about it from land
        self.assertEqual(deliver["landing"]["on"]["awaiting-look"], "looking")
        self.assertEqual((deliver["looking"]["max_visits"], deliver["landing"]["max_visits"]), (3, 3))
        # a spent bound asks the owner about the head: its stop re-enters the look, and a continue rewinds the
        # visit counts, so a base move after an approval never leaves the owner at a stop that cannot merge
        self.assertEqual((deliver["looking"]["on"]["exhausted"], deliver["landing"]["on"]["exhausted"]),
                         ("awaiting-look", "awaiting-look"))
        self.assertEqual(deliver["looking"]["on"]["awaiting-look"], "awaiting-look")
        self.assertEqual(deliver["look-gate"]["on"], {"marked": "looking", "unmarked": "land-gate", "exhausted": "awaiting-look"})
        self.assertNotIn("look-not-on-engine", procedure("deliver")["stops"])

    def test_the_look_stops_and_stages_are_the_programs(self):
        look = procedure("look")
        for step in look["steps"]:
            with self.subTest(step=step["id"]):
                self.assertEqual(step["stage"], "awaiting look")
        self.assertEqual(look["stops"]["awaiting-look"], {"need": "owner-look", "reenter": "look-answered"})
        self.assertEqual(look["stops"]["claim"]["need"], "retry")
        # the look waits on no checks (ADR-delivery-056): it declares no checks stop and its caller routes none
        self.assertEqual([name for name in look["stops"] if name.startswith("checks")], [])
        self.assertEqual([name for name in steps_of("deliver")["looking"]["on"] if name.startswith("checks")], [])
        self.assertEqual(procedure("deliver")["stops"]["awaiting-look"],
                         {"need": "owner-look", "reenter": "looking", "pinned": True})
        self.assertEqual(steps_of("deliver")["looking"]["holds"], "run")
        for name in ("look", "look-approve", "look-fix", "look-fix-review", "look-checks", "look-checks-fix",
                     "look-checks-fix-review"):
            self.assertEqual(procedure("deliver")["stops"][name], {"need": "owner-decision", "reenter": "looking"})
        self.assertEqual(procedure("deliver")["stops"]["look-checks-pending"],
                         {"need": "retry", "reenter": "looking"})

    def test_only_the_two_owner_answer_fix_checks_are_told_the_integration_branch(self):
        """A clean sync with main is graded `committed` only for an owner answer's fix (issue 2745): merge-fixed,
        owner-fixed and the landing's red-check fix answer review findings or a red check and keep the one-commit rule."""
        told, fixed = [], []
        for path in sorted(PROCEDURES.glob("*.json")):
            for step in json.loads(path.read_text("utf-8")).get("steps", []):
                if step.get("command") == "landing" and step.get("subcommand") == "fixed":
                    fixed.append((path.stem, step["id"]))
                    if "answer-placed.integration_branch" in step["in"]:
                        told.append((path.stem, step["id"]))
        self.assertEqual(told, [("land-answer", "answer-fixed"), ("look", "answer-fixed")])
        self.assertIn(("look", "owner-fixed"), fixed)  # the scan reaches the fixed steps it must leave alone

    def test_the_look_bounds_and_answer_routes_are_the_programs(self):
        steps = steps_of("look")
        for name in ("owner-fix", "owner-fixed", "owner-review", "owner-graded", "answer-fix", "answer-fixed",
                     "answer-review", "answer-graded", "create"):
            self.assertEqual(steps[name]["max_visits"], 1, name)
        gate = {"changes": "renew", "fix": "renew", "wordless": "renew", "unanswered": "renew"}
        self.assertEqual(steps["look-answered"]["on"], {"answer": "answer-placed", **gate})
        self.assertEqual(steps["answer-placed"]["on"], {"placed": "answer-bound", "error": "look", "refused": "look"})
        self.assertEqual(steps["answer-bound"]["on"], {"answer": "answer-fix", **gate})
        self.assertEqual(steps["answer-fix"]["on"], {"done": "answer-fixed", "blocked": "answer-fixed",
                                                     "no-reply": "answer-fixed", "out-of-bounds": "answer-fixed",
                                                     "exhausted": "look-fix"})
        self.assertEqual(steps["answer-fixed"]["on"], {
            "committed": "answer-review", "mechanical": "answer-review", "unchanged": "relooked",
            "silent": "look-fix", "untested": "look-fix", "not-done": "look-fix", "error": "look",
            "refused": "look", "exhausted": "look-fix"})
        self.assertEqual(steps["answer-review"]["on"], {"pass": "answer-graded", "findings": "look-fix-review",
                                                        "no-reply": "look-fix-review",
                                                        "out-of-bounds": "look-fix-review",
                                                        "exhausted": "look-fix-review"})
        self.assertEqual(steps["answer-graded"]["on"], {"clear": "relooked", "findings": "look-fix-review",
                                                        "exhausted": "look-fix-review"})
        self.assertEqual(steps["relooked"]["on"], {"first": "prepare", "open": "prepare", "closed": "look-approve",
                                                   "moved": "head-moved", "error": "look", "refused": "look"})
        self.assertEqual(steps["reasked"]["on"]["answer"], "owner-fix")
        self.assertEqual({key: steps["looked"]["on"][key] for key in ("first", "open", "closed", "moved")},
                         {"first": "prepare", "open": "reread", "closed": "look-approve", "moved": "head-moved"})
        for name, approved in (("reread", "kept"), ("answer", "done")):
            self.assertEqual((steps[name]["on"]["unmarked"], steps[name]["on"]["error"], steps[name]["on"]["approved"]),
                             ("look", "look", approved), name)
        self.assertEqual((steps["kept"]["on"]["clear"], steps["kept"]["on"]["conflicted"]), ("done", "prepare"))
        self.assertEqual(steps["reasked"]["on"]["unanswered"], "standing")
        self.assertEqual((steps["standing"]["on"]["clear"], steps["standing"]["on"]["conflicted"]),
                         ("reshoot-ready", "prepare"))
        # the pull request goes straight to the branch's probe: no check is read before the look (ADR-delivery-056)
        self.assertEqual(steps["opened"]["on"]["open"], "published")
        # the pull request is read at the head the look published, with no wait on checks: a moved head stops the look
        self.assertEqual((steps["published"]["subcommand"], steps["published"].get("wait"), steps["published"]["in"]),
                         ("pr-open", None, ["run.repo", "opened.pr", "expect.head"]))
        self.assertEqual({key: steps["published"]["on"][key] for key in ("pushed", "head-moved", "closed")},
                         {"pushed": "probe", "head-moved": "head-moved", "closed": "look-approve"})
        self.assertEqual(sorted(set(DELETED) & set(steps)), [])
        self.assertIn("looked.worktree_path", steps["owner-fixed"]["in"])
        for name in ("push", "create"):
            self.assertEqual(steps[name]["holds"], "run")
        self.assertEqual(steps["presync"]["max_visits"], 2)
        self.assertEqual((steps["probe"]["on"]["behind"], steps["probe"]["on"]["conflicted"]), ("presync", "presync"))
        # only the answered look's own mergeable reads wait on checks, and none of them is before the look is asked for
        self.assertEqual(sorted(name for name, step in steps.items() if step.get("wait") == "checks"), ["kept", "standing"])

    def test_the_look_shoots_its_pictures_before_it_stops_at_awaiting_look(self):
        look = procedure("look")
        steps = steps_of("look")
        self.assertIn("root_dir", look["inputs"])
        for name, branch, head, matched, kept in (("shoot", "prepare", "expect", "rematch", "keep"),
                                                  ("reshoot", "looked", "looked", "rematched", "rekeep")):
            with self.subTest(step=name):
                self.assertEqual((steps[name]["command"], steps[name]["subcommand"]), ("look-shoot", "shoot"))
                self.assertEqual(steps[name]["in"], ["run.repo_root", f"{branch}.integration_branch",
                                                     f"{head}.head", "run.root_dir", f"{kept}.states"])
                self.assertEqual(steps[name]["on"],
                                 {"shot": matched, "failed": "awaiting-look", "none": "awaiting-look",
                                  "error": "look", "refused": "look", "exhausted": "look"})
        # a look that names no state goes to the owner before either shoot step waits for a build slot
        for name, kept, shoots in (("shoot-ready", "keep", "shoot"), ("reshoot-ready", "rekeep", "reshoot")):
            with self.subTest(step=name):
                self.assertEqual((steps[name]["command"], steps[name]["subcommand"], steps[name].get("heavy"), steps[name]["in"],
                                  steps[name]["on"]),
                                 ("look-shoot", "ready", None, ["run.repo_root", f"{kept}.states"],
                                  {"ready": shoots, "none": "awaiting-look", "error": "look", "refused": "look", "exhausted": "look"}))
                self.assertIs(steps[shoots].get("heavy"), True)
        # a head the land hands back is matched against the approval before it is asked about: the keep steps carry it
        # without a picture, the rematch steps after a shoot match the pictures shot
        pr_head = (("opened.pr", "expect.head"), ("looked.pr", "looked.head"))
        for name, (pr, head), done, needed in (("rekeep", pr_head[1], "kept", "reasked"), ("keep", pr_head[0], "done", "shoot-ready")):
            with self.subTest(step=name):
                self.assertEqual((steps[name]["command"], steps[name]["subcommand"]), ("look-approval", "keep"))
                self.assertEqual(steps[name]["in"], ["run.repo", "run.issue", pr, head])
                self.assertEqual(steps[name]["on"], {"carried": done, "approved": done, "needed": needed,
                                                     "unmarked": "look", "error": "look", "refused": "look"})
        for name, (pr, head), done in (("rematch", pr_head[0], "done"), ("rematched", pr_head[1], "kept")):
            with self.subTest(step=name):
                self.assertEqual((steps[name]["command"], steps[name]["subcommand"]), ("look-approval", "rematch"))
                self.assertEqual(steps[name]["in"], ["run.repo", "run.issue", pr, head, "run.root_dir"])
                self.assertEqual(steps[name]["on"],
                                 {"carried": done, "approved": done, "asked": "awaiting-look", "needed": "awaiting-look",
                                  "moved": "head-moved", "unmarked": "look", "untrusted": "look", "error": "look",
                                  "refused": "look", "exhausted": "look"})
        self.assertEqual(steps["answer"]["on"]["needed"], "keep")
        self.assertEqual(steps["reread"]["on"]["needed"], "rekeep")
        # the stop's look is the stored look of the step that reached it: the shoot when nothing could be matched
        # (`failed`, or `none` for a project with no screenshot command), the rematch otherwise; a look with no state
        # reaches it from the `ready` step, before the shoot, and so with no look at all
        reaching = {(step["id"], outcome) for step in look["steps"] for outcome, target in step["on"].items()
                    if target == "awaiting-look"}
        self.assertEqual(reaching, {(name, outcome) for name in ("shoot", "reshoot") for outcome in ("failed", "none")}
                         | {("shoot-ready", "none"), ("reshoot-ready", "none")}
                         | {(name, outcome) for name in ("rematch", "rematched") for outcome in ("asked", "needed")})

    def test_every_look_stop_maps_to_the_deliver_stop_of_the_same_name(self):
        looking = steps_of("deliver")["looking"]
        deliver_stops = procedure("deliver")["stops"]
        for name in procedure("look")["stops"]:
            with self.subTest(stop=name):
                self.assertEqual(looking["on"][name], name)
                self.assertIn(name, deliver_stops)
        # a run parked at a `look-checks*` stop before ADR-delivery-056 can still be continued:
        # the stop declarations stay
        for name in ("look-checks", "look-checks-fix", "look-checks-fix-review", "look-checks-pending"):
            self.assertIn(name, deliver_stops)


if __name__ == "__main__":
    unittest.main()
