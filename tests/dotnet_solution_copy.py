"""The scratch copy of the .NET solution that the tools-path test builds in.

It lives outside the test files so that the fail proof, which keeps every test file as it
is when it removes a change, runs the old copy behaviour in its run without the change.
A run inside the copy sets the environment `copy_solution` returns (`TMPDIR` inside the
copy), so what `dotnet` writes to its temporary directory is removed with the copy.
Run: just test-files tests/test_dotnet_solution_copy.py
"""

import os
import shutil
from pathlib import Path

FIXTURES = (Path("tests/fixtures/forge-issue-dependencies.json"),
            Path("tests/fixtures/forge-markers-grammar.json"),
            Path("tests/fixtures/owner-action-prompts.json"),
            Path("tests/fixtures/claims-parity/forge-claim.json"),
            Path("tests/fixtures/fleet-registry-cases.json"),
            Path("python/agent_tools/delivery/command_verdicts.json"))
LEFT_OUT = ("bin", "obj", ".devenv", ".direnv")


def copy_tree(source, destination):
    """Copy `source` into `destination`, leaving out `LEFT_OUT` at every depth.

    A folder link is copied as a link and never followed; a file link is copied as the
    file it points to, as `shutil.copytree` copies it by default.
    """
    destination.mkdir()
    for entry in sorted(os.scandir(source), key=lambda found: found.name):
        if entry.name in LEFT_OUT:
            continue
        target = destination / entry.name
        if entry.is_symlink() and entry.is_dir():
            os.symlink(os.readlink(entry.path), target, target_is_directory=True)
        elif entry.is_dir():
            copy_tree(Path(entry.path), target)
        else:
            shutil.copy2(entry.path, target)


def copy_solution(source_root, destination):
    """Copy the solution and the files its tests read, leaving out every `bin`, `obj` and tool state.

    A folder link is copied as a link, never followed, and `.devenv` and `.direnv` are left
    out, so the Nix store content behind `dotnet/.devenv` never reaches the scratch copy.
    A file link is copied as the file it points to.

    The solution tests find the guide at `../docs/guides/architecture.md` and the recorded
    forge fixture at `../tests/fixtures/forge-issue-dependencies.json` from the solution
    root, so each lands at the same relative path and a run builds clean.

    It makes `destination / ".dotnet-tmp"` and returns the environment a run inside the copy
    sets, `{"TMPDIR": <that directory>}`, so `dotnet`'s own temporary files live in the copy:
    a normal end removes them with it and a killed run leaves one directory.
    """
    if (source_root / "dotnet").is_symlink():
        raise ValueError(f"{source_root / 'dotnet'} is a folder link; the copy would follow it")
    copy_tree(source_root / "dotnet", destination / "dotnet")
    for read in (Path("docs/guides/architecture.md"), *FIXTURES):
        (destination / read).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_root / read, destination / read)
    temp = destination / ".dotnet-tmp"
    temp.mkdir()
    return {"TMPDIR": str(temp)}
