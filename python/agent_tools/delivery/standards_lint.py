"""Lint the structure of the three standards layers: the index, the globs, the ids and the caps.

Layer 0 (`the-bar.md`) and Layer 1 (`stacks/*.md`) live in the platform standards
directory; Layer 2 is the repository's `docs/standards/` directory, a README index
plus one shard per file. The lint checks shapes only: whether a rule restates a
higher layer, or is process filed as a standard, stays with the reviewer.

Usage: standards-lint --repo-root <absolute dir> [--platform-standards <absolute dir>] [--index]
The platform directory defaults to the installed platform's standards directory
(`AGENT_PLATFORM_ROOT/standards`, else `$HOME/.agents/standards`).

Exits 0 with empty stdout and stderr when clean (`--index` aside). Exits 1 with one problem per
stdout line, in this order, each `<label>: <reason>`. A platform file's label is
its path under the platform directory (`the-bar.md`, `stacks/python.md`,
`acceptance-planning.md`); a repository file's label is its path under the
repository root (`docs/standards/README.md`). Exits 2 with one stderr line
`standards-lint: <reason>` and empty stdout for a relative path, a missing
directory, a platform directory with no `the-bar.md` or a `lint` member that
runs no module; an argparse usage error exits 2 too. The lint reads no project
policy.

Checks, in output order:
1. The platform. The rule-id problems of the bar (`the-bar.md`) and of the stacks (each
   `stacks/*.md` by name) together, where a stack file with no row in the README's
   `## Rule ids` table reports `has no prefix row in README.md`; then `acceptance-planning.md`.
2. The Layer 2 index, when `docs/standards` is a directory: a missing README
   beside shards, a header with no `governs` column, a
   row naming no shard, a missing shard, or a shard an earlier row names, a
   `governs` cell that is prose, holds no code-span glob, holds a span that is no
   path glob, or one made only of `*` and `/`, and a shard with no row.
3. The Layer 2 shards: a numbered item written without its `### P<n>.` heading
   (`line <n>: no well-formed id: <line>`), and the rule-id problems of the shards together.
4. The hint files, when `.agents/knowledge/hints` is a directory: each entry by
   name that is not a regular file named in `hint_phases.HINT_FILES`.

Reason formats: `row <k> names no shard`; `row names a
missing shard <target>`; `row <k> repeats the shard <target>`; `<shard> governs
prose, not path globs: <cell>`; `<shard> governs no path glob`; `<shard> governs
`<glob>`, which is not a path glob` or `which matches every path`; `has no row in
docs/standards/README.md` and `.agents/knowledge/hints/<name>: named for no delivery
phase that reads hints`. A planning rule is a top-level `- ` item of the
`## Rules` section of `acceptance-planning.md`, found by its place and never by
the id it should carry: `line <n>: no well-formed id: <line>`, `more than one
id`, `<id> should carry the prefix R`, `<id> repeats the id`, `rule title is <n>
characters, over 100`, and `no planning rule` when the section holds none.

5. The citations, when the repository's justfile has the `agent-workflow-tests`
   recipe: each enforcer an `agent_tools.delivery.citation_lint.enforcers` reads (the
   recipe's members and the source of each module the `lint` verification command
   runs) is read, and a citation is `standard:<id>` (`agent_tools.delivery.rule_ids`).
   The problems, in enforcer then line order: `<path>: registered enforcer is
   missing`; `<path>:<line>: malformed citation standard:<token>` for a token that
   is no rule id; `<path>:<line>: cites <id>, which is in no applicable layer`. A
   `P` id resolves only against the repository's `docs/standards` shards and any
   other id only against the platform directory (the bar and the stacks), so a
   deleted rule's citation fails. Without the recipe no enforcer is registered.
   The suppression markers (`suppress-standard:<id> <reason>`, `agent_tools.delivery.rule_ids`)
   of every tracked text file are read whether or not the recipe exists (a root with no
   `.git` entry reads none, a binary file is skipped, a root `git` cannot list exits 2),
   and each marker naming an id resolves as a citation does; one naming an id in no
   applicable layer is a problem after every enforcer problem, in file then line order:
   `<path>:<line>: suppresses <id>, which is in no applicable layer`, reasoned or bare.
   A marker naming no id is no problem here. `lint(repo, platform)`, which the conformance
   check runs, returns the first four checks and these suppression problems (the checks that
   need no enforcer), so every caller fails an unknown id.
6. The B26 enforcer of rule `standard:B26`, which only the never-rise check
   (`never_rise_enforcers`) runs and which reports and never fails: `lint` and this command
   never judge it. A path of the snapshot whose routed set (`routing.single_path_bytes`: the
   bar, its stack and project shards and its areas' decision index) is over 24,576 bytes is a
   violation `B26 <path>:1` whose measure is those bytes, so a path already over on the merge
   base reports when it grows. A snapshot with no path reads nothing; a platform standards
   directory with no bar, or a routed stack shard it lacks, raises `EnforcerFailed`, as does
   a project or build file that is not well-formed XML. The same enforcer reports the size
   measures the lint once failed, one violation per file and measure `kind`, its measure the
   size: `shard` (a Layer 2 shard, or a platform `the-bar.md` or `stacks/*.md` shard of the
   snapshot, over 8192 bytes), `heading` (the longest heading over 100 characters, at its
   line), `index` (`docs/standards/README.md` over 40 lines), `hint` (a hint file over 60
   lines), `map` (the context map over `context_map_lint.MAP_BUDGET` lines) and `area` (an
   area file the map links over its front-matter `budget:` lines). The enforcer's `size` of a
   path and kind is that measure at the merge base, over or under its cap, so a first crossing
   reads `8188->8230` and not `0->8230`.

With `--index` the problems still print and set exit status 1, and the rule index
follows them on stdout, computed on the run and written to no file: for each rule
(the bar, the stacks by filename, then the project shards by filename, each in
heading order) `<id>. <title>` and one line `  <path>` per enforcer citing the id
with a well-formed citation, sorted, each once, then `  reasoned suppressions: <n>`
(`0` when none), the reasoned markers naming the id in its layer; then `judged rules: <n>` (rules no
enforcer cites) and `enforcers citing nothing: <m>` (existing registered enforcers
holding neither a citation nor a decision-record id `ADR-<area>-NNN`).

Caps, reported by the B26 enforcer and never failed: a shard is at most 8192 bytes, a heading
line at most 100 characters, the Layer 2 index at most 40 lines, a hint file at most 60 lines.
A planning rule title over 100 characters still fails here.
"""

from __future__ import annotations

import argparse
import posixpath
import re
import sys
from pathlib import Path

from agent_tools.delivery import citation_lint, hint_phases, routing
from agent_tools.delivery.context_map_lint import (
    CODE_RE, LINK_RE, MAP_BUDGET, budget_of, line_count, section, table_rows)
from agent_tools.delivery.never_rise import Enforcer, EnforcerFailed, Snapshot, Violation
from agent_tools.delivery.routing import index_table
from agent_tools.delivery.rule_ids import (
    HEADING_LINE, REASON_NO_ID, REASON_TWO_IDS, SECOND_ID, layer_problems, numbered_items,
    prefix_table, scan)
from agent_tools.project_contract import agent_platform

COMMAND = "standards-lint"
ROUTED_SET_RULE = "B26"
ROUTED_SET_BUDGET = 24576
INDEX_MAX_LINES = 40
SHARD_MAX_BYTES = 8192
HEADING_MAX_CHARS = 100
HINT_MAX_LINES = 60
LAYER2_DIR = "docs/standards"
PLANNING_RULES = "acceptance-planning.md"
NOT_GLOB_RE = re.compile(r"\s")
PLANNING_RULE = re.compile(
    r"^- \*\*(?P<prefix>[A-Z]+)(?P<number>[1-9][0-9]*)\. (?P<title>[^*]*?)\*\*")
PLANNING_SECTION = "## Rules"
INDEX_LABEL = f"{LAYER2_DIR}/README.md"
TOP_HEADING = re.compile(r"^#{1,2} ")


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def planning_rule_problems(text: str) -> list[str]:
    problems: list[str] = []
    seen: set[str] = set()
    candidates = 0
    in_section = False
    for number, line, _ in scan(text):
        if in_section and TOP_HEADING.match(line):
            in_section = False
        if line == PLANNING_SECTION:
            in_section = True
            continue
        if not in_section or not line.startswith("- "):
            continue
        candidates += 1
        found = PLANNING_RULE.match(line)
        if not found:
            problems.append(f"line {number}: {REASON_NO_ID}: {line}")
            continue
        name = f"{found['prefix']}{found['number']}"
        if SECOND_ID.search(found["title"]):
            problems.append(f"line {number}: {REASON_TWO_IDS}: {line}")
        elif found["prefix"] != "R":
            problems.append(f"line {number}: {name} should carry the prefix R")
        elif name in seen:
            problems.append(f"line {number}: {name} repeats the id")
        elif len(found.group(0)) > HEADING_MAX_CHARS:
            problems.append(
                f"line {number}: rule title is {len(found.group(0))} characters, over {HEADING_MAX_CHARS}")
        seen.add(name)
    return problems or ([] if candidates else ["no planning rule"])


def platform_problems(platform: Path) -> list[str]:
    readme = platform / "README.md"
    table = prefix_table(read(readme)) if readme.is_file() else {}
    problems: list[str] = []
    bar = platform / "the-bar.md"
    stacks = sorted((platform / "stacks").glob("*.md"))
    if bar.is_file():
        problems += layer_problems([("the-bar.md", table.get("the-bar.md", ""), read(bar))])
    rows: list[tuple[str, str, str]] = []
    for path in stacks:
        label = path.relative_to(platform).as_posix()
        if label in table:
            rows.append((label, table[label], read(path)))
        else:
            problems.append(f"{label}: has no prefix row in README.md")
    problems += layer_problems(rows)
    planning = platform / PLANNING_RULES
    if planning.is_file():
        problems += [f"{PLANNING_RULES}: {problem}" for problem in planning_rule_problems(read(planning))]
    return problems


def governs_problems(shard: str, cell: str) -> list[str]:
    prefix = f"{INDEX_LABEL}: {shard} governs"
    spans = CODE_RE.findall(cell)
    leftover = re.sub(r"[,\s]", "", CODE_RE.sub("", cell))
    if leftover:
        return [f"{prefix} prose, not path globs: {cell.strip()}"]
    if not spans:
        return [f"{prefix} no path glob"]
    problems = []
    for glob in spans:
        if NOT_GLOB_RE.search(glob) or glob.startswith("/") or ".." in glob.split("/"):
            problems.append(f"{prefix} `{glob}`, which is not a path glob")
        elif set(glob) <= {"*", "/"}:
            problems.append(f"{prefix} `{glob}`, which matches every path")
    return problems


def index_problems(repo: Path) -> list[str]:
    directory = repo / LAYER2_DIR
    if not directory.is_dir():
        return []
    shards = sorted(path.name for path in directory.glob("*.md") if path.is_file() and path.name != "README.md")
    readme = directory / "README.md"
    if not readme.is_file():
        return [f"{INDEX_LABEL}: missing, but the directory holds shards"] if shards else []
    text = read(readme)
    problems: list[str] = []
    table = index_table(text)
    header, body = (table[0], table[1:]) if table else ([], [])
    governs = header.index("governs") if "governs" in header else None
    if governs is None:
        problems.append(f"{INDEX_LABEL}: index has no governs column")
    named: set[str] = set()
    for k, cells in enumerate(body, 1):
        link = LINK_RE.search(cells[0])
        if not link:
            problems.append(f"{INDEX_LABEL}: row {k} names no shard")
            continue
        target = link.group(1)
        while target.startswith("./"):
            target = target[2:]
        if target not in shards:
            problems.append(f"{INDEX_LABEL}: row names a missing shard {target}")
        if target in named:
            problems.append(f"{INDEX_LABEL}: row {k} repeats the shard {target}")
        named.add(target)
        if governs is not None:
            problems += governs_problems(target, cells[governs] if governs < len(cells) else "")
    problems += [f"{LAYER2_DIR}/{name}: has no row in {INDEX_LABEL}" for name in shards if name not in named]
    return problems


def shard_problems(repo: Path, table: dict[str, str]) -> list[str]:
    directory = repo / LAYER2_DIR
    if not directory.is_dir():
        return []
    problems: list[str] = []
    files: list[tuple[str, str, str]] = []
    paths = sorted(path for path in directory.glob("*.md") if path.is_file() and path.name != "README.md")
    for path in paths:
        label = f"{LAYER2_DIR}/{path.name}"
        text = read(path)
        lines = text.splitlines()
        problems += [f"{label}: line {n}: {REASON_NO_ID}: {lines[n - 1]}" for n in numbered_items(text)]
        files.append((label, table.get(f"{LAYER2_DIR}/", "P"), text))
    return problems + layer_problems(files)


def hint_problems(repo: Path) -> list[str]:
    directory = repo / hint_phases.HINT_DIR
    if not directory.is_dir():
        return []
    problems: list[str] = []
    for path in sorted(directory.iterdir(), key=lambda entry: entry.name):
        label = f"{hint_phases.HINT_DIR}/{path.name}"
        if not path.is_file() or path.name not in hint_phases.HINT_FILES:
            problems.append(f"{label}: named for no delivery phase that reads hints")
    return problems


def shape_problems(repo: Path, platform: Path) -> list[str]:
    readme = platform / "README.md"
    table = prefix_table(read(readme)) if readme.is_file() else {}
    return platform_problems(platform) + index_problems(repo) + shard_problems(repo, table) + hint_problems(repo)


def lint(repo: Path, platform: Path) -> list[str]:
    """The problems that need no registered enforcer: the layers' shapes, then each suppression
    naming an id in no applicable layer. Raises `ValueError` for a root `git` cannot list."""
    return shape_problems(repo, platform) + citation_lint.suppression_problems(repo, platform)


def _is_platform_shard(path: str) -> bool:
    parts = path.split("/")
    return ((len(parts) >= 2 and parts[-2:] == ["standards", "the-bar.md"])
            or (len(parts) >= 3 and parts[-3:-1] == ["standards", "stacks"]
                and parts[-1].endswith(".md")))


def _is_layer2_shard(path: str) -> bool:
    parts = path.split("/")
    return (len(parts) == 3 and path.startswith(LAYER2_DIR + "/") and parts[-1].endswith(".md")
            and parts[-1] != "README.md")


def _is_hint(path: str) -> bool:
    directory, _, name = path.rpartition("/")
    return directory == hint_phases.HINT_DIR and name in hint_phases.HINT_FILES


def _text(snapshot: Snapshot, path: str) -> str:
    return snapshot.contents[path].decode("utf-8", "replace")


def _longest_heading(text: str) -> tuple[int, int]:
    """`(length, line number)` of the longest heading, the first of equals, `(0, 0)` with none."""
    long = [(len(line), number) for number, line, content in scan(text)
            if HEADING_LINE.match(content)]
    if not long:
        return 0, 0
    length, number = max(long, key=lambda found_: (found_[0], -found_[1]))
    return length, number


def _linked_areas(text: str) -> set[str]:
    """The area files the context map's Areas table links, as repository paths."""
    areas: set[str] = set()
    for row in table_rows(section(text, "Areas")):
        link = LINK_RE.search(row[1]) if len(row) > 1 else None
        if link:
            areas.add(posixpath.normpath(posixpath.join(
                posixpath.dirname(routing.CONTEXT_MAP), link.group(1).split("#", 1)[0])))
    return areas


def measure_violations(snapshot: Snapshot) -> list[Violation]:
    """The size measures of the standards and the context map over their caps, one violation
    per file and measure kind, its measure the size (see the module docstring)."""
    found: list[Violation] = []
    contents = snapshot.contents
    for path in sorted(contents):
        if _is_layer2_shard(path) or _is_platform_shard(path):
            if len(contents[path]) > SHARD_MAX_BYTES:
                found.append(Violation(ROUTED_SET_RULE, path, 1, len(contents[path]), "shard"))
            length, number = _longest_heading(_text(snapshot, path))
            if length > HEADING_MAX_CHARS:
                found.append(Violation(ROUTED_SET_RULE, path, number, length, "heading"))
        elif path == routing.LAYER2_INDEX and line_count(_text(snapshot, path)) > INDEX_MAX_LINES:
            found.append(Violation(
                ROUTED_SET_RULE, path, INDEX_MAX_LINES + 1, line_count(_text(snapshot, path)),
                "index"))
        elif _is_hint(path) and line_count(_text(snapshot, path)) > HINT_MAX_LINES:
            found.append(Violation(
                ROUTED_SET_RULE, path, HINT_MAX_LINES + 1, line_count(_text(snapshot, path)),
                "hint"))
    if routing.CONTEXT_MAP in contents:
        text = _text(snapshot, routing.CONTEXT_MAP)
        if line_count(text) > MAP_BUDGET:
            found.append(Violation(
                ROUTED_SET_RULE, routing.CONTEXT_MAP, MAP_BUDGET + 1, line_count(text), "map"))
        for path in sorted(_linked_areas(text) & contents.keys()):
            budget = budget_of(_text(snapshot, path))
            if budget is not None and line_count(_text(snapshot, path)) > budget:
                found.append(Violation(
                    ROUTED_SET_RULE, path, budget + 1, line_count(_text(snapshot, path)), "area"))
    return found


def _measure_of(snapshot: Snapshot, path: str, kind: str) -> int:
    """The size of `path` for a measure `kind` of `measure_violations`, 0 when the path is
    absent or is no file of that kind, over its cap or not."""
    if path not in snapshot.contents:
        return 0
    if kind == "shard":
        return len(snapshot.contents[path]) if _is_layer2_shard(path) or _is_platform_shard(path) else 0
    if kind == "heading":
        in_shard = _is_layer2_shard(path) or _is_platform_shard(path)
        return _longest_heading(_text(snapshot, path))[0] if in_shard else 0
    if kind == "index":
        return line_count(_text(snapshot, path)) if path == routing.LAYER2_INDEX else 0
    if kind == "hint":
        return line_count(_text(snapshot, path)) if _is_hint(path) else 0
    if kind == "map":
        return line_count(_text(snapshot, path)) if path == routing.CONTEXT_MAP else 0
    if kind == "area":
        linked = routing.CONTEXT_MAP in snapshot.contents and path in _linked_areas(
            _text(snapshot, routing.CONTEXT_MAP))
        return line_count(_text(snapshot, path)) if linked else 0
    return 0


def routed_set_violations(snapshot: Snapshot) -> list[Violation]:
    """The B26 enforcer's findings: the routed-set bytes of each path, then the size measures."""
    return routed_bytes_violations(snapshot) + measure_violations(snapshot)


def _routing_inputs(snapshot: Snapshot) -> tuple[routing.Project, routing.Platform]:
    """The project the snapshot's input files declare and the platform it routes against.

    A manifest is read from the raw blobs: `contents` drops a UTF-16 file (it holds a NUL)
    and an empty one, which the router reads and judges. Raises `ValueError`.
    """
    platform = routing.load_platform(agent_platform.standards_dir())
    inputs = {path: content for path, content in snapshot.contents.items()
              if routing.is_input(path)}
    inputs.update({path: content for path, content in snapshot.blobs.items()
                   if routing.is_manifest(path)})
    return routing.read_project(inputs), platform


def _routed_key(project: routing.Project, path: str) -> tuple:
    return (routing.routed_stacks(project, path),
            tuple(s.path for s in project.shards
                  if any(routing.glob_matches(g, path) for g in s.globs)),
            tuple(a.name for a in project.areas
                  if any(routing.glob_matches(g, path) for g in a.globs)))


def routed_bytes_violations(snapshot: Snapshot) -> list[Violation]:
    """The path of the snapshot whose routed set is over the budget, at line 1, its measure
    the routed bytes."""
    if not snapshot.paths:
        return []
    try:
        project, platform = _routing_inputs(snapshot)
        sizes: dict[tuple, int] = {}
        found = []
        for path in sorted(snapshot.paths):
            key = _routed_key(project, path)
            if key not in sizes:
                sizes[key] = routing.single_path_bytes(project, platform, path)
            if sizes[key] > ROUTED_SET_BUDGET:
                found.append(Violation(ROUTED_SET_RULE, path, 1, sizes[key]))
    except ValueError as error:
        raise EnforcerFailed(ROUTED_SET_RULE, str(error)) from error
    return found


def routed_set_size(snapshot: Snapshot, path: str, kind: str) -> int:
    """The enforcer's size of `path` and measure `kind` on `snapshot`: for a kind of
    `measure_violations`, that measure; for no kind, the routed-set bytes of the path (0 when
    the snapshot lists no such path). Raises `EnforcerFailed` as the enforcer does."""
    if kind:
        return _measure_of(snapshot, path, kind)
    if path not in snapshot.paths:
        return 0
    try:
        project, platform = _routing_inputs(snapshot)
        return routing.single_path_bytes(project, platform, path)
    except ValueError as error:
        raise EnforcerFailed(ROUTED_SET_RULE, str(error)) from error


ROUTED_SET_ENFORCER = Enforcer(
    ROUTED_SET_RULE, routed_set_violations, per_file=True, reports=True,
    reads=routing.is_manifest, size=routed_set_size)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=COMMAND)
    parser.add_argument("--repo-root", required=True)
    parser.add_argument("--platform-standards")
    parser.add_argument("--index", action="store_true")
    args = parser.parse_args(argv)
    repo = Path(args.repo_root)
    platform = Path(args.platform_standards) if args.platform_standards else agent_platform.standards_dir()
    for name, path in (("--repo-root", repo), ("--platform-standards", platform)):
        if not path.is_absolute():
            print(f"{COMMAND}: {name} must be absolute: {path}", file=sys.stderr)
            return 2
        if not path.is_dir():
            print(f"{COMMAND}: not a directory: {path}", file=sys.stderr)
            return 2
    if not (platform / "the-bar.md").is_file():
        print(f"{COMMAND}: no the-bar.md in {platform}", file=sys.stderr)
        return 2
    try:
        shape = shape_problems(repo, platform)
        cited, index = citation_lint.check(repo, platform, args.index)
    except (ValueError, OSError) as error:
        print(f"{COMMAND}: {error}", file=sys.stderr)
        return 2
    problems = shape + cited
    for line in problems + index:
        print(line)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
