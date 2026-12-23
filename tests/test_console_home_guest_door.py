"""Home's page in Chromium through the guest door (issue 2894, ADR-console-152): the real `page.html` the guest socket of a started
`ConsoleService` serves, every request `http://console.test/` receives answered with the status, headers and body the guest socket gives that
path under the admitting Tailscale headers; `/api/stream` alone is reshaped, into one SSE event of the socket's `/api/state` body.

Run: just test-files tests/test_console_home_guest_door.py
"""
import json
import unittest
from urllib.parse import urlsplit

from agent_tools.console import guest
from agent_tools.console.event_log import MANAGER_STALLED

from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures (#1027)
from .console_browser import LAUNCH_ARGS, chromium_or_skip
from .test_console_controls import CONSOLE_URL, SETTLE
from .test_console_reports import REPORT
from .test_console_guest_service import COLLEAGUE, JSON, PARTS, TAILNET
from .test_console_page import check_item

NO_PROJECT = "carol@example.invalid"  # a listed colleague scoped to no project
FAULT = {"issue": 12, "observed": "saving the settings form drops the billing address", "when": "12:10 UTC today",
         "proven": "a saved form read back from the production database"}
# The controls on screen: every visible button, fold summary and field, by its words.
CONTROLS = """() => {
  const shown = (node) => node.checkVisibility({checkOpacity: true, checkVisibilityCSS: true});
  return Array.from(document.querySelectorAll("button, summary, textarea, input, select, a.activate")).filter(shown)
    .map((node) => (node.textContent || node.placeholder || node.value || "").trim());
}"""
# The words of the buttons in the card Home features (the guest's own held cards stand beside it).
FOCAL_BUTTONS = """() => Array.from(document.querySelectorAll("#home-left .home-focal button")).map((node) => node.textContent.trim())"""
# What the guest page hides from a guest, and the owner's menu items, by the words of their controls.
HIDDEN = {"End the sprint", "Stop and report", "Drop the sprint", "Withdraw", "Withdraw notice", "Delete", "Delete thread", "Spend",
          "Sharing", "Registration", "Host information", "Everything", "Activate", "Retry", "Move to another account"}
ANSWERS = {"Approve", "Ask for changes", "Answer"}
from . import console_test_support as support
from . import test_console_guest_service as guest_service

TIER = "nightly"  # quarantined retired legacy daemon / console browser test

# What is drawn: the body's layout class, the visible elements by selector and the words of the visible text.
DRAWN = """() => {
  const shown = (node) => node.checkVisibility({checkOpacity: true, checkVisibilityCSS: true});
  const drawn = (selector) => Array.from(document.querySelectorAll(selector)).some(shown);
  const words = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node !== null; node = walker.nextNode()) {
    const parent = node.parentElement;
    if (parent.closest("script, style, template") === null && node.textContent.trim() !== "" && shown(parent)) words.push(node.textContent.trim());
  }
  return {
    body: document.body.className,
    home: drawn("#home"),
    focal: Array.from(document.querySelectorAll("#home-left .home-focal")).filter(shown).map((node) => node.dataset.key),
    rows: Array.from(document.querySelectorAll("#home .home-row")).filter(shown).map((row) => ({
      text: row.textContent.trim().replace(/\\s+/g, " "), href: row.getAttribute("href")})),
    desk: ["#statement", "#projects"].filter(drawn),
    words: words.join(" "),
  };
}"""


class GuestDoorHomeTest(guest_service.GuestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        chromium_or_skip(cls("run"))  # raises SkipTest when there is no browser
        from playwright.sync_api import sync_playwright
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = cls.pw.chromium.launch(args=LAUNCH_ARGS)
        cls.addClassCleanup(cls.browser.close)

    def seeded(self):
        """A console with sharing on, the colleague scoped to owner/p01 of two projects, and in each project a sprint with a brief card:
        the colleague's own in owner/p01, the owner's in owner/p00. Returns the colleague's sprint id."""
        self.seed()
        svc = self.start()
        actor = guest.GuestActor(COLLEAGUE, TAILNET, svc._guest_epoch)
        sprint_ids = []
        for project_id, by in (("owner/p01", actor), ("owner/p00", None)):
            sid = svc.state_goal(project_id, f"goal of {project_id}", by=by)
            body = json.dumps({"sprint_id": sid, "secret": self.secret(sid), "brief": PARTS}).encode()
            status, _, answer = support.post_page(svc.address, "/api/brief", JSON, body)
            self.assertEqual(status, 200, answer)
            sprint_ids.append(sid)
        return svc, sprint_ids[0]

    def through_the_socket(self, svc, errors: list, login: str = COLLEAGUE, reshape=None):
        """A page of `http://console.test/` whose every request is answered by the guest socket (as `login`), as it answers; `reshape`,
        when given, is applied to the decoded view of `/api/state` and of the stream's one event."""
        page = self.browser.new_page(viewport={"width": 1440, "height": 900})
        self.addCleanup(page.close)
        page.on("pageerror", lambda err: errors.append(str(err)))

        def answer(route) -> None:
            target = route.request.url.removeprefix(CONSOLE_URL) or "/"
            if urlsplit(target).path == "/api/stream":  # the stream never ends: one event of the socket's own state stands for it
                state = self.guest(svc, "GET", "/api/state", logins=(login,))[2].decode("utf-8")
                if reshape is not None:
                    state = json.dumps(reshape(json.loads(state)))
                route.fulfill(status=200, content_type="text/event-stream", body="event: view\ndata: " + state + "\n\n")
                return
            status, headers, body = self.guest(svc, "GET", target, logins=(login,))
            if reshape is not None and urlsplit(target).path == "/api/state":
                body = json.dumps(reshape(json.loads(body))).encode("utf-8")
            route.fulfill(status=status, headers=headers, body=body)

        page.route(f"{CONSOLE_URL}/**", answer)
        return page

    def test_the_guest_socket_page_draws_home_with_for_you_and_only_the_guests_project_rows(self):
        svc, sid = self.seeded()
        errors = []
        page = self.through_the_socket(svc, errors)
        page.goto(CONSOLE_URL + "/")
        page.evaluate(SETTLE)
        page.evaluate(SETTLE)
        drawn = page.evaluate(DRAWN)
        self.assertEqual(errors, [])
        self.assertIn("layout-home", drawn["body"].split())
        self.assertTrue(drawn["home"])
        self.assertEqual(drawn["focal"], ["brief/" + sid])
        self.assertEqual([row["href"] for row in drawn["rows"]], ["/project/owner%2Fp01"])
        self.assertEqual(len(drawn["rows"]), 1)
        self.assertEqual(drawn["desk"], [])
        self.assertNotIn("waits on the owner", drawn["words"])
        self.assertNotIn("Nothing waits", drawn["words"])
        self.assertNotIn("p00", drawn["words"])

    def test_a_scoped_project_and_its_sprint_draw_through_the_guest_socket_and_another_project_is_refused(self):
        svc, sid = self.seeded()
        errors = []
        page = self.through_the_socket(svc, errors)
        project = """() => ({
          view: document.getElementById("project-view") !== null && document.getElementById("project-view").checkVisibility(),
          home: document.getElementById("home").checkVisibility(),
          names: Array.from(document.querySelectorAll("#project-view .project-name")).map((n) => n.textContent.trim()),
          rows: Array.from(document.querySelectorAll("#project-view .project-row")).map((row) => ({
            title: row.querySelector(".project-row-title").textContent.trim(), href: row.getAttribute("href")})),
          list: Array.from(document.querySelectorAll("#project-view .home-row:not(.project-row)")).map((row) => row.getAttribute("href")),
          text: document.getElementById("project-view").textContent})"""
        title = PARTS["title"]
        for address in ("/project/owner%2Fp01", f"/project/owner%2Fp01?sprint={sid}", "/projects"):
            with self.subTest(address=address):
                response = page.goto(CONSOLE_URL + address)
                self.assertEqual(response.status, 200)
                page.evaluate(SETTLE)
                page.evaluate(SETTLE)
                got = page.evaluate(project)
                self.assertEqual(errors, [])
                self.assertTrue(got["view"])
                self.assertFalse(got["home"])
                self.assertNotIn("p00", got["text"])
                if address == "/projects":
                    self.assertEqual(got["names"], ["All projects"])
                    self.assertEqual(got["list"], ["/project/owner%2Fp01"])
                elif "?" in address:
                    self.assertEqual(got["names"], [title])  # the sprint's title heads its page
                    self.assertEqual(got["rows"], [])
                else:
                    self.assertEqual([row["href"] for row in got["rows"]], [f"/project/owner%2Fp01?sprint={sid}"])
                    self.assertEqual([row["title"] for row in got["rows"]], [title])
        for address in ("/project/owner%2Fp00", f"/project/owner%2Fp00?sprint={sid}"):
            with self.subTest(address=address):
                response = page.goto(CONSOLE_URL + address)
                self.assertEqual(response.status, 403)
                self.assertEqual(response.text(), guest.OWNER_ONLY_TEXT + "\n")
                self.assertEqual(page.evaluate('() => document.getElementById("project-view") === null && document.getElementById("home") === null'), True)
                self.assertEqual(page.evaluate("document.body.innerText.trim()"), guest.OWNER_ONLY_TEXT)

    def test_the_guests_new_layout_draws_no_control_the_guest_page_hides(self):
        self.seed(colleagues={COLLEAGUE: ["owner/p01"], NO_PROJECT: []})
        svc = self.start()
        actor = guest.GuestActor(COLLEAGUE, TAILNET, svc._guest_epoch)
        own = {"Origin": f"http://127.0.0.1:{svc.address[1]}", "X-Console-Token": svc.page_token, **JSON}
        sprints = {}
        for name, by in (("his", actor), ("owners", None)):  # the owner's sprint is of his project, and a manager of it declares a live fault
            sid = svc.state_goal("owner/p01", f"{name} goal", by=by)
            body = json.dumps({"sprint_id": sid, "secret": self.secret(sid), "brief": PARTS}).encode()
            self.assertEqual(support.post_page(svc.address, "/api/brief", JSON, body)[0], 200)
            sprints[name] = sid
        body = json.dumps({"project_id": "owner/p01", "sprint_id": sprints["owners"], "version": 1}).encode()
        self.assertEqual(support.post_page(svc.address, "/api/approve", own, body)[0], 204)
        svc.send_report(sprints["owners"], self.secret(sprints["owners"]), REPORT)
        body = json.dumps({"sprint_id": sprints["owners"], "secret": self.secret(sprints["owners"]), "fault": FAULT}).encode()
        self.assertEqual(support.post_page(svc.address, "/api/live-fault", JSON, body)[0], 200)
        errors = []
        page = self.through_the_socket(svc, errors)
        project = "/project/owner%2Fp01"
        seen = {}
        for address in ("/", project, f"{project}?sprint={sprints['owners']}", f"{project}?sprint={sprints['his']}"):
            page.goto(CONSOLE_URL + address)
            page.evaluate(SETTLE)
            page.evaluate(SETTLE)
            seen[address] = page.evaluate(CONTROLS)
        page.goto(CONSOLE_URL + "/")
        page.evaluate(SETTLE)
        page.click("#home-menu-open")
        seen["menu"] = page.evaluate(CONTROLS)
        # the owner's sprint carries its live fault, so Withdraw notice would be drawn for the owner
        page.goto(CONSOLE_URL + f"{project}?sprint={sprints['owners']}")
        page.evaluate(SETTLE)
        page.click("#project-view summary:has-text('Details')")
        self.assertIn("Users hit: " + FAULT["observed"], page.evaluate("document.getElementById('project-view').textContent"))
        seen["fault"] = page.evaluate(CONTROLS)
        self.assertEqual(errors, [])
        for where, controls in seen.items():
            with self.subTest(where=where):
                self.assertEqual(sorted(set(controls) & HIDDEN), [])
        # his own card's answer control is drawn on Home, a card of the owner's has none anywhere, and Tell is his own sprint's alone
        self.assertIn("Approve", seen["/"])
        for where, controls in seen.items():
            if where not in ("/", "menu"):  # Home draws his own card
                self.assertEqual(sorted(set(controls) & ANSWERS), [], where)
        self.assertEqual(seen["/"].count("Approve"), 1)
        self.assertEqual(seen["menu"].count("Accounts"), 1)
        self.assertNotIn("Tell the manager", seen[f"{project}?sprint={sprints['owners']}"])
        self.assertIn("Tell the manager", seen[f"{project}?sprint={sprints['his']}"])
        self.assertIn("New goal", seen["/"])
        self.assertIn("New goal", seen[project])
        # a guest with no project has nothing to state a goal on or to ask about
        bare = self.through_the_socket(svc, errors, NO_PROJECT)
        bare.goto(CONSOLE_URL + "/")
        bare.evaluate(SETTLE)
        bare.evaluate(SETTLE)
        controls = bare.evaluate(CONTROLS)
        self.assertEqual(errors, [])
        self.assertNotIn("New goal", controls)
        self.assertNotIn("Ask", controls)

    def test_the_guests_account_forms_open_and_close_at_once_from_his_menu(self):
        svc, _ = self.seeded()
        errors = []
        page = self.through_the_socket(svc, errors)
        page.goto(CONSOLE_URL + "/")
        page.evaluate(SETTLE)
        page.click("#home-menu-open")
        page.click("text=Accounts")
        form = '() => { const n = document.querySelector("#own-account .guest-consent"); return n !== null && n.checkVisibility(); }'
        self.assertFalse(page.evaluate(form))
        page.click("#own-account .pool-add")  # the consent form is drawn by this click, with no frame between
        self.assertTrue(page.evaluate(form))
        page.click("#own-account .pool-add")
        self.assertFalse(page.evaluate(form))
        self.assertEqual(errors, [])

    def test_a_card_the_guest_may_answer_that_home_does_not_count_is_drawn_with_its_answer_form(self):
        svc, sid = self.seeded()
        key = "owner/p01#30/9001"
        # a tracker approval of his own sprint's issue: his to answer, yet no Home decision (a held check or a card the owner holds is the same)
        card = check_item(key, "approval", project_id="owner/p01", to=COLLEAGUE, steer=True, waits_on_you=True, headline="Approve the importer?")
        errors = []
        page = self.through_the_socket(svc, errors, reshape=lambda state: {**state, "inbox": {**state["inbox"], "open": [*state["inbox"]["open"], card]}})
        page.goto(CONSOLE_URL + "/")
        page.evaluate(SETTLE)
        page.evaluate(SETTLE)
        drawn = page.evaluate("""() => {
          const shown = (node) => node.checkVisibility({checkOpacity: true, checkVisibilityCSS: true});
          const held = document.getElementById("home-held");
          return {held: held !== null && shown(held), keys: held === null ? [] : Array.from(held.querySelectorAll(".home-focal")).filter(shown).map((n) => n.dataset.key),
                  buttons: held === null ? [] : Array.from(held.querySelectorAll("button, input")).filter(shown).map((n) => (n.textContent || n.placeholder || "").trim()),
                  forYou: document.getElementById("home-for-you").textContent, focal: Array.from(document.querySelectorAll("#home-left #inbox .home-focal")).map((n) => n.dataset.key)};
        }""")
        self.assertEqual(errors, [])
        self.assertTrue(drawn["held"])
        self.assertEqual(drawn["keys"], [key])
        self.assertIn("Approve", drawn["buttons"])
        self.assertEqual(drawn["focal"], ["brief/" + sid])  # Home's own focal card and count are what they were
        self.assertEqual(drawn["forYou"], "For you \u00b7 1")

    def test_the_owners_decision_of_the_guests_project_is_read_only_on_home_the_project_view_and_the_sprint_page(self):
        svc, mine = self.seeded()
        theirs = svc.state_goal("owner/p01", "the owners goal", by=None)  # the owner's own sprint of the guest's project, with its brief card
        body = json.dumps({"sprint_id": theirs, "secret": self.secret(theirs), "brief": PARTS}).encode()
        self.assertEqual(support.post_page(svc.address, "/api/brief", JSON, body)[0], 200)
        errors = []
        page = self.through_the_socket(svc, errors)
        page.goto(CONSOLE_URL + "/")
        page.evaluate(SETTLE)
        page.evaluate(SETTLE)
        keys = {"mine": "brief/" + mine, "owners": "brief/" + theirs}
        order = page.evaluate("() => lastView.home.decisions.order")
        self.assertEqual(sorted(order), sorted(keys.values()))  # the guest's own card and the owner's of his project, never owner/p00's
        self.assertEqual(page.evaluate('() => document.getElementById("home-for-you").textContent'), "For you \u00b7 2")
        seen = {}
        for _ in order:
            drawn = page.evaluate(DRAWN)
            (key,) = drawn["focal"]
            seen[key] = (page.evaluate(CONTROLS), drawn["words"])
            if page.locator(".home-next-title").count() > 0:
                page.click(".home-next-title")
                page.evaluate(SETTLE)
        self.assertEqual(sorted(seen), sorted(order))
        controls, words = seen[keys["owners"]]
        self.assertEqual(sorted(set(controls) & ANSWERS), [])  # read-only: no answer to send
        self.assertIn("p01 brief, version 1", words)  # yet whole, as the owner reads it: its heading and its Details fold stand
        self.assertIn("Details", controls)
        self.assertIn("Waiting on the owner", words)
        self.assertIn("Approve", seen[keys["mine"]][0])  # the guest's own card stays answerable
        # The test console reads no tracker, so each row reads "unable to confirm"; the rows read as a read project's do, the owner's sprint waiting for someone else
        # (a guest's reading of the owner's turn, `home.sprint_state`) and his own waiting for him.
        def read(state):
            active = [{**row, "state": "waiting_for_you", "sprints": {mine: "waiting_for_you", theirs: "waiting_for_someone_else"}}
                      for row in state["home"]["projects"]["active"]]
            return {**state, "home": {**state["home"], "projects": {**state["home"]["projects"], "active": active}}}
        page = self.through_the_socket(svc, errors, reshape=read)
        project = "/project/owner%2Fp01"
        for address in (project, f"{project}?sprint={theirs}"):
            page.goto(CONSOLE_URL + address)
            page.evaluate(SETTLE)
            page.evaluate(SETTLE)
            # the owner's sprint's own row (its question), or on its page the question beneath its title
            asking = f'#project-view li[data-sprint-id="{theirs}"] .project-row-ask, #project-view .project-question' if "?" not in address else "#project-view .project-question"
            under = page.evaluate("""(asking) => ({
              asks: Array.from(document.querySelectorAll(asking)).map((n) => n.textContent.trim()),
              controls: Array.from(document.querySelectorAll("#project-view button, #project-view textarea")).filter((n) => n.checkVisibility()).map((n) => (n.textContent || n.placeholder || "").trim())})""", asking)
            with self.subTest(address=address):
                self.assertTrue(under["asks"], under)  # the same question under its sprint
                self.assertEqual(sorted(set(under["controls"]) & ANSWERS), [])
        self.assertEqual(errors, [])

    def test_a_sprint_card_of_the_owners_sprint_is_read_only_for_the_guest_wherever_it_is_drawn(self):
        """Issue 2894: a stall card the guest may not act on (`steer` false) draws no Try again on Home, the project view or the sprint page,
        while the stall card of his own sprint keeps it."""
        svc, _ = self.seeded()
        actor = guest.GuestActor(COLLEAGUE, TAILNET, svc._guest_epoch)
        stalled = {}
        for whose, by in (("mine", actor), ("owners", None)):
            sid = stalled[whose] = svc.state_goal("owner/p01", f"stalled sprint of {whose}", by=by)
            with svc._ingest:
                svc._apply(svc.log.append([(MANAGER_STALLED, "owner/p01", {"sprint_id": sid, "goal": "g", "reason": "the manager keeps failing"})]))
        errors = []
        page = self.through_the_socket(svc, errors)
        page.goto(CONSOLE_URL + "/")
        page.evaluate(SETTLE)
        page.evaluate(SETTLE)
        view = page.evaluate("() => lastView.inbox.open.filter((item) => item.reason === 'manager').map((item) => [item.sprint_id, item.steer])")
        self.assertEqual(sorted(view), sorted([[stalled["mine"], True], [stalled["owners"], False]]))
        order = page.evaluate("() => lastView.home.decisions.order")
        seen = {}
        for key in order:
            page.evaluate("(key) => { homeSelected = key; renderHome(lastView); }", key)  # features each card of the order in turn
            drawn = page.evaluate(DRAWN)
            self.assertEqual(drawn["focal"], [key])
            seen[key] = (page.evaluate(FOCAL_BUTTONS), drawn["words"])
        self.assertEqual(sorted(k for k in seen if k.startswith("manager/")), sorted("manager/" + sid for sid in stalled.values()))
        self.assertIn("Try again", seen["manager/" + stalled["mine"]][0])
        controls, words = seen["manager/" + stalled["owners"]]
        self.assertNotIn("Try again", controls)  # drawn whole, read-only
        self.assertIn("Waiting on the owner", words)
        project = "/project/owner%2Fp01"
        for address in (project, f"{project}?sprint={stalled['owners']}"):
            page.goto(CONSOLE_URL + address)
            page.evaluate(SETTLE)
            page.evaluate(SETTLE)
            with self.subTest(address=address):
                self.assertNotIn("Try again", page.evaluate(CONTROLS))
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
