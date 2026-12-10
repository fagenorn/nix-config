"""The `console-faults` screenshot (tests/console_screenshots.py): the two console faults under the statement (#2528).

The state is `owner/web` with two running sprints and two scanned accounts, `work-main` and `work-spare`. The first sprint's manager
(`LISTED`, seen idle) is shown by `work-main`'s full listing, and `work-spare`'s listing cannot be read, so the presence pass keeps an
unreadable-listing fault that names `work-spare`. The second sprint's manager (`GONE`) is a session the log holds as unlisted, so Retry
wakes it: the stand-in nudger prints the id of another session (`COPY`) and the stand-in stopper cannot stop it, twice, so the console keeps
a copy fault for that sprint and names it. Both lines are `p.console-fault` in the statement box.

The shot is taken at 1440 and 390 px (`WIDTHS`, whatever `--widths` says when it is left to its default), and it fails when either line is
missing or overflows its box at 390 px (`fault_misses` over `FAULT_READING`, which the shot reads after resizing the page to `PHONE_WIDTH`).
A base console draws neither line, which is the before picture, and the check reads nothing there (`draws_faults`).

This module imports only the standard library, so the screenshots can run it beside the base commit's `python/` (what the base has not
got is imported inside the functions that need it, after a check): a base console takes the same stand-in seams and shows no fault.
"""
import inspect
import time

STATE = "console-faults"
WIDTHS = (1440, 390)
PHONE_WIDTH = 390
UNREADABLE = "work-spare"  # the scanned account whose full listing cannot be read
PROFILES = ("work-main", UNREADABLE)
LISTED = "c0ffee11-0000-4000-8000-0000000000a1"  # the first sprint's manager session, shown by `work-main`
GONE = "c0ffee22-0000-4000-8000-0000000000b2"  # the second sprint's manager session, held as unlisted
GONE_SPRINT = f"{2:016x}"  # the second sprint seeded: `_Seed.sprint` numbers its sprints from one
COPY = "ffff9999"  # the short id the wake prints: a copy of the session
LISTING_REASON = "not signed in"
STOP_REASON = f"No job matching '{COPY}'"
UNLISTED_KIND = "session.unlisted"
FAULT_LINES = 2
WAIT_SECONDS = 15.0

FAULT_READING = """(() => {
  const box = document.getElementById('statement');
  if (!box) return null;
  const outer = box.getBoundingClientRect();
  return Array.from(box.querySelectorAll('p.console-fault')).map((line) => {
    const rect = line.getBoundingClientRect();
    return {text: line.textContent.trim(), left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom,
            box_left: outer.left, box_right: outer.right, scroll: line.scrollWidth, client: line.clientWidth};
  });
})()"""


def draws_faults() -> bool:
    """Whether the console being shot keeps console faults: its service has `COPY_STOP_RETRY_SECONDS`, which a base console lacks."""
    from agent_tools.console import service
    return hasattr(service, "COPY_STOP_RETRY_SECONDS")


def service_kwargs(constructor) -> dict:
    """The stand-in seams of the state: the full listing and the stopper, only where `constructor` takes them."""
    parameters = inspect.signature(constructor).parameters
    if "full_listing" not in parameters or "stopper" not in parameters:
        return {}
    from agent_tools.console import manager, nudge

    def full_listing(profile, cwd):
        if profile == UNREADABLE:
            raise nudge.ListingUnreadable(LISTING_REASON)
        return [LISTED]

    def stopper(session_id, profile):
        raise manager.StopFailed(STOP_REASON)

    return {"full_listing": full_listing, "stopper": stopper}


def nudger(sent) -> None:
    """The stand-in client: waking the gone manager's session prints the id of another session, a copy."""
    from agent_tools.console import nudge
    if sent.route == nudge.REVIVE and sent.session_id == GONE:
        raise nudge.CopyStarted(COPY)


def provoke(service, project: str) -> None:
    """Read the presence once, press Retry on the gone manager's sprint, then wait for the view to hold both faults.

    A console that does not keep console faults gets the same two calls and is not waited for.
    """
    service.read_presence()
    service.retry_manager(project, GONE_SPRINT)
    from . import console_test_support as support  # a lazy import: the module's own imports stay the standard library
    deadline = time.monotonic() + WAIT_SECONDS
    while "console_faults" in (view := support.published_view(service)) and time.monotonic() < deadline:
        if len(view["console_faults"]) >= FAULT_LINES:
            return
        time.sleep(0.05)


def fault_misses(reading: list[dict] | None) -> tuple[str, ...]:
    """What a `FAULT_READING` taken at `PHONE_WIDTH` gets wrong: a missing line, or one that spills out of the statement box."""
    if reading is None:
        return ("no statement box",)
    misses = []
    if len(reading) != FAULT_LINES:
        misses.append(f"{len(reading)} console fault lines shown, not {FAULT_LINES}")
    for line in reading:
        name = line["text"][:40]
        if line["left"] < line["box_left"] - 0.5 or line["right"] > line["box_right"] + 0.5:
            misses.append(f"the line {name!r} runs {line['left']:g}-{line['right']:g} px outside its box "
                          f"at {line['box_left']:g}-{line['box_right']:g} px")
        if line["scroll"] > line["client"] + 1:
            misses.append(f"the line {name!r} overflows its box ({line['scroll']:g} px of text in {line['client']:g})")
    return tuple(misses)


def read_faults(page, height: int) -> tuple[str, ...]:
    """The shot's check: resize the page to `PHONE_WIDTH` and judge the lines drawn there, each prefixed with the width."""
    page.set_viewport_size({"width": PHONE_WIDTH, "height": height})
    return tuple(f"at {PHONE_WIDTH} px: {miss}" for miss in fault_misses(page.evaluate(FAULT_READING)))
