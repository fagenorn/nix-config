"""The picture run's control target floors and its sprint fold shot.

Run: just agent-workflow-tests
"""
import re
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

from . import console_screenshot_controls as targets
from . import console_screenshots as shots
from . import test_console_screenshots as screenshot_tests
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .console_browser import LAUNCH_ARGS, chromium_or_skip

TIER = "integration"  # the real picture-run capture serves a console per state

PAGE = Path(__file__).resolve().parents[1] / "python/agent_tools/console/page.html"
SPEND = PAGE.with_name("spend.html")
# The selector of each rule that gives a bare link or summary its 24 px floor, per stylesheet.
FLOORS = {
    PAGE: ("summary", ".nav", ".sprint-detail .tracker", ".closing-report .tracker",
           '.answer:not([class*="btn-"])', "a.spend", ".signin-link, .account-add-link", ".pr-link", ".home-all"),
    SPEND: (".nav",),
}
LINKED_SIGNIN = """(() => {
  const link = { link: "https://example.invalid/login" };
  const card = el("article", "card signin");
  const act = el("div", "act");
  act.appendChild(signinLinkNode("signin-link", link));
  card.appendChild(act);
  document.getElementById("inbox").appendChild(card);
  document.getElementById("capacity").remove();
  document.getElementById("accounts").hidden = false;
  document.getElementById("account-add").appendChild(signinLinkNode("account-add-link", link));
  return __READ__;
})()""".replace("__READ__", targets.SMALL_TARGETS)


class PhoneTargetTest(unittest.TestCase):
    def test_at_390_px_no_desk_or_spend_control_is_under_24_px_and_answers_and_tell_are_44_tall(self) -> None:
        taken = screenshot_tests.ScreenshotStyleTest.sandboxed_capture(
            self, states=shots._EVERY_STATE, widths=(targets.PHONE_WIDTH,))
        self.assertEqual(sorted(s.state for s in taken), sorted(shots._EVERY_STATE))
        self.assertEqual({s.width for s in taken}, {390})
        self.assertEqual({s.path.name: s.small for s in taken if s.small}, {})

    def test_the_target_reading_flags_a_small_control_and_a_short_phone_answer(self) -> None:
        bodies = [
            '<div style="display:flex"><a class="nav" href="/spend" '
            'style="width:39px;height:20px">Spend</a></div>',
            '<p>see <a href="/x">here</a> now</p>',
            '<button style="width:20px;height:32px;padding:0;border:0">x</button>',
            '<details><summary style="width:100px;height:20px">Show</summary></details>',
            '<button style="display:none;width:10px;height:10px">h</button>',
            '<button style="width:24px;height:24px;padding:0;border:0">o</button>',
            '<div id="inbox"><article class="card"><div class="act">'
            '<button class="send btn-primary" '
            'style="width:120px;height:40px;padding:0;border:0">Send</button></div></article></div>',
            '<div class="sprint-acts"><button class="tell-open btn-quiet" '
            'style="width:135px;height:32px;padding:0;border:0">Tell</button></div>',
            '<div id="inbox"><article class="card"><button class="pic-thumb btn-quiet btn-bare" '
            'style="width:30px;height:30px;padding:0;border:0"></button></article></div>',
            '<div id="inbox"><ul class="rest"><li class="row"><button class="send btn-quiet" '
            'style="width:120px;height:32px;padding:0;border:0">Send answer</button></li></ul></div>',
        ]
        pages = [f"<body>{body}</body>" for body in bodies]
        read = screenshot_tests.ScreenshotReadingTest.read_pages
        phone = [["a.nav 39x20px"], [], ["button.- 20x32px"], ["summary.- 100x20px"], [], [],
                 ["button.send 40px under 44"], ["button.tell-open 32px under 44"], [],
                 ["button.send 32px under 44"]]
        self.assertEqual(read(self, pages, targets.SMALL_TARGETS, width=390), phone)
        wide = phone[:6] + [[], [], [], []]
        self.assertEqual(read(self, pages, targets.SMALL_TARGETS, width=1440), wide)

    def test_a_link_alone_on_its_line_is_a_target_and_one_in_running_text_is_not(self) -> None:
        alone = '<div class="card"><p>Ready.</p><a href="/pr" class="pr-link">Open the pull request</a></div>'
        prose = '<div class="card">Ready, see <a href="/pr">the pull request</a> now.</div>'
        read = screenshot_tests.ScreenshotReadingTest.read_pages
        (missed, exempt) = read(self, [f"<body>{alone}</body>", f"<body>{prose}</body>"],
                                targets.SMALL_TARGETS, width=390)
        self.assertEqual(exempt, [])
        (line,) = missed
        self.assertRegex(line, r"^a\.pr-link \d+(\.\d+)?x(1\d|[0-9])(\.\d+)?px$")

    def test_the_sign_in_links_shown_after_a_sign_in_starts_are_24_px_targets_at_390_px(self) -> None:
        read = screenshot_tests.ScreenshotReadingTest.read_pages
        (small,) = read(self, [PAGE.read_text(encoding="utf-8")], LINKED_SIGNIN,
                        width=targets.PHONE_WIDTH)
        self.assertEqual(small, [])

    def test_the_phone_block_sets_44_px_on_exactly_the_controls_the_reading_measures(self) -> None:
        css = re.search(r"(?s)<style>(.*?)</style>", PAGE.read_text(encoding="utf-8")).group(1)
        phone = re.search(r"(?s)@media \(max-width: 480px\) \{(.*?)\n\}", css).group(1)
        self.assertIn(f"  {targets.PHONE_TALL} {{ min-height: 44px; }}", phone)

    def test_every_bare_link_and_summary_rule_keeps_its_24_px_floor_without_a_browser(self) -> None:
        for sheet, selectors in FLOORS.items():
            css = re.search(r"(?s)<style>(.*?)</style>", sheet.read_text(encoding="utf-8")).group(1)
            for selector in selectors:
                with self.subTest(sheet=sheet.name, selector=selector):
                    body = re.search(r"(?m)^" + re.escape(selector) + r" \{ ([^}]*) \}$", css)
                    self.assertIsNotNone(body, f"no top-level rule for {selector}")
                    self.assertIn("min-height: 24px;", body.group(1))
                    if selector != "summary":
                        self.assertIn("display: inline-flex;", body.group(1))
                        self.assertIn("align-items: center;", body.group(1))

    def test_a_shot_with_a_small_target_fails_the_command(self) -> None:
        out = StringIO()
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(shots, "capture", return_value=[
                    shots.Shot("live-several", 1440, Path(tmp) / "p.png", 1440,
                               small=("a.nav 39x20px", "button.tell-open 32px under 44"))]), \
                redirect_stdout(out):
            code = shots.main(["--out", tmp])
        self.assertEqual(code, 1)
        self.assertIn("console-screenshots: p.png has a control under 24 by 24 px or a phone "
                      "answer under 44 px (a.nav 39x20px, button.tell-open 32px under 44)",
                      out.getvalue())


class SprintFoldShotTest(unittest.TestCase):
    def test_the_sprint_fold_shot_opens_the_sprints_fold_then_end_the_sprint(self) -> None:
        fake = screenshot_tests.fake_browser
        for state in ("sprint-fold-open", "tell-box-open", "live-several"):
            with self.subTest(state=state), tempfile.TemporaryDirectory() as tmp:
                browser, page = fake(set())
                read = page.evaluate
                page.evaluate = lambda e, arg=None: [] if e == shots.TELL_READING else read(e, arg)
                shots._shoot(browser, "http://console.test/", state, 480, Path(tmp))
                folds = [c for c in page.clicks if c in (targets.SPRINT_FOLD, targets.END_FOLD)]
                if state == "sprint-fold-open":
                    self.assertEqual(folds, [targets.SPRINT_FOLD, targets.END_FOLD])
                    self.assertIn(targets.END_OPEN, page.waits)
                else:
                    self.assertEqual(folds, [targets.SPRINT_FOLD] if state == "tell-box-open" else [])
                    self.assertNotIn(targets.END_OPEN, page.waits)

    def test_the_shots_that_reach_a_sprints_moved_parts_open_its_fold_first(self) -> None:
        cases = (("tell-box-open", "button.tell-open"), ("live-fault", ".sprint-checks .live-fault"))
        for state, part in cases:
            with self.subTest(state=state, part=part), tempfile.TemporaryDirectory() as tmp, \
                    mock.patch.object(shots, "declares_live_faults", return_value=True):
                browser, page = screenshot_tests.fake_browser(set())
                read = page.evaluate
                seen = []

                def evaluate(e, arg=None, read=read, seen=seen):
                    seen.append(("evaluate", e))
                    return [] if e == shots.TELL_READING else read(e, arg)

                page.evaluate = evaluate
                click, wait = page.click, page.wait_for_selector
                page.click = lambda s, click=click, seen=seen: (click(s), seen.append(("click", s)))
                page.wait_for_selector = lambda s, wait=wait, seen=seen: (wait(s), seen.append(("wait", s)))
                shots._shoot(browser, "http://console.test/", state, 480, Path(tmp))
                reached = ("click" if part == "button.tell-open" else "wait", part)
                self.assertEqual([c for c in seen if c[1] == targets.SPRINT_FOLD], [("click", targets.SPRINT_FOLD)])
                self.assertNotIn(("evaluate", targets.OPEN_SPRINT_FOLDS), seen)
                self.assertLess(seen.index(("click", targets.SPRINT_FOLD)), seen.index(reached))

    def test_the_actor_message_and_pooled_shots_open_every_running_sprints_fold(self) -> None:
        door = {"#console-door", "#pool"}
        cases = (("owner-actors", set()), ("guest-steer", door), ("guest-page", door), ("message-sent", set()),
                 ("message-picked-up", set()), ("message-replied", set()), ("message-not-picked-up", set()))
        for state, present in cases:
            with self.subTest(state=state), tempfile.TemporaryDirectory() as tmp:
                browser, page = screenshot_tests.fake_browser(present)
                read, click, wait, shoot = page.evaluate, page.click, page.wait_for_selector, page.screenshot
                seen = []

                def evaluate(e, arg=None, read=read, seen=seen):
                    seen.append(("evaluate", e))
                    return [] if e == shots.TELL_READING else read(e, arg)

                page.evaluate = evaluate
                page.click = lambda s, click=click, seen=seen: (click(s), seen.append(("click", s)))
                page.wait_for_selector = lambda s, wait=wait, seen=seen: (wait(s), seen.append(("wait", s)))
                page.screenshot = lambda *a, shoot=shoot, seen=seen, **k: (shoot(*a, **k), seen.append(("screenshot",)))
                shots._shoot(browser, "http://console.test/", state, 480, Path(tmp))
                self.assertEqual(seen.count(("evaluate", targets.OPEN_SPRINT_FOLDS)), 1)
                self.assertNotIn(("click", targets.SPRINT_FOLD), seen)
                self.assertIn(("screenshot",), seen)
                opened = seen.index(("evaluate", targets.OPEN_SPRINT_FOLDS))
                self.assertLess(opened, seen.index(("screenshot",)))
                for part in (".started-by", "text=Answered by", ".sprint-account"):
                    if ("wait", part) in seen:
                        self.assertLess(opened, seen.index(("wait", part)), part)

    def test_open_sprint_folds_opens_each_closed_sprint_fold_in_chromium(self) -> None:
        chromium_or_skip(self)
        from playwright.sync_api import sync_playwright

        closed = "<li class='sprint'><details class='sprint-detail'><summary>Show the goal</summary><p>goal</p></details></li>"
        opened = closed.replace("<details ", "<details open ")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=LAUNCH_ARGS)
            try:
                page = browser.new_page()
                page.set_content(f"<ul id='projects'>{closed}{opened}{closed}</ul>")
                self.assertEqual(targets.open_sprint_folds(page), 2)
                self.assertEqual(page.evaluate("[...document.querySelectorAll('details')].map((d) => d.open)"),
                                 [True, True, True])
            finally:
                browser.close()

    def test_the_fold_pictures_show_their_exchanges_in_chromium(self) -> None:
        chromium_or_skip(self)
        self.assertTrue(shots.reads_actors(), "the actor states would pass vacuously")
        actors = (".started-by", "text=Answered by")
        # The guest's Home is the shared door's Home layout (issue 2894): its two states show their decision, and who started a
        # sprint and who answered a question are read on the guest's sprint page, where the owner's sprint page draws them too.
        # The account a sprint runs on is drawn on neither page, so the guest's draws none either.
        expected = {"owner-actors": actors, "guest-steer": shots.GUEST_HOME_WAITS["guest-steer"],
                    "guest-page": shots.GUEST_HOME_WAITS["guest-page"], "guest-sprint": actors}
        expected.update({state: (".sprint-messages .message-text",) for state in (
            "message-sent", "message-picked-up", "message-replied", "message-not-picked-up")})
        seen = {}
        original = shots.shot_clock.screenshot

        def record(page, path):
            state = path.stem.removesuffix("-1440")
            if state == "guest-sprint":  # the colleague's answered sprint's page, its Details and Messages folds opened
                page.goto(page.url.split("/project/")[0] + f"/project/owner%2Fweb?sprint={shots.GUEST_ANSWERED_SPRINT}")
                page.wait_for_selector("#project-view .project-detail")
                for fold in ("#project-view details.sprint-detail > summary", "#project-view details.sprint-thread > summary"):
                    page.click(fold)
            every_open = page.evaluate(
                "[...document.querySelectorAll('#projects li.sprint details.sprint-detail')].every((d) => d.open)")
            visible = {s: page.locator(s).first.is_visible() for s in expected[state]}
            if state == "guest-sprint":
                visible["no sprint-account"] = page.locator(".sprint-account").count() == 0
            seen.setdefault(state, []).append((every_open, visible))
            original(page, path)

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(shots.shot_clock, "screenshot", record):
            shots.capture(Path(tmp) / "out", states=tuple(expected), widths=(1440,), home=Path(tmp) / "home")
        self.assertEqual(sorted(seen), sorted(expected))
        for state, readings in seen.items():
            with self.subTest(state=state):
                self.assertEqual(len(readings), 1)
                every_open, visible = readings[0]
                self.assertTrue(every_open, "a running sprint's fold is closed in the picture")
                want = {s: True for s in expected[state]}
                if state == "guest-sprint":
                    want["no sprint-account"] = True
                self.assertEqual(visible, want)

    def test_the_sprint_fold_state_follows_the_tell_box_state(self) -> None:
        self.assertEqual(shots.STATES.index("sprint-fold-open"),
                         shots.STATES.index("tell-box-open") + 1)
