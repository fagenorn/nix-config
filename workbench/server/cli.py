"""CLI entry point for Workbench server."""

from __future__ import annotations

import argparse
import signal
import sys
import threading
from pathlib import Path

from .api import WorkbenchApp, WorkbenchServer
from .backends import BackendRegistry
from .db import Database
from .projects import seed_from_legacy_fleet
from .runner import TaskRunner


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="workbench", description="Model-agnostic, zero-bureaucracy Agent Console.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=27184, help="Bind port (default: 27184)")
    parser.add_argument("--unix-socket", default="", help="Optional Unix socket path for Tailscale Serve")
    parser.add_argument("--data-dir", default=str(Path.home() / ".workbench"), help="State directory (SQLite DB, worktrees, uploads)")
    parser.add_argument(
        "--static-dir",
        default=str(Path(__file__).resolve().parent.parent / "web" / "dist"),
        help="Built frontend static files directory",
    )
    args = parser.parse_args(argv)

    data_dir = Path(args.data_dir).expanduser().resolve()
    data_dir.mkdir(parents=True, exist_ok=True)

    db = Database(data_dir / "workbench.db")
    seed_from_legacy_fleet(db)
    backends = BackendRegistry()
    runner = TaskRunner(db, backends, data_dir)
    app = WorkbenchApp(
        db=db,
        backends=backends,
        runner=runner,
        static_dir=Path(args.static_dir).expanduser().resolve(),
        data_dir=data_dir,
    )
    server = WorkbenchServer(
        app,
        host=args.host,
        port=args.port,
        unix_socket=Path(args.unix_socket).expanduser().resolve() if args.unix_socket else None,
    )
    stop_ev = threading.Event()

    def _sig(_signum: int, _frame: object) -> None:
        stop_ev.set()

    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)

    try:
        server.start()

        resumed = runner.resume_interrupted()
        if resumed:
            print(f"Resumed {len(resumed)} in-flight task(s): {', '.join(resumed)}", flush=True)

        print(f"Swarm listening on http://{args.host}:{server.port}", flush=True)
        if args.unix_socket:
            print(f"Swarm Unix socket: {args.unix_socket}", flush=True)

        while not stop_ev.is_set():
            stop_ev.wait(timeout=1.0)
    finally:
        print("Shutting down Workbench...", flush=True)
        server.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
