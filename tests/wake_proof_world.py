"""A hermetic world for the bypass proof's `wakes` step (#1230): a fake `claude-account` that keeps a registry.

`WakeProofWorld(test_case)` builds a temporary directory holding a `HOME` with the platform
manifest, an accounts directory with the chosen profile `work` (its `.claude.json` and an empty
`sessions/` registry directory), a scratch `TMPDIR`, and a `bin/` first on `PATH` with three fakes:
`systemd-run` (drops its arguments through the first `--` and runs the rest), `git` (the real git, or a hang when `FAKE_GIT_DELAY` is set) and `claude-account`. No test
support here is a `TestCase`.

The fake `claude-account` logs each argv and keeps one background session, `m1aaaaaaaaaaaaaa`, in
a state file: a launch (`run --bg`) starts a daemon, registers the session the way the client
does (a `<pid>.json` record in the profile's `sessions/`, with `procStart` and `pidDomain` that
`sessions.process_matches` accepts), runs `sprint contract` from the manager's settings
environment and goes idle. A relay (`run -p`) applies the client's rule: it delivers a message
only when sender and receiver are both bypassing or both are not, runs `sprint inbox` in the
receiver and goes idle. The `FAKE_CLIENT_*` variables of a run's environment make it fail:
`LAUNCH_FAILS`, `NOT_READY`, `NO_REGISTRY`, `STAYS_BUSY`, `LISTING_FAILS`, `RELAY_FAILS`,
`RELAY_HANGS=N` (the Nth relay hangs), `FORCE_DEFAULT_SENDER`, `HOLD_AFTER=N`, `LATE_INBOX=now|after_relay` (the same turn
calls `sprint inbox` again at once, or once the relay has returned), `SPEND_AFTER_FIRST=S` (the first delivered relay leaves `S` s of the step's phase), `FIRST_RELAY_SLOW=S` (the first
delivered relay takes `S` real seconds before it reports anything: a slow host, which spends nothing of a limit),
`LATE_REGISTER` (flag: the launch hangs like an account wrapper waiting for its client, which would register its
session in the wrapper's process group), `STOP_FAILS` and `STOP_HANGS` (a stop whose client child outlives the
wrapper's wait; the child's pid is logged in `stop_child.pid`) and `FAKE_GIT_DELAY` (flag: the checkout's `git`
hangs). A hang lasts until the proof child cuts it; `FAKE_HANG_DELAY=S` makes every hang wait `S` real seconds
before it asks to be cut: the slow host that spent a limit in real time before the fake's trigger was read.
`FAKE_CUT_HOLD=<argv token>:<seconds>` is the other slow host: the proof child is busy elsewhere when the request is
written. The `communicate` wrapper of a call whose args carry the token waits until `log/cut.json` exists (it never
reads or unlinks it), logs the hold in `log/held` (`WakeProofWorld.holds`), then sleeps the fixed seconds outside
`real_communicate`, and only then takes the request. A malformed `FAKE_CUT_HOLD` fails the launcher at start. A
mechanism that signals the proof child while it is held loses the signal; the handshake keeps the request until it is
taken. The hold keys on `cut.json` because both the handshake fake and the earlier SIGUSR1 fake (43fb5711e^) write it
before asking, so on either mechanism the hold starts after the request and ends after the old fake's window.

The proof child runs under a test clock and an event-driven sleep (`LAUNCHER`). The clock moves only on events:
real time adds nothing to it, so a loaded host cannot spend a limit while the fakes start and report (a `spend`
moves it to its leave point; a cut moves it past the limit it cuts). The fake `claude-account`
reports each status change, contract read, relay and inbox call on a notify fifo (`log/notify`) the moment
it happens, and the child's `bypass_proof.time.sleep` returns as soon as one arrives. When the fake decides
not to deliver (`HOLD_AFTER`, `FORCE_DEFAULT_SENDER`), not to register (`NO_REGISTRY`), not to get ready
(`NOT_READY`) or to stay busy (`STAYS_BUSY`), it reports a trigger carrying its own count of relay calls at that
moment: the sleep moves the test clock past the limit of the wait it cuts and logs `{"reason", "relay"}` in
`log/triggers.log` (`WakeProofWorld.triggers`). A `STAYS_BUSY` trigger is sticky: that manager never goes idle, so
every later wait is cut the same way.

A fake that hangs is cut by a handshake: it opens the `log/cut.ack` fifo, writes its request (`log/cut.json`: why, the
relay calls so far and which deadline) and blocks on the fifo. The proof child's `Popen.communicate` finds the
request whenever it is in, or enters, a wait on a child, moves the clock past the deadline, logs the trigger,
acknowledges on the fifo and ends the wait as the product's own timeout would, so the product kills the call's
whole group. A handshake or a quiet wait that outlasts a generous real-time bound fails loudly instead
(`log/hang_failed` makes `WakeProofWorld.run` raise).

`MANAGER_HOST` marks a test that needs a launch to succeed: the step refuses a host that cannot start managers.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from agent_tools.console import manager

from .guard_policy_world import MANIFEST, REPO_ROOT
from .test_process_wait_allowance import PROCESS_WAIT_SECONDS
from .process_liveness import process_alive

PROFILE = "work"
# The proof child's launcher: `bypass_proof.Deadline` reads a test clock (a fixed base plus an offset that only events move), and
# `bypass_proof.time.sleep` waits on the notify fifo instead of a timer. A trigger a fake reports moves the
# offset past the limit of the `_poll` wait the sleep belongs to, so the product's `_poll`, `Deadline`
# and `_bounded` logic runs unchanged.
SAFETY = PROCESS_WAIT_SECONDS  # real seconds without an event a wait tolerates before it fails loudly: a fake that never reports
LAUNCHER = """
import json, os, select, subprocess, sys, types
from agent_tools.console import bypass_proof, manager

SAFETY = @SAFETY@  # real seconds without an event a wait tolerates before it fails loudly: a fake that never reports
real_time = bypass_proof.time
base = real_time.monotonic()
offset = [0.0]
pending = [b""]
sticky = []
last_event = [real_time.monotonic()]
notify = os.open(os.environ["FAKE_WAKE_NOTIFY"], os.O_RDWR | os.O_NONBLOCK)
log_directory = os.environ["FAKE_WAKE_LOG"]


unread = []  # what the fakes reported that no sleep has acted on yet


def fail(text):
    sys.stderr.write("wake proof launcher: " + text + "\\n")
    os._exit(70)


def fail_hung(text):
    with open(os.path.join(log_directory, "hang_failed"), "a", encoding="utf-8") as handle:
        handle.write(text + "\\n")
    fail(text)


def absorb():
    # read the notify fifo: a `spend` moves the test clock on until the phase has `leave` s left; every other
    # report waits in `unread`
    while True:
        try:
            data = os.read(notify, 65536)
        except BlockingIOError:
            break
        pending[0] += data
    *lines, pending[0] = pending[0].split(b"\\n")
    for line in lines:
        if not line.strip():
            continue
        last_event[0] = real_time.monotonic()
        event = json.loads(line)
        if event.get("event") == "spend":
            offset[0] += deadlines[1].left() - event["leave"]  # until the phase has `leave` seconds left
        else:
            unread.append(event)


def clock():
    # the clock moves on events only: real elapsed time adds nothing, so host load cannot spend a limit
    absorb()
    return base + offset[0]


deadlines = []  # `wake_proof` makes the hard deadline first, then the phase's: the two a hang is cut at


class TestClockDeadline(bypass_proof.Deadline):
    def __init__(self, seconds, clock=clock):
        super().__init__(seconds, clock)
        deadlines.append(self)


def log_trigger(event):
    with open(os.path.join(log_directory, "triggers.log"), "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"reason": event["reason"], "relay": event["relay"]}) + "\\n")


def cut(event):
    limit = sys._getframe(2).f_locals.get("limit")  # the wait of the `_poll` that is sleeping
    if limit is None:  # `_poll` changed: a cut that silently did nothing would run the waits out in real time
        fail("the sleeping caller has no `limit` to cut")
    if limit.left() <= 0:
        return
    offset[0] += limit.left() + 0.001
    log_trigger(event)


def acknowledge():
    try:
        descriptor = os.open(os.path.join(log_directory, "cut.ack"), os.O_WRONLY | os.O_NONBLOCK)
    except OSError as error:
        fail("a cut has no fake waiting for its acknowledgment: " + str(error))
    try:
        os.write(descriptor, b"1")
    finally:
        os.close(descriptor)


real_communicate = subprocess.Popen.communicate
SLICE = 0.05
hold_token, _, hold_seconds = os.environ.get("FAKE_CUT_HOLD", "").rpartition(":")
if "FAKE_CUT_HOLD" in os.environ:
    try:
        malformed = not hold_token or float(hold_seconds) <= 0
    except ValueError:
        malformed = True
    if malformed:
        fail("FAKE_CUT_HOLD must be <argv token>:<seconds>, not %r" % os.environ["FAKE_CUT_HOLD"])


def hold(self):
    # FAKE_CUT_HOLD: the proof child is outside `communicate` while the request is written and the clock runs on. The
    # wait for the request only checks that it exists; it never reads or unlinks it, so whichever mechanism takes
    # the request afterwards is unaffected. A request that never comes fails loudly after SAFETY real seconds.
    path = os.path.join(log_directory, "cut.json")
    started = real_time.monotonic()
    while not os.path.exists(path):
        if real_time.monotonic() - started > SAFETY:
            fail_hung("the cut request for %s never came within %s s" % (self.args, SAFETY))
        real_time.sleep(SLICE)
    with open(os.path.join(log_directory, "held"), "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"token": hold_token, "seconds": float(hold_seconds)}) + "\\n")
    real_time.sleep(float(hold_seconds))  # a fixed delay after the request, outside `real_communicate`


def communicate(self, input=None, timeout=None):
    # a fake that hangs (log/cut.json names why and which deadline) has asked for its call to be cut and waits for
    # the acknowledgment: whenever the proof child is in, or enters, a wait on a child it finds the request, moves the
    # clock past that deadline, logs the trigger, acknowledges and ends the wait as the product's own timeout would, so
    # the product's `OutOfTime` and its kill of the call's whole group run. The request stays until it is taken.
    # The call's timeout is read on the test clock too: real seconds spent starting the child spend none of it, and a
    # child that neither ends nor asks for a cut fails loudly after SAFETY real seconds.
    if hold_token and isinstance(self.args, (list, tuple)) and hold_token in self.args:
        hold(self)
    end = None if timeout is None else clock() + timeout
    started = real_time.monotonic()
    path = os.path.join(log_directory, "cut.json")
    while True:
        try:
            with open(path, encoding="utf-8") as handle:
                event = json.load(handle)
            os.unlink(path)
        except (OSError, ValueError):
            event = None
        if event is not None:
            offset[0] += max(deadlines[0 if event["deadline"] == "hard" else 1].left(), 0) + 0.001
            log_trigger(event)
            acknowledge()
            raise subprocess.TimeoutExpired(self.args, timeout or 0)
        if end is not None and clock() >= end:
            raise subprocess.TimeoutExpired(self.args, timeout)
        if real_time.monotonic() - started > SAFETY:
            fail_hung("a wait on %s outlasted %s s with no end and no cut: the wait has no event to wait on"
                      % (self.args, SAFETY))
        try:
            return real_communicate(self, input, timeout=SLICE)
        except subprocess.TimeoutExpired:
            input = None


def sleep(seconds):
    absorb()
    if not unread and not sticky:
        if select.select([notify], [], [], seconds)[0]:
            absorb()
        elif real_time.monotonic() - last_event[0] > SAFETY:
            fail("no fake reported anything for %s s: the wait has no event to wait on" % SAFETY)
    events = unread[:]
    del unread[:]
    cuts = [event for event in events if event.get("event") == "trigger"]
    for event in cuts:
        if event.get("sticky"):
            sticky[:] = [event]
    for event in cuts or sticky:
        cut(event)


bypass_proof.Deadline = TestClockDeadline
bypass_proof.time = types.SimpleNamespace(monotonic=clock, sleep=sleep)
manager.time = types.SimpleNamespace(**{**vars(real_time), "monotonic": clock})  # the call's own timeout
subprocess.Popen.communicate = communicate
sys.exit(bypass_proof.main(['wakes', *sys.argv[1:]]))
""".replace("@SAFETY@", str(SAFETY))
MANAGER_HOST = unittest.skipUnless(manager.supported(sys.platform), manager.UNAVAILABLE_TEXT)
SESSION_ID = "m1aaaaaaaaaaaaaa"

FAKE_SYSTEMD_RUN = """#!{python}
import os
import sys

argv = sys.argv[1:]
rest = argv[argv.index("--") + 1:]
os.execvp(rest[0], rest)
"""

# What a fake that hangs runs: it opens the `cut.ack` fifo, tells the proof child (`cut.json`: why, the relay calls
# so far, which deadline) that its call is to be cut, and blocks until the proof child has acknowledged on the fifo.
# The proof child then kills this process with its group. The bounds only fail loudly: nothing waits on a timer.
HANG_BOUND = PROCESS_WAIT_SECONDS  # real seconds: a hang that is not cut within it fails loudly (`WakeProofWorld.run` raises on a hang that was not cut, so a run that returns was cut by the handshake)
HANG = """
BOUND = %d


def hang_failed(text):
    with open(os.path.join(os.environ["FAKE_WAKE_LOG"], "hang_failed"), "a", encoding="utf-8") as handle:
        handle.write(text + "\\n")
    sys.stderr.write(text + "\\n")
    os._exit(97)


def hang(reason, relay, deadline):
    log = os.environ["FAKE_WAKE_LOG"]
    delay = os.environ.get("FAKE_HANG_DELAY")
    if delay:
        time.sleep(float(delay))  # real seconds before the request, as a slow host takes: the limit is no matter to the test clock
    ack = os.path.join(log, "cut.ack")
    if not os.path.exists(ack):
        os.mkfifo(ack)
    reader = os.open(ack, os.O_RDWR | os.O_NONBLOCK)  # open before asking: the answer always has a listener
    request = os.path.join(log, "cut.json")
    with open(request + ".new", "w", encoding="utf-8") as handle:
        json.dump({"reason": reason, "relay": relay, "deadline": deadline}, handle)
    os.replace(request + ".new", request)
    if not select.select([reader], [], [], BOUND)[0]:
        hang_failed("the proof child did not cut the call of " + reason + " within " + str(BOUND) + " s")
    os.read(reader, 1)
    time.sleep(BOUND)  # cut: the proof child ends this call's group now
    hang_failed("the cut of " + reason + " did not end its call within " + str(BOUND) + " s")
""" % HANG_BOUND
RUN_TIMEOUT = 2 * PROCESS_WAIT_SECONDS  # real seconds `WakeProofWorld.run` waits for the proof child: above `SAFETY` and `HANG_BOUND`, so a hung run ends in the launcher's diagnostic, not in `TimeoutExpired`

LATE_LAUNCHER_LIFETIME = RUN_TIMEOUT  # real seconds the fake late-registration launcher stays alive: above `HANG_BOUND`, derived from the allowance

FAKE_GIT = """#!{python}
import json
import os
import select
import signal
import sys
import time
{hang}

delay = os.environ.get("FAKE_GIT_DELAY")
if delay:
    hang("slow_setup", 0, "phase")
os.execv({real!r}, ["git", *sys.argv[1:]])
"""

FAKE_CLIENT = """#!{python}
import json
import os
import select
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, {source!r})  # the verify check sets a relative PYTHONPATH the fake's cwd cannot resolve
from agent_tools.console import sessions
{hang}

LOG = Path(os.environ["FAKE_WAKE_LOG"])
STATE = Path(os.environ["FAKE_WAKE_STATE"])
ACCOUNTS = Path(os.environ["CLAUDE_ACCOUNTS_DIR"])
PROFILE = {profile!r}
SESSION_ID = {session_id!r}
BYPASS = "bypassPermissions"
NOTIFY = os.environ.get("FAKE_WAKE_NOTIFY")
argv = sys.argv[1:]


def report(event, **fields):
    # tell the proof child, through the notify fifo, what just happened; nobody listening is no matter
    if not NOTIFY:
        return
    line = json.dumps({{"event": event, **fields}}) + "\\n"
    try:
        descriptor = os.open(NOTIFY, os.O_WRONLY | os.O_NONBLOCK)
    except OSError:
        return
    try:
        os.write(descriptor, line.encode())
    except OSError:
        pass
    finally:
        os.close(descriptor)


def relays():
    path = LOG / "argv.log"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return sum(1 for line in lines if json.loads(line)[1:3] == ["run", "-p"])


def trigger(reason, sticky=False):
    # this fake has decided that what the proof waits for will not come: its wait may end now
    report("trigger", reason=reason, relay=relays(), sticky=sticky)


def load():
    return json.loads(STATE.read_text(encoding="utf-8"))


def write_atomically(path, text):
    temporary = Path(str(path) + ".tmp" + str(os.getpid()))
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def save(state):
    write_atomically(STATE, json.dumps(state))


def proc_start(pid):
    path = Path("/proc/" + str(pid) + "/stat")
    if not path.exists():
        return None
    stat = path.read_text(encoding="utf-8")
    return stat.rsplit(")", 1)[1].split()[19]


def set_status(status):
    if os.environ.get("FAKE_CLIENT_NO_REGISTRY"):
        return
    state = load()
    pid, session = state["pid"], state["session"]
    document = {{"sessionId": SESSION_ID, "cwd": session["cwd"], "pid": pid,
                "procStart": proc_start(pid), "pidDomain": sessions.own_pid_domain(),
                "status": status, "name": session["name"],
                "updatedAt": int(time.time() * 1000)}}
    target = ACCOUNTS / "profiles" / PROFILE / "sessions" / (str(pid) + ".json")
    write_atomically(target, json.dumps(document))
    report("status", status=status)


def sprint(command, env):
    subprocess.run(["/bin/sh", "-c", command], env=env, cwd=load()["session"]["cwd"],
                   capture_output=True, check=False)
    report(command)


def receiver_env():
    with open(load()["session"]["settings"], encoding="utf-8") as handle:
        return {{**os.environ, **json.load(handle)["env"]}}


if argv[:1] == ["__late"]:
    if argv[1] == "after_relay":
        os.read(int(argv[3]), 1)  # the relay holds the other end open and returns: this reads its end
    sprint("sprint inbox", json.loads(argv[2]))
    set_status("idle")
    sys.exit(0)

late_registration = argv[:1] == ["__bg"]
if late_registration:
    state = load()
    state["daemons"].append(os.getpid())
    save(state)
    hang("late_register", relays(), "phase")
    argv = argv[2:]
else:
    with open(LOG / "argv.log", "a", encoding="utf-8") as handle:
        handle.write(json.dumps(sys.argv) + "\\n")

if argv[:2] == ["run", "--bg"] and os.environ.get("FAKE_CLIENT_LATE_REGISTER") and not late_registration:
    subprocess.Popen([sys.argv[0], "__bg", os.environ["FAKE_CLIENT_LATE_REGISTER"], *argv],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)
    time.sleep({launcher_lifetime})  # outlives the child's wait for the cut (`HANG_BOUND`), so the child's request is not left without a launcher
    sys.exit(1)

if argv[:2] == ["run", "--bg"]:
    name = argv[argv.index("--name") + 1]
    settings_path = argv[argv.index("--settings") + 1]
    with open(settings_path, encoding="utf-8") as handle:
        document = json.load(handle)
    cwd = os.getcwd()
    with open(ACCOUNTS / "profiles" / PROFILE / ".claude.json", encoding="utf-8") as handle:
        entry = json.load(handle).get("projects", {{}}).get(os.path.realpath(cwd), {{}})
    first = document["env"]["PATH"].split(":")[0]
    entry_log = {{"settings": document,
                 "trusted": entry.get("hasTrustDialogAccepted") is True,
                 "sprint_executable": os.access(os.path.join(first, "sprint"), os.X_OK)}}
    with open(LOG / "launch.log", "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry_log) + "\\n")
    daemon = subprocess.Popen([sys.executable, "-c", "import signal; signal.pause()"],
                              start_new_session=True, stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    state = load()
    state["pid"] = daemon.pid
    state["daemons"].append(daemon.pid)
    state["session"] = {{"sessionId": SESSION_ID, "name": name, "settings": settings_path,
                        "cwd": cwd, "stopped": False, "removed": False}}
    save(state)
    set_status("busy")
    if os.environ.get("FAKE_CLIENT_NOT_READY"):
        trigger("not_ready")
    else:
        sprint("sprint contract", {{**os.environ, **document["env"]}})
    if os.environ.get("FAKE_CLIENT_NO_REGISTRY"):
        trigger("no_registry")
    if os.environ.get("FAKE_CLIENT_STAYS_BUSY"):
        trigger("stays_busy", sticky=True)
    else:
        set_status("idle")
    if os.environ.get("FAKE_CLIENT_LAUNCH_FAILS"):
        sys.stderr.write("launch broke\\n")
        sys.exit(1)
    sys.exit(0)

if argv == ["run", "agents", "--json", "--all"]:
    if os.environ.get("FAKE_CLIENT_LISTING_FAILS"):
        sys.stderr.write("listing broken\\n")
        sys.exit(1)
    session = load().get("session")
    rows = []
    if session is not None and not session["removed"]:
        rows.append({{"sessionId": SESSION_ID, "name": session["name"], "cwd": session["cwd"],
                     "kind": "background", "state": "idle"}})
    print(json.dumps(rows))
    sys.exit(0)

if argv[:2] == ["run", "-p"]:
    if os.environ.get("FAKE_CLIENT_RELAY_HANGS") == str(relays()):
        hang("relay_hangs", relays(), "phase")
    sender_bypass = False
    if "--permission-mode" in argv:
        sender_bypass = argv[argv.index("--permission-mode") + 1] == BYPASS
    if os.environ.get("FAKE_CLIENT_FORCE_DEFAULT_SENDER"):
        sender_bypass = False
    if os.environ.get("FAKE_CLIENT_RELAY_FAILS"):
        print("FAILED")
        sys.exit(0)
    marker = 'peer session named "'
    target = argv[-1].split(marker, 1)[1].split('"', 1)[0]
    state = load()
    session = state.get("session")
    if session is not None and session["name"] == target:
        with open(session["settings"], encoding="utf-8") as handle:
            document = json.load(handle)
        receiver_bypass = document["permissions"]["defaultMode"] == BYPASS
        held = state["deliveries"] >= int(os.environ.get("FAKE_CLIENT_HOLD_AFTER", "1000000"))
        if sender_bypass != receiver_bypass:
            trigger("default_sender")
        elif held:
            trigger("hold_after")
        if sender_bypass == receiver_bypass and not held:
            state["deliveries"] += 1
            save(state)
            env = {{**os.environ, **document["env"]}}
            set_status("busy")
            if state["deliveries"] == 1 and os.environ.get("FAKE_CLIENT_FIRST_RELAY_SLOW"):
                time.sleep(float(os.environ["FAKE_CLIENT_FIRST_RELAY_SLOW"]))  # real seconds, as a slow host spends
            sprint("sprint inbox", env)
            if state["deliveries"] == 1 and os.environ.get("FAKE_CLIENT_SPEND_AFTER_FIRST"):
                report("spend", leave=float(os.environ["FAKE_CLIENT_SPEND_AFTER_FIRST"]))
            late = os.environ.get("FAKE_CLIENT_LATE_INBOX")
            if late:
                reader, writer = os.pipe()  # `writer` closes when this relay exits: that is the event
                subprocess.Popen([sys.argv[0], "__late", late, json.dumps(env), str(reader)],
                                 start_new_session=True, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 pass_fds=[reader])
                os.close(reader)
            elif not os.environ.get("FAKE_CLIENT_STAYS_BUSY"):
                set_status("idle")
    print("SENT")
    sys.exit(0)

if argv[:2] in (["run", "stop"], ["run", "rm"]) and len(argv) == 3:
    state = load()
    session = state.get("session")
    if session is None or not SESSION_ID.startswith(argv[2]):
        sys.stderr.write("no such session\\n")
        sys.exit(1)
    if argv[1] == "stop":
        if os.environ.get("FAKE_CLIENT_STOP_HANGS"):
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
            (LOG / "stop_child.pid").write_text(str(child.pid), encoding="utf-8")
            hang("stop_hangs", relays(), "hard")
            child.wait()
        if os.environ.get("FAKE_CLIENT_STOP_FAILS"):
            sys.stderr.write("cannot stop\\n")
            sys.exit(1)
        try:
            os.kill(state["pid"], signal.SIGTERM)
        except ProcessLookupError:
            pass
        session["stopped"] = True
    else:
        session["removed"] = True
    save(state)
    sys.exit(0)

sys.stderr.write("fake claude-account: unsupported\\n")
sys.exit(1)
"""


def _executable(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


class WakeProofWorld:
    def __init__(self, test_case: unittest.TestCase, *, systemd_run: bool = True) -> None:
        tmp = tempfile.TemporaryDirectory()
        test_case.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.home = self.tmp / "home"
        (self.home / ".agents/share").mkdir(parents=True)
        shutil.copy(MANIFEST, self.home / ".agents/share/platform-manifest.json")
        self.accounts = self.tmp / "accounts"
        (self.accounts / "profiles" / PROFILE / "sessions").mkdir(parents=True)
        (self.accounts / "chosen-profile").write_text(PROFILE + "\n", encoding="utf-8")
        self.trust = self.accounts / "profiles" / PROFILE / ".claude.json"
        self.trust.write_text('{"projects": {}}', encoding="utf-8")
        self.scratch = self.tmp / "scratch"
        self.scratch.mkdir()
        self.log = self.tmp / "log"
        self.log.mkdir()
        os.mkfifo(self.log / "notify")
        self.state_file = self.tmp / "state.json"
        self.state_file.write_text(json.dumps({"daemons": [], "deliveries": 0}), encoding="utf-8")
        real_git = shutil.which("git")
        if real_git is None:
            raise AssertionError("git is not on PATH; the wake proof world needs it")
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        if systemd_run:
            _executable(self.bin / "systemd-run", FAKE_SYSTEMD_RUN.format(python=sys.executable))
        _executable(self.bin / "git", FAKE_GIT.format(python=sys.executable, real=real_git, hang=HANG))
        _executable(self.bin / "claude-account", FAKE_CLIENT.format(
            python=sys.executable, profile=PROFILE, session_id=SESSION_ID,
            source=str(REPO_ROOT / "python"), hang=HANG, launcher_lifetime=LATE_LAUNCHER_LIFETIME))
        self.env = {**os.environ, "HOME": str(self.home),
                    "CLAUDE_ACCOUNTS_DIR": str(self.accounts), "TMPDIR": str(self.scratch),
                    "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
                    "PYTHONPATH": str(REPO_ROOT / "python"),
                    "FAKE_WAKE_LOG": str(self.log), "FAKE_WAKE_NOTIFY": str(self.log / "notify"),
                    "FAKE_WAKE_STATE": str(self.state_file)}
        self.env.pop("CLAUDECODE", None)
        test_case.addCleanup(self.kill_daemons)

    def daemons(self) -> list[int]:
        return json.loads(self.state_file.read_text(encoding="utf-8"))["daemons"]

    def kill_daemons(self) -> None:
        for pid in self.daemons():
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def run(self, *args: str, env: dict[str, str] | None = None):
        """Run `bypass-proof wakes` as a child under an event-driven test clock and sleep and a cuttable wait on a child
        (a `python -c` launcher installs them, then calls `main`); `(exit code, report or None, stderr, seconds)`."""
        started = time.monotonic()
        done = subprocess.run(
            [sys.executable, "-c", LAUNCHER, *args],
            cwd=self.tmp, env={**self.env, **(env or {})}, capture_output=True, text=True,
            timeout=RUN_TIMEOUT)
        seconds = time.monotonic() - started
        failed = self.log / "hang_failed"
        if failed.exists():
            raise AssertionError("a hang was not cut: " + failed.read_text(encoding="utf-8").strip())
        report = json.loads(done.stdout) if done.stdout.strip() else None
        return done.returncode, report, done.stderr, seconds

    def _lines(self, name: str) -> list:
        path = self.log / name
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def argv_log(self) -> list[list[str]]:
        return self._lines("argv.log")

    def launch_log(self) -> list[dict]:
        return self._lines("launch.log")

    def triggers(self) -> list[dict]:
        """The limits a fake triggered, in order: each `{"reason", "relay"}` (the relay call it came with)."""
        return self._lines("triggers.log")

    def holds(self) -> list[dict]:
        """The holds `FAKE_CUT_HOLD` ran, in order: each `{"token", "seconds"}`, logged after the request existed."""
        return self._lines("held")

    def relay_argvs(self) -> list[list[str]]:
        return [argv for argv in self.argv_log() if argv[1:2] == ["run"] and "-p" in argv]

    def stop_child(self) -> int | None:
        path = self.log / "stop_child.pid"
        return int(path.read_text(encoding="utf-8")) if path.exists() else None

    def record(self) -> dict | None:
        path = self.home / ".agents/state/console/bypass-proof-wakes.json"
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def trust_file(self) -> Path:
        return self.trust

    def scratch_entries(self) -> list[str]:
        return sorted(entry.name for entry in self.scratch.iterdir())

    def live_daemons(self) -> list[int]:
        return [pid for pid in self.daemons() if self._running(pid)]

    @staticmethod
    def _running(pid: int) -> bool:
        return process_alive(pid)
