"""Running one agent_tools module from another as a child process (parent D16).

A packaged module that runs a packaged sibling builds that child's argv here
and nowhere else. The child runs under this process's own interpreter, so an
installed launcher's child uses the same store environment, and therefore the
same package, as its parent.

A platform command is run from its command row (`lib/agent-tools.nix`), which
names a Python module or `dotnet`. `platform_argv` builds that argv: the
installed package's `bin/<name>` launcher when running from an installed
package, else the .NET tool named by `AGENT_TOOLS_DOTNET` for a `dotnet` row,
else the Python sibling. A `dotnet` row in a source checkout without
`AGENT_TOOLS_DOTNET` raises `DotnetToolUnset`; no default path is guessed.
"""

import os
import sys
from collections.abc import Mapping
from pathlib import Path


class DotnetToolUnset(RuntimeError):
    """A `dotnet` command row ran from a source checkout with no `AGENT_TOOLS_DOTNET`."""


def sibling_argv(module: str) -> list[str]:
    """argv that runs agent_tools.<module> under this interpreter, isolated iff we are.

    `module` is the dotted path under agent_tools, such as `project_contract.resolve_project`.
    """
    return [sys.executable, *(["-I"] if sys.flags.isolated else []), "-m", f"agent_tools.{module}"]


def platform_argv(name: str, row: str, environ: Mapping[str, str] = os.environ) -> list[str]:
    """argv that runs platform command `name` from its command row value `row`.

    In an installed package (`AGENT_PLATFORM_ROOT` is `<package>/share/agent-platform`
    and `<package>/bin/<name>` is an executable) it is that launcher.
    Otherwise a `dotnet` row is `[AGENT_TOOLS_DOTNET, name]`, and raises
    `DotnetToolUnset` when that is unset or empty; any other row is
    `sibling_argv(row)`.
    """
    root = Path(environ.get("AGENT_PLATFORM_ROOT", ""))
    if root.name == "agent-platform" and root.parent.name == "share":  # the installed layout, not a source manifest
        launcher = root.parent.parent / "bin" / name
        if launcher.is_file() and os.access(launcher, os.X_OK):
            return [str(launcher)]
    if row == "dotnet":
        tool = environ.get("AGENT_TOOLS_DOTNET", "")
        if not tool:
            raise DotnetToolUnset(
                f"command {name!r} is a dotnet row but AGENT_TOOLS_DOTNET is not set")
        return [tool, name]
    return sibling_argv(row)
