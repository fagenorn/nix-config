"""Subprocess streaming, process-tree inspection, stall watchdog, and orphan-safe termination."""

from __future__ import annotations

import codecs
import os
import selectors
import signal
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable


@dataclass(frozen=True)
class _DescendantSnapshot:
    pids: frozenset[int]
    cpu_seconds: float
    has_active_state: bool


def _parse_ps_time(raw: str) -> float:
    """Parse BSD/POSIX `ps` CPU time (`MM:SS.cc`, `HH:MM:SS`, `D-HH:MM:SS`) into seconds."""
    text = (raw or "").strip()
    if not text:
        return 0.0
    days = 0
    if "-" in text:
        d_part, text = text.split("-", 1)
        try:
            days = int(d_part)
        except ValueError:
            return 0.0
    parts = text.split(":")
    try:
        if len(parts) == 2:
            return days * 86400.0 + int(parts[0]) * 60.0 + float(parts[1])
        if len(parts) == 3:
            return days * 86400.0 + int(parts[0]) * 3600.0 + int(parts[1]) * 60.0 + float(parts[2])
        return float(text)
    except ValueError:
        return 0.0


def _inspect_descendant_activity(root_pid: int) -> _DescendantSnapshot | None:
    """Return a lightweight snapshot of live descendant processes under `root_pid` (by PGID or PPID)."""
    try:
        r = subprocess.run(
            ["ps", "-ax", "-o", "pid=,ppid=,pgid=,stat=,time="],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2.0,
        )
    except Exception:
        return None
    if r.returncode != 0:
        return None

    rows: list[tuple[int, int, int, str, float]] = []
    children_by_ppid: dict[int, list[int]] = {}
    by_pid: dict[int, tuple[int, int, str, float]] = {}
    for line in r.stdout.splitlines():
        parts = line.split()
        if len(parts) < 5:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
            pgid = int(parts[2])
        except ValueError:
            continue
        stat = parts[3]
        cpu = _parse_ps_time(parts[4])
        rows.append((pid, ppid, pgid, stat, cpu))
        children_by_ppid.setdefault(ppid, []).append(pid)
        by_pid[pid] = (ppid, pgid, stat, cpu)

    # Walk both the process group (pgid == root_pid) and the PPID tree rooted at root_pid.
    seen: set[int] = {root_pid}
    queue: list[int] = [root_pid]
    for pid, _ppid, pgid, _stat, _cpu in rows:
        if pgid == root_pid and pid not in seen:
            seen.add(pid)
            queue.append(pid)
    while queue:
        cur = queue.pop()
        for child in children_by_ppid.get(cur, ()):
            if child not in seen:
                seen.add(child)
                queue.append(child)
    seen.discard(root_pid)

    live_pids: set[int] = set()
    total_cpu = 0.0
    has_active = False
    for pid in seen:
        info = by_pid.get(pid)
        if not info:
            continue
        _ppid, _pgid, stat, cpu = info
        lead = stat[:1].upper()
        if lead in ("Z", "T"):
            continue
        live_pids.add(pid)
        total_cpu += cpu
        if lead in ("R", "U", "D"):
            has_active = True

    return _DescendantSnapshot(
        pids=frozenset(live_pids),
        cpu_seconds=total_cpu,
        has_active_state=has_active,
    )


def _is_watchdog_termination(rc: int, stderr_text: str) -> bool:
    """True when `_spawn_and_stream` itself terminated the subprocess due to cancel, stall, or timeout."""
    if rc == -15 and stderr_text == "Stopped by user":
        return True
    if rc == -9 and (stderr_text.startswith("Stalled (") or stderr_text.startswith("Timed out after ")):
        return True
    return False


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _kill_process_tree(
    proc: subprocess.Popen[Any] | None = None,
    *,
    root_pid: int | None = None,
    extra_pids: set[int] | None = None,
    grace_seconds: float = 3.0,
) -> None:
    """Terminate a process group and all snapshotted descendants, escalating survivors to SIGKILL."""
    pid = root_pid if root_pid is not None else (proc.pid if proc is not None else 0)
    if pid <= 0:
        return

    snap = _inspect_descendant_activity(pid)
    desc_pids: set[int] = set(snap.pids) if snap else set()
    if extra_pids:
        desc_pids.update(p for p in extra_pids if p > 0 and p != pid)

    # 1. Send SIGTERM to process group AND snapshotted descendants (including detached sessions)
    try:
        os.killpg(pid, signal.SIGTERM)
    except Exception:
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass
    for dpid in list(desc_pids):
        try:
            os.kill(dpid, signal.SIGTERM)
        except Exception:
            pass

    # 2. Wait up to grace_seconds for both leader AND all tracked descendants to exit.
    # Poll _pid_is_alive every 50ms and throttle `ps -ax` rescans to ~0.5s to avoid a fork storm.
    deadline = time.monotonic() + max(0.0, grace_seconds)
    last_ps_check = time.monotonic()
    while time.monotonic() < deadline:
        leader_alive = proc.poll() is None if proc is not None else _pid_is_alive(pid)
        now = time.monotonic()
        if (now - last_ps_check) >= 0.5:
            last_ps_check = now
            fresh = _inspect_descendant_activity(pid)
            if fresh is not None:
                desc_pids = {p for p in desc_pids if _pid_is_alive(p)} | set(fresh.pids)
        desc_alive = any(_pid_is_alive(dpid) for dpid in desc_pids)
        if not leader_alive and not desc_alive:
            break
        time.sleep(0.05)

    # 3. Always escalate surviving leader/PGID/descendants to SIGKILL even if leader already exited
    fresh = _inspect_descendant_activity(pid)
    if fresh is not None:
        desc_pids = {p for p in desc_pids if _pid_is_alive(p)} | set(fresh.pids)
    try:
        os.killpg(pid, signal.SIGKILL)
    except Exception:
        pass
    for dpid in list(desc_pids):
        try:
            os.kill(dpid, signal.SIGKILL)
        except Exception:
            pass
    if proc is not None and proc.poll() is None:
        try:
            proc.kill()
        except Exception:
            pass
    if proc is not None:
        try:
            proc.wait(timeout=1.0)
        except Exception:
            pass


def _spawn_and_stream(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout_seconds: int,
    on_line: Callable[[str], None],
    cancel_event: threading.Event | None = None,
    proc_holder: dict[str, Any] | None = None,
    stdin_text: str | None = None,
    idle_timeout_seconds: int | float = 300,
    tool_idle_timeout_seconds: int | float = 720,
    active_tool_idle_timeout_seconds: int | float = 1500,
    is_tool_active: Callable[[], bool] | None = None,
    descendant_probe_interval: float | None = None,
    stall_consecutive_probes: int = 5,
    eof_grace_seconds: float = 5.0,
    max_stderr_bytes: int = 65536,
) -> tuple[int, str, float]:
    t0 = time.monotonic()
    last_activity = t0
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        env=env,
        stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
        start_new_session=True,
    )
    if proc_holder is not None:
        proc_holder["proc"] = proc

    def _is_tool_running() -> bool:
        if is_tool_active is None:
            return False
        try:
            return bool(is_tool_active())
        except Exception:
            return False

    stderr_cap = max(4096, int(max_stderr_bytes))
    stderr_lock = threading.Lock()
    stderr_chunks: deque[str] = deque()
    stderr_size = 0
    done_reading = threading.Event()
    abort_reading = threading.Event()

    def _append_stderr(text: str) -> None:
        nonlocal stderr_size
        if not text:
            return
        chunk = text[-stderr_cap:] if len(text) > stderr_cap else text
        with stderr_lock:
            stderr_chunks.append(chunk)
            stderr_size += len(chunk)
            while stderr_size > stderr_cap and len(stderr_chunks) > 1:
                stderr_size -= len(stderr_chunks.popleft())

    def _read_stderr() -> None:
        nonlocal last_activity
        assert proc.stderr is not None
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        err_fd = proc.stderr.fileno()
        sel = selectors.DefaultSelector()
        try:
            sel.register(err_fd, selectors.EVENT_READ)
            drain_deadline: float | None = None
            while True:
                if done_reading.is_set() and drain_deadline is None:
                    drain_deadline = time.monotonic() + 0.5
                timeout = 0.1 if done_reading.is_set() else 0.2
                events = sel.select(timeout=timeout)
                if not events:
                    if done_reading.is_set():
                        break
                    continue
                try:
                    raw = os.read(err_fd, 4096)
                except OSError:
                    break
                if not raw:
                    break
                # Only treat stderr as liveness while a tool is actively running;
                # repetitive stderr spam during non-tool turns must not keep hung turns alive.
                if _is_tool_running():
                    last_activity = time.monotonic()
                _append_stderr(decoder.decode(raw, final=False))
                if drain_deadline is not None and time.monotonic() >= drain_deadline:
                    break
            tail = decoder.decode(b"", final=True)
            if tail:
                _append_stderr(tail)
        except Exception:
            pass
        finally:
            try:
                sel.close()
            except Exception:
                pass

    err_thread = threading.Thread(target=_read_stderr, daemon=True)
    err_thread.start()

    stdin_thread: threading.Thread | None = None
    if stdin_text is not None and proc.stdin is not None:
        def _write_stdin() -> None:
            assert proc.stdin is not None
            try:
                data = stdin_text.encode("utf-8", errors="replace")
                view = memoryview(data)
                while view:
                    written = proc.stdin.write(view)
                    if not written:
                        break
                    view = view[written:]
                proc.stdin.flush()
            except Exception:
                pass
            finally:
                try:
                    proc.stdin.close()
                except Exception:
                    pass

        stdin_thread = threading.Thread(target=_write_stdin, daemon=True)
        stdin_thread.start()

    desc_lock = threading.Lock()
    captured_descendants: set[int] = set()
    kill_lock = threading.Lock()

    def _kill_proc_group() -> None:
        with kill_lock:
            with desc_lock:
                extra = set(captured_descendants)
            _kill_process_tree(proc, extra_pids=extra, grace_seconds=3.0)

    timed_out = False
    stalled_seconds = 0
    cancelled = False

    def _watchdog() -> None:
        nonlocal timed_out, stalled_seconds, cancelled
        deadline = t0 + timeout_seconds
        seen_activity = last_activity
        last_snap: _DescendantSnapshot | None = None
        last_probe_ts = 0.0
        consecutive_idle_probes = 0
        prev_tool_active = False
        exited_at: float | None = None
        required_idle_probes = max(1, int(stall_consecutive_probes))

        while not done_reading.is_set():
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                _kill_proc_group()
                abort_reading.set()
                return
            now = time.monotonic()
            # Keep watchdog alive after leader exits until stdout hits EOF;
            # kill surviving descendants holding stdout open after grace period, then abort reader
            # so detached (setsid/start_new_session) grandchildren in other PGIDs cannot deadlock us.
            if proc.poll() is not None:
                if exited_at is None:
                    exited_at = now
                elif (now - exited_at) >= max(0.1, float(eof_grace_seconds)):
                    _kill_proc_group()
                    abort_reading.set()
                    return
                done_reading.wait(timeout=0.1)
                continue

            if now > deadline:
                timed_out = True
                _kill_proc_group()
                abort_reading.set()
                return
            if last_activity != seen_activity:
                seen_activity = last_activity
                last_snap = None
                last_probe_ts = 0.0
                consecutive_idle_probes = 0
                with desc_lock:
                    captured_descendants.clear()
            tool_active = _is_tool_running()
            if tool_active != prev_tool_active:
                prev_tool_active = tool_active
                last_snap = None
                last_probe_ts = 0.0
                consecutive_idle_probes = 0
                with desc_lock:
                    captured_descendants.clear()
            idle_limit = tool_idle_timeout_seconds if tool_active else idle_timeout_seconds
            idle_elapsed = now - last_activity
            if idle_limit > 0 and idle_elapsed >= idle_limit:
                if not tool_active:
                    # Strictly gate descendant-activity extension on tool_active == True
                    # so idle MCP/LSP children cannot keep hung non-tool turns alive.
                    if proc.poll() is None:
                        stalled_seconds = max(1, int(idle_elapsed))
                        _kill_proc_group()
                        abort_reading.set()
                        return
                    continue
                active_ceiling = max(idle_limit, active_tool_idle_timeout_seconds)
                if idle_elapsed >= active_ceiling:
                    if proc.poll() is None:
                        stalled_seconds = max(1, int(idle_elapsed))
                        _kill_proc_group()
                        abort_reading.set()
                        return
                    continue
                probe_interval = (
                    descendant_probe_interval
                    if descendant_probe_interval is not None
                    else max(0.4, min(5.0, idle_limit * 0.25))
                )
                if last_snap is None and (last_probe_ts == 0.0 or (now - last_probe_ts) >= probe_interval):
                    snap = _inspect_descendant_activity(proc.pid)
                    if snap is None:
                        # Transient `ps -ax` timeout under heavy CPU load: count conservatively
                        # toward stall_consecutive_probes instead of SIGKILLing on a single failure.
                        consecutive_idle_probes += 1
                        last_probe_ts = now
                        if consecutive_idle_probes >= required_idle_probes:
                            if proc.poll() is None:
                                stalled_seconds = max(1, int(idle_elapsed))
                                _kill_proc_group()
                                abort_reading.set()
                                return
                            continue
                    elif not snap.pids:
                        if proc.poll() is None:
                            stalled_seconds = max(1, int(idle_elapsed))
                            _kill_proc_group()
                            abort_reading.set()
                            return
                        continue
                    else:
                        with desc_lock:
                            captured_descendants.clear()
                            captured_descendants.update(snap.pids)
                        last_snap = snap
                        last_probe_ts = now
                        consecutive_idle_probes = 0
                elif last_snap is not None and (now - last_probe_ts) >= probe_interval:
                    snap = _inspect_descendant_activity(proc.pid)
                    if snap is None:
                        consecutive_idle_probes += 1
                        last_probe_ts = now
                        if consecutive_idle_probes >= required_idle_probes:
                            if proc.poll() is None:
                                stalled_seconds = max(1, int(idle_elapsed))
                                _kill_proc_group()
                                abort_reading.set()
                                return
                            continue
                    elif not snap.pids:
                        if proc.poll() is None:
                            stalled_seconds = max(1, int(idle_elapsed))
                            _kill_proc_group()
                            abort_reading.set()
                            return
                        continue
                    else:
                        with desc_lock:
                            captured_descendants.clear()
                            captured_descendants.update(snap.pids)
                        making_progress = (
                            snap.has_active_state
                            or (snap.cpu_seconds > last_snap.cpu_seconds + 1e-6)
                            or (snap.pids != last_snap.pids)
                        )
                        if making_progress:
                            consecutive_idle_probes = 0
                            last_snap = snap
                            last_probe_ts = now
                        else:
                            consecutive_idle_probes += 1
                            last_snap = snap
                            last_probe_ts = now
                            if consecutive_idle_probes >= required_idle_probes:
                                if proc.poll() is None:
                                    stalled_seconds = max(1, int(idle_elapsed))
                                    _kill_proc_group()
                                    abort_reading.set()
                                    return
                                continue
            done_reading.wait(timeout=0.25)

    wd_thread = threading.Thread(target=_watchdog, daemon=True)
    wd_thread.start()

    assert proc.stdout is not None
    out_sel = selectors.DefaultSelector()
    try:
        out_fd = proc.stdout.fileno()
        out_sel.register(out_fd, selectors.EVENT_READ)
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        buf = ""
        while True:
            if abort_reading.is_set() or (cancel_event is not None and cancel_event.is_set()):
                break
            events = out_sel.select(timeout=0.15)
            if not events:
                if abort_reading.is_set() or (cancel_event is not None and cancel_event.is_set()):
                    break
                continue
            try:
                raw = os.read(out_fd, 8192)
            except OSError:
                break
            if not raw:
                break
            last_activity = time.monotonic()
            buf += decoder.decode(raw, final=False)
            while "\n" in buf:
                raw_line, buf = buf.split("\n", 1)
                line = raw_line.rstrip("\r")
                if line:
                    try:
                        on_line(line)
                    except Exception:
                        pass
        if not abort_reading.is_set() and not (cancel_event is not None and cancel_event.is_set()):
            tail = buf + decoder.decode(b"", final=True)
            if tail:
                for raw_line in tail.splitlines():
                    line = raw_line.rstrip("\r\n")
                    if line:
                        try:
                            on_line(line)
                        except Exception:
                            pass
    except BaseException:
        _kill_proc_group()
        try:
            if proc.stdout:
                proc.stdout.close()
        except Exception:
            pass
        raise
    finally:
        try:
            out_sel.close()
        except Exception:
            pass
        done_reading.set()
        wd_thread.join(timeout=5.0)
        if cancel_event is not None and cancel_event.is_set() and not cancelled:
            cancelled = True
            _kill_proc_group()
        try:
            if proc.stdout:
                proc.stdout.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            _kill_proc_group()
            try:
                proc.wait(timeout=2)
            except Exception:
                pass
        except Exception:
            pass
        err_thread.join(timeout=2)
        if err_thread.is_alive():
            _kill_proc_group()
            err_thread.join(timeout=1)
        if stdin_thread is not None:
            stdin_thread.join(timeout=2)
        # Never call proc.stderr.close() while err_thread is still alive (CPython I/O lock deadlock).
        if proc.stderr and not err_thread.is_alive():
            try:
                proc.stderr.close()
            except Exception:
                pass
        if proc_holder is not None:
            proc_holder.pop("proc", None)

    dur = time.monotonic() - t0
    with stderr_lock:
        stderr_text = "".join(stderr_chunks).strip()
    if cancelled or (cancel_event is not None and cancel_event.is_set()):
        return -15, "Stopped by user", dur
    if stalled_seconds:
        return -9, f"Stalled (no activity for {stalled_seconds}s)", dur
    if timed_out:
        return -9, f"Timed out after {timeout_seconds}s", dur
    return proc.returncode, stderr_text, dur
