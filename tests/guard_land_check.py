"""The land check's stand-ins for the lifecycle guard suites (test support, not a test file).

`write_land_bin` writes the script `--land-bin` names: it runs the source `forge-claim land permit`
with the guard's arguments, optionally with a stand-in `gh` first on PATH. `write_land_gh` writes that
`gh`; `LAND_GH_SCRIPT` answers only the reads `land permit` makes, from `FAKE_LAND_REFS` (a JSON object
of full ref name to sha) and `FAKE_LAND_NOW` (the forge clock, unix seconds). It carries no ref prefix
of its own: it serves whatever names the test puts in `FAKE_LAND_REFS`, read from the request path
percent-decoded as the forge reads it. `FAKE_LAND_MODE=fail` answers
every call with an HTTP 500, `hang` writes its pid to `FAKE_LAND_PIDFILE` and sleeps.
`land_merge_cases(now)` is the suite's table of merge rows: each `(name, command, env, line)` is one
merge command, the stand-in's environment and the expected one-line refusal.
"""
import json
import sys
from pathlib import Path

from agent_tools.claims import forge_land_lock as land_lock

REPO_ROOT = Path(__file__).resolve().parents[1]

LAND_GH_SCRIPT = '''
import email.utils
import json
import os
import sys
import time
import urllib.parse

argv = sys.argv[1:]
mode = os.environ.get("FAKE_LAND_MODE", "")
if mode == "fail":
    print("gh: Server Error (HTTP 500)", file=sys.stderr)
    raise SystemExit(1)
if mode == "hang":
    with open(os.environ["FAKE_LAND_PIDFILE"], "w", encoding="utf-8") as stream:
        stream.write(str(os.getpid()))
    time.sleep(30)
refs = json.loads(os.environ.get("FAKE_LAND_REFS", "{}"))


def entry(name):
    return {"ref": name, "object": {"sha": refs[name]}}


if argv == ["api", "--include", "rate_limit"]:
    now = int(os.environ.get("FAKE_LAND_NOW", time.time()))
    print("HTTP/2.0 200 OK\\ndate: " + email.utils.formatdate(now, usegmt=True) + "\\n\\n{}")
    raise SystemExit(0)
parts = urllib.parse.unquote(argv[1]).split("/") if len(argv) == 2 and argv[0] == "api" else []
if len(parts) > 5 and parts[0] == "repos" and parts[3] == "git":
    name = "refs/" + "/".join(parts[5:])
    if parts[4] == "ref":
        if name not in refs:
            print("gh: Not Found (HTTP 404)", file=sys.stderr)
            raise SystemExit(1)
        print(json.dumps(entry(name)))
        raise SystemExit(0)
    if parts[4] == "matching-refs":
        print(json.dumps([entry(ref) for ref in refs if ref.startswith(name)]))
        raise SystemExit(0)
print("unexpected fake land gh argv: " + repr(argv), file=sys.stderr)
raise SystemExit(64)
'''


def write_land_gh(directory: Path) -> Path:
    """`<directory>/land-gh/gh`, the stand-in `gh`; the directory that holds it is returned."""
    holder = directory / "land-gh"
    holder.mkdir(parents=True, exist_ok=True)
    gh = holder / "gh"
    gh.write_text(f"#!{sys.executable}\n" + LAND_GH_SCRIPT, encoding="utf-8")
    gh.chmod(0o755)
    return holder


def write_land_bin(directory: Path, gh_dir: Path | None = None) -> Path:
    """`<directory>/land-bin`: `forge-claim land permit` from source, one process (it execs), so the
    guard's process group holds it and the `gh` it runs; `gh_dir` is put first on PATH when given."""
    path = directory / "land-bin"
    prepend = (f"os.environ['PATH'] = {str(gh_dir)!r} + os.pathsep + os.environ.get('PATH', '')\n"
               if gh_dir is not None else "")
    path.write_text(
        f"#!{sys.executable}\nimport os\nimport sys\n"
        f"os.environ['PYTHONPATH'] = {str(REPO_ROOT / 'python')!r}\n"
        f"{prepend}"
        "os.execv(sys.executable, [sys.executable, '-m', 'agent_tools.claims.forge_claim',"
        " 'land', 'permit', *sys.argv[1:]])\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def land_merge_cases(now: int) -> list[tuple[str, str, dict[str, str], str | None]]:
    """The suite's merge rows: `(name, command, env, line)`. `line` is None for a land-check failure,
    "" for an admitted merge, else the exact one-line refusal without its newline."""
    head, other = "d4d9acc0505c73305b3e0ced029db43100bc0e8a", "e" * 40
    merge = f"gh pr merge 1 --repo fagenorn/nix-config --merge --match-head-commit {head} --delete-branch"
    unpinned = "gh pr merge 1 --repo fagenorn/nix-config --merge --delete-branch"
    lock, limit = land_lock.lock_ref("main"), land_lock.LEASE_LAPSE - land_lock.MERGE_MARGIN

    def lease(pr, sha, ago):
        return land_lock.lease_prefix("main") + f"{now - ago}-{pr}-{now - ago}", sha

    def refs(*pairs, mode=""):
        return {"FAKE_LAND_REFS": json.dumps(dict(pairs)), "FAKE_LAND_NOW": str(now), "FAKE_LAND_MODE": mode}

    at_lock = f"the land lock {lock} is at {other[:7]}, not at the head {head[:7]} of pull request 1"
    refused = "lifecycle guard: unsafe merge: the PR does not hold the land lease: "
    return [
        ("taken over", merge, refs((lock, other), lease(9, other, 0)),
         refused + at_lock + "; pull request 9 holds it under a lease"),
        ("lock elsewhere", merge, refs((lock, other)), refused + at_lock),
        ("lease at another head", merge, refs((lock, head), lease(1, other, 9)),
         refused + f"the newest land lease of pull request 1 is at {other[:7]}, not at its head {head[:7]}"),
        ("lease lapsed", merge,
         refs((lock, head), (land_lock.lease_prefix("main") + f"{now - 900}-1-{now - limit}", head)),
         refused + f"the newest land lease of pull request 1 last beat {limit} s ago, "
                   f"and a merge needs a beat under {limit} s"),
        ("no lease of its own beside another's", merge, refs((lock, head), lease(9, head, 0)),
         refused + f"pull request 1 has no land lease of its own, and pull request 9 holds the lock at "
                   f"{head[:7]} under a lease"),
        ("unpinned under a lock", unpinned, refs((lock, head)),
         refused + f"the land lock {lock} is held, so the merge must carry --match-head-commit {head}"),
        ("forge failure", merge, refs((lock, head), mode="fail"), None),
        ("no lock", merge, refs(), ""),
        ("no lock, unpinned", unpinned, refs(), ""),
        ("holder with no lease", merge, refs((lock, head)), ""),
        ("holder with a fresh lease", merge, refs((lock, head), lease(1, head, 0)), ""),
    ]
