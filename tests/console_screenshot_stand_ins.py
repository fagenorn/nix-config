"""Stand-ins for the console screenshots (tests/console_screenshots.py): an issue tracker that answers the
titles of the `live-several` issues, the states of the `stopped-runs` and `project-run-lines` issues, and the HTTP client of a guest door.

This module imports nothing from `agent_tools`, so the screenshots can run it beside the base commit's
`python/` and draw the before picture: `title_kwargs`, `poll_titles`, `state_kwargs` and `poll_issue_states` do nothing when the console they are
given has no such read, and the stand-in tracker lives here rather than in the console. Every desk and Spend
shot names `SCREENSHOT_HOST` in the top bar, and a base console without `host_name` names none, which gives the
before pictures.
"""
import http.client
import inspect
import socket
import struct
import zlib
from pathlib import Path

from .console_screenshot_run_lines import ISSUES as RUN_LINE_ISSUES

TITLES = {21: "Keep the theme after a reload", 22: "Save the settings in one click",
          23: "Show which settings changed", 24: "Undo a settings change",
          31: "Import a large file in parts", 32: "Skip rows already imported",
          41: "Resume an upload after a drop", 42: "Show the upload's progress"}
SCREENSHOT_HOST = "eleven-m5"
# The `stopped-runs` state's runs: the tracker reads the first closed, the second open.
CLOSED_ISSUE, OPEN_ISSUE, UNKNOWN_ISSUE = 21, 22, 23
# The `project-run-lines` state's runs (#2453): the tracker reads every one of their issues open.
STATES = {CLOSED_ISSUE: True, OPEN_ISSUE: False, **{issue: False for issue in RUN_LINE_ISSUES}}


def title_reader(slug: str, numbers, *, cancelled) -> dict[int, str]:
    """The titles of `numbers` this stand-in tracker knows, whatever the repository."""
    return {number: TITLES[number] for number in numbers if number in TITLES}


def title_kwargs(constructor) -> dict:
    """The constructor argument that gives a console its titles read, only when `constructor` takes one."""
    if "title_reader" in inspect.signature(constructor).parameters:
        return {"title_reader": title_reader}
    return {}


def state_reader(slug: str, numbers, *, cancelled) -> dict[int, bool]:
    """Number to True when closed, False when open, for the issues this stand-in tracker knows, any repository."""
    return {number: STATES[number] for number in numbers if number in STATES}


def state_kwargs(constructor) -> dict:
    """The constructor argument that gives a console its issue states read, only when `constructor` takes one."""
    if "state_reader" in inspect.signature(constructor).parameters:
        return {"state_reader": state_reader}
    return {}


def solid_png(colour: tuple[int, int, int], width: int = 96, height: int = 60) -> bytes:
    """A small RGB PNG of one colour, so a picture gallery has something to draw."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    row = b"\x00" + bytes(colour) * width
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(row * height)) + chunk(b"IEND", b""))


def host_kwargs(constructor) -> dict:
    """The constructor argument that names the serving host, only when `constructor` takes one."""
    if "host_name" in inspect.signature(constructor).parameters:
        return {"host_name": SCREENSHOT_HOST}
    return {}


def poll_titles(service) -> None:
    """One titles read of `service`, only when it has one."""
    if hasattr(service, "poll_titles"):
        service.poll_titles()


def poll_issue_states(service) -> None:
    """One issue states read of `service`, only when it has one."""
    if hasattr(service, "poll_issue_states"):
        service.poll_issue_states()


class UnixHTTPConnection(http.client.HTTPConnection):
    """An HTTP client of a guest door that is a Unix socket at `path`."""

    def __init__(self, path: str | Path, timeout: float = 5):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._path)


def door_connection(door: str | tuple[str, int], timeout: float) -> http.client.HTTPConnection:
    """A client of `door`: a socket path (the branch's guest door) or an address (the base commit's)."""
    if isinstance(door, str):
        return UnixHTTPConnection(door, timeout)
    return http.client.HTTPConnection(*door, timeout=timeout)
