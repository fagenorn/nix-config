"""Run Workbench via `python3 -m workbench`."""

import sys
from .server.cli import main

if __name__ == "__main__":
    sys.exit(main())
