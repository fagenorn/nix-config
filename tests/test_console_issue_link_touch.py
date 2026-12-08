"""An issue link on the desk owns a 44 by 44 px touch area at 390 px and covers no neighbouring control (#2431).

An issue link is any visible `a[href]` whose text is `#<number>`: a report line's `a.report-issue` and a wait line's
`a.wait-issue`. `HIT_TEST` is the browser reading: it scrolls each link to the middle of the screen and samples a grid over the
44 by 44 px square centred on the link's own box, inset 1 px because Chromium rounds a box's edge out when it hit-tests (every
point must hit the link), samples a grid over the own box of every other
visible control (`TARGET_SELECTOR` less the issue links; no point may hit an issue link), and returns one miss line per failure,
each link's computed font size and own box, and the height of each report line that holds one line of text.
The test serves each seeded desk state through the picture run's fixture building in one Chromium launch at 390 px, opens every
sprint fold and every closed fold inside, reads, then resizes the same page to 1440 px and reads the links' size again.
"""
import json
import unittest

from . import console_screenshot_clock as shot_clock
from . import console_screenshots as shots
from .accounts_sandbox import setUpModule, tearDownModule  # noqa: F401 -- module fixtures
from .console_screenshot_controls import PHONE_WIDTH, TARGET_SELECTOR, open_sprint_folds
from .console_screenshot_desk_rows import (DESK_BUSY_IDLE_STATE, DESK_LANES_STATE, DESK_ROW_OPEN_STATE,
                                           DESK_ROWS_STATE)
from .test_console_screenshot_clock import LAUNCH_ARGS, chromium_or_skip, own_tempdir

TIER = "integration"  # it serves the seeded console and drives Chromium

SCREEN = 900
WIDE = 1440
TOUCH = 44
STATES = (DESK_ROWS_STATE, DESK_ROW_OPEN_STATE, DESK_LANES_STATE, DESK_BUSY_IDLE_STATE)

HIT_TEST = r"""(() => {
  const round = (x) => Math.round(x * 100) / 100;
  const drawn = (n) => n.getClientRects().length > 0 && getComputedStyle(n).visibility !== "hidden";
  const links = Array.from(document.querySelectorAll("a[href]")).filter(
    (n) => drawn(n) && /^#\d+$/.test(n.textContent.trim()));
  const name = (n) => n.tagName.toLowerCase() + "." + ((n.getAttribute("class") || "").trim().split(/\s+/)[0] || "-")
    + " " + n.textContent.trim();
  const steps = 8;
  // Every point of a grid over the box [left, top, right, bottom], its corners and edges included.
  const grid = (left, top, right, bottom) => {
    const points = [];
    for (let i = 0; i <= steps; i += 1) {
      for (let j = 0; j <= steps; j += 1) points.push([left + (right - left) * i / steps, top + (bottom - top) * j / steps]);
    }
    return points;
  };
  const hit = ([x, y]) => { const n = document.elementFromPoint(x, y); return n === null ? null : n.closest("a"); };
  const misses = [];
  for (const link of links) {
    link.scrollIntoView({ block: "center", inline: "center" });
    const box = link.getBoundingClientRect();
    const cx = box.left + box.width / 2, cy = box.top + box.height / 2, half = __TOUCH__ / 2;
    const lost = grid(cx - half + 1, cy - half + 1, cx + half - 1, cy + half - 1).filter((p) => hit(p) !== link);
    if (lost.length > 0) {
      misses.push(name(link) + " leaves " + lost.length + " of " + (steps + 1) * (steps + 1)
        + " points of its " + __TOUCH__ + "x" + __TOUCH__ + " square unhit, first at " + lost[0].map(round).join(","));
    }
  }
  const isLink = new Set(links);
  const others = Array.from(document.querySelectorAll(__TARGETS__)).filter((n) => drawn(n) && !isLink.has(n));
  for (const control of others) {
    control.scrollIntoView({ block: "center", inline: "center" });
    const box = control.getBoundingClientRect();
    if (box.width < 2 || box.height < 2) continue;
    const covered = grid(box.left + 1, box.top + 1, box.right - 1, box.bottom - 1).map(hit).find((n) => n !== null && isLink.has(n));
    if (covered) misses.push(name(control) + " is covered by the issue link " + covered.textContent.trim());
  }
  const lines = Array.from(document.querySelectorAll(".report-task")).filter(drawn).filter((line) => {
    const range = document.createRange();
    range.selectNodeContents(line);
    const tops = Array.from(range.getClientRects()).map((r) => r.top);
    return tops.length > 0 && Math.max(...tops) - Math.min(...tops) < 8;
  }).map((line) => round(line.getBoundingClientRect().height));
  return {
    misses: misses,
    links: links.map((n) => ({ name: name(n), cls: n.className, font: getComputedStyle(n).fontSize,
                               width: round(n.getBoundingClientRect().width), height: round(n.getBoundingClientRect().height) })),
    lines: lines,
  };
})()""".replace("__TOUCH__", str(TOUCH)).replace("__TARGETS__", json.dumps(TARGET_SELECTOR))

# A wait line with an https link, added through the page's own `waitLine` as `LINKED_SIGNIN` adds its nodes: no seeded
# state draws one, and none of desk-lanes' sprints has a check list, so the expression builds one as the page does (a check
# button either side of the wait line, which is the neighbour a wait link's touch area must not reach) at the top of the
# first sprint's fold. The wait text is long enough to wrap at 390 px, which puts the link on the line's last row.
ADD_WAIT_LINE = """(() => {
  const fold = document.querySelector("#projects li.sprint details.sprint-detail");
  if (fold === null) throw new Error("no sprint draws a fold");
  const list = el("ul", "sprint-checks");
  const check = (text) => {
    const line = el("li", "");
    line.appendChild(actionButton("sprint-check btn-quiet btn-bare", text, () => {}));
    return line;
  };
  const text = "the owner's go-ahead on the rollout plan and the follow-up work that depends on that plan before the merge";
  list.appendChild(check("Check the first thing"));
  list.appendChild(waitLine({ text: text, issue: 4242, url: "https://example.invalid/issues/4242" }, "li"));
  list.appendChild(check("Check the last thing"));
  fold.insertBefore(list, fold.querySelector("summary").nextSibling);
})()"""
OPEN_CLOSED_FOLDS = """(() => {
  const closed = Array.from(document.querySelectorAll("#projects li.sprint details:not([open])"));
  closed.forEach((detail) => { detail.open = true; });
  return closed.length;
})()"""


class IssueLinkTouchTest(unittest.TestCase):
    def read_state(self, browser, state: str) -> tuple[dict, dict]:
        """The hit-test reading of the state's desk at 390 px with every fold open, then the links' reading at 1440 px."""
        fixture = shots.build_fixture(own_tempdir(self) / f"fixture-{state}", state, shot_clock.READING)
        service = shots.start_service(fixture, shot_clock.READING)
        try:
            host, port = service.address
            page = shot_clock.open_page(browser, PHONE_WIDTH, SCREEN, shot_clock.READING)
            try:
                page.goto(f"http://{host}:{port}/")
                page.wait_for_selector("#projects li.sprint")
                open_sprint_folds(page)
                page.evaluate(OPEN_CLOSED_FOLDS)
                if state == DESK_LANES_STATE:
                    page.evaluate(ADD_WAIT_LINE)
                phone = page.evaluate(HIT_TEST)
                page.set_viewport_size({"width": WIDE, "height": SCREEN})
                return phone, page.evaluate(HIT_TEST)
            finally:
                page.close()
        finally:
            service.close()

    def test_every_issue_link_on_the_seeded_desk_states_owns_a_44_px_touch_area_at_390_px(self) -> None:
        chromium_or_skip(self)
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=LAUNCH_ARGS)
            try:
                readings = {state: self.read_state(browser, state) for state in STATES}
            finally:
                browser.close()
        drawn = [link for phone, _ in readings.values() for link in phone["links"]]
        self.assertTrue(any("report-issue" in link["cls"] for link in drawn), "no report-issue link is drawn")
        self.assertTrue(any("wait-issue" in link["cls"] for link in drawn), "no wait-issue link is drawn")
        for state, (phone, wide) in readings.items():
            with self.subTest(state=state):
                self.assertEqual(phone["misses"], [])
                self.assertEqual([(l["name"], l["font"], l["height"]) for l in phone["links"]],
                                 [(l["name"], l["font"], l["height"]) for l in wide["links"]])
                self.assertTrue(all(height <= TOUCH for height in phone["lines"]), phone["lines"])


if __name__ == "__main__":
    unittest.main()
