"""Every `forge-claim` and `owner-actions` call form has a recorded case.

The extractor reads the call sites fresh from the tree on every run, so a caller that adds a form the
parity corpus (`tests/fixtures/claims-parity/*.json`) has no case for fails this test, with the form
named. A form is the verb path plus the sorted set of its flags (`claims_parity.form_of`, the
normalization the recorder stores); values never count. The sources it reads:

- `engine`: the procedures' `command` steps, their `check` and the `keep_alive` entry naming
  `forge-claim`, each `in` member read as the flag the engine passes (`run.repo` is `--repo`,
  `preflight.branch` is `--branch`), and a `check` taking its step's members;
- `engine_runs`: the `forge-claim` call of `engine_runs.py`, found in its syntax tree;
- `deliver-standard.js` and `deliver-batch.js`: the command strings of their prompts;
- `landing.py` and `lock_child.py`: the argv written out whole (`lock_child.forget`'s `land forget --repo --branch --pr`),
  and the `_land_lock` and `lock_child.ask` calls with a constant action, read from their syntax trees (`wait=True`
  is `--wait`, a `since=` is `--keep-place --since --from-step`, `tries=` and `bound=` are `--tries` and `--bound`), each the CLI
  form with `--repo --branch --sha`;
- `release_lock.py`: its `OPTIONS`, each action the CLI form with `--repo --branch --sha` and the `--` flags of its
  tail (`acquire` `--release --tries`, `release` `--tries`);
- `forge_land_lock.py`: the background processes it starts, `spawn_beater`'s `land hold` and `spawn_keeper`'s
  `land keep`, each read both with and without the `--owner --owner-start` pair `_spawn` appends; a case records the
  argv of a process it would start (`spawned` in its result), so these forms need a recorded case as the others do;
- `skills` and `standards`: the `SKILL.md` files and the agent-skills standards;
- `nix`: `claude-code/default.nix` and `verify-pending`.

Both commands are read in every text source, and any verb is read, so a new `forge-claim` or `owner-actions` verb
or a call of `owner-actions` in a skill is reported with its call site, not dropped.

In text a `forge-claim` call is `forge-claim <verb>` followed by at least one `--flag`: a mention without a flag
(`run forge-claim release`, "what forge-claim status posts") refers to a call whose flags the prose
gave elsewhere, so it is no form of its own; an `owner-actions` verb stands alone. A flag takes the one word after it as its value, a `<placeholder with spaces>` counting as one word,
unless that word is another `--flag`: then it takes none (`--release --wait --follow-head`).

A command template's conditional tail, `${x ? ' --flag' : ''}` or ``${x ? ` --flag ${v}` : ''}``, is read
independently both with and without its flag, so a template with n such tails yields 2^n forms (`LAND_ACQUIRE`'s
`--wait` and `--lease` tails give four forms, `LEASE_HOLD`'s `--seconds` tail two). A tail outside the template
text, `${LEASE_HOLD(sha)} --detach`, is read as the composed form `land hold --detach` (`DETACHED`). The resume form `acquire --release --wait` of
`ship-release` is written only as prose ("resume form drops `--follow-head`"), so no extractor reads it: the
test names it (`RESUME_FORM`) and requires a recorded case for it.
"""
import ast
import json
import re
import sys
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path

TIER = "fast"

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import claims_parity  # noqa: E402 -- after the path line

REPO = HERE.parent
PROCEDURES = REPO / "python" / "agent_tools" / "delivery" / "procedures"
ENGINE_RUNS = REPO / "python" / "agent_tools" / "delivery" / "engine_runs.py"
PROGRAMS = REPO / "home" / "common" / "claude-code" / "skills" / "deliver-standard"
SKILL_FILES = ("home/common/agent-skills/skills/*/SKILL.md", "home/common/claude-code/skills/*/SKILL.md")
STANDARD_FILES = ("home/common/agent-skills/standards/*.md",)
NIX_FILES = ("home/common/claude-code/default.nix", "home/common/verify-pending/*.nix",
             "home/common/verify-pending/*.sh")
LANDING = REPO / "python" / "agent_tools" / "delivery" / "landing.py"
LAND_LOCK = REPO / "python" / "agent_tools" / "claims" / "forge_land_lock.py"
LOCK_CHILD = REPO / "python" / "agent_tools" / "delivery" / "lock_child.py"
RELEASE_LOCK = REPO / "python" / "agent_tools" / "release" / "release_lock.py"
SOURCES = ("engine", "engine_runs", "deliver-standard.js", "deliver-batch.js", "landing.py", "lock_child.py",
           "release_lock.py", "forge_land_lock.py", "skills", "standards", "nix")

# ship-release's resume form, spelled only as prose, so no extractor reads it: it is named here.
RESUME_FORM = ("forge-claim", "land acquire --branch --release --repo --sha --wait")

# Any verb is read, so a verb the corpus has no case for is reported rather than dropped.
FORGE_CLAIM = re.compile(r"forge-claim\s+((?:owner-action\s+|land\s+)?[a-z][a-z-]*)\b((?:(?!forge-claim)[^\n])*)")
# `owner-actions` as a launcher (`...owner-actions} verb`, `@ownerActions@ verb`) is a call whatever follows;
# as a plain word it is a call when a flag follows or the verb is one the tool has.
OWNER_LAUNCHED = re.compile(r"(?:\bowner-actions\}|@ownerActions@\"?)\s+([a-z][a-z-]*)\b([^\n]*)")
OWNER_PLAIN = re.compile(r"(?<![\w${}.-])owner-actions\s+([a-z][a-z-]*)\b([^\n]*)")
OWNER_VERBS = ("refresh", "statusline")
FLAG = re.compile(r"`?(--[a-z][a-z-]*)[`,.;:)\"']*")
# A conditional tail of a command template: `${x ? ' --flag' : ''}` or `${x ? ` --flag ${v}` : ''}`.
CONDITIONAL = re.compile(r"\$\{\w+ \? (?:' (--[a-z][a-z-]*)'|` (--[a-z][a-z-]*)(?: \$\{\w+\})?`) : ''\}")
OPTIONAL = "?"  # prefixes a flag `flags_of` read from a conditional tail
# `${LEASE_HOLD(sha)} --detach`: the one-argument template call with a flag after the template's own text.
DETACHED = re.compile(r"\$\{LEASE_HOLD\([^(),]*\)\} (--[a-z][a-z-]*)")
WORD = re.compile(r"(?:<[^>\n]*>|\$\{[^}\n]*\}|\S)+")  # a placeholder with spaces in it is one word


@dataclass(frozen=True)
class Site:
    command: str  # forge-claim or owner-actions
    form: str  # the verb path and the sorted flags
    source: str  # one of SOURCES, or a synthetic label
    where: str  # the file the site was read from

    @property
    def land(self) -> bool:
        return self.command == "forge-claim" and self.form.split()[0] == "land"


def site(command: str, words: list[str], flags: list[str], source: str, where: str) -> Site:
    return Site(command, claims_parity.form_of([*words, *flags]), source, where)


def flags_of(tail: str) -> list[str]:
    """The flags a call's remaining words name, in order; a flag takes the one word after it, unless that is
    another flag. A conditional tail's flag is read with `OPTIONAL` before it."""
    tail = CONDITIONAL.sub(lambda m: f" {OPTIONAL}{m.group(1) or m.group(2)} ", tail)
    found, words, i = [], WORD.findall(tail), 0
    while i < len(words):
        flag = FLAG.fullmatch(words[i].removeprefix(OPTIONAL))
        if not flag:
            break
        found.append(OPTIONAL * words[i].startswith(OPTIONAL) + flag.group(1))
        follows = i + 1 < len(words) and FLAG.fullmatch(words[i + 1].removeprefix(OPTIONAL))
        i += 1 if follows or words[i].startswith(OPTIONAL) else 2
    return found


def with_and_without(flags: list[str]) -> list[list[str]]:
    """Every combination of `flags`' optional members, each read both with and without its flag."""
    forms: list[list[str]] = [[]]
    for flag in flags:
        if flag.startswith(OPTIONAL):
            forms = [[*form, *tail] for form in forms for tail in ([], [flag.removeprefix(OPTIONAL)])]
        else:
            forms = [[*form, flag] for form in forms]
    return forms


def text_sites(text: str, source: str, where: str, command_pattern: re.Pattern, command: str) -> list[Site]:
    """The calls of `command_pattern` in `text`; a `forge-claim` mention with no flag is prose, an
    `owner-actions` launcher call or known verb with no flag is a call of its own (`statusline`)."""
    sites = []
    for found in command_pattern.finditer(text):
        flags = flags_of(found.group(2))
        bare = command == "owner-actions" and (command_pattern is OWNER_LAUNCHED or found.group(1) in OWNER_VERBS)
        if flags or bare:
            sites += [site(command, found.group(1).split(), form, source, where) for form in with_and_without(flags)]
    return sites


def member_flag(member: str) -> str:
    return "--" + member.split(".", 1)[1].replace("_", "-")


def procedure_sites(directory: Path) -> list[Site]:
    sites = []

    def walk(node, inherited: list[str], where: str) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item, inherited, where)
        elif isinstance(node, dict):
            members = node["in"] if isinstance(node.get("in"), list) else inherited
            if node.get("command") == "forge-claim" and node.get("subcommand"):
                sites.append(site("forge-claim", [node["subcommand"]], [member_flag(m) for m in members],
                                  "engine", where))
            for value in node.values():
                walk(value, members, where)

    for path in sorted(directory.glob("*.json")):
        if not path.name.endswith(".reply.json"):
            walk(json.loads(path.read_text(encoding="utf-8")), [], path.name)
    return sites


def engine_runs_sites(path: Path) -> list[Site]:
    """The `engine_commands.run(table, "forge-claim", <verb>, [(<member>, value), ...], ...)` calls."""
    sites = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "run"
                and len(node.args) >= 4):
            continue
        _, command, verb, members = node.args[:4]
        if (isinstance(command, ast.Constant) and command.value == "forge-claim" and isinstance(verb, ast.Constant)
                and isinstance(members, ast.List)):
            flags = [member_flag(pair.elts[0].value) for pair in members.elts
                     if isinstance(pair, ast.Tuple) and isinstance(pair.elts[0], ast.Constant)]
            sites.append(site("forge-claim", [verb.value], flags, "engine_runs", path.name))
    return sites


LAND_ARGS = ["--repo", "--branch", "--sha"]


def landing_sites(path: Path) -> list[Site]:
    """The `_land_lock(<action>, args, wait=, tries=, bound=)` and `lock_child.ask(<action>, repo, branch, sha, wait=,
    since=, tries=, bound=)` calls of `path` with a constant action: the CLI form each makes as a child."""
    sites = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        callee = node.func.id if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) else \
            node.func.attr if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) else None
        if not (callee in ("_land_lock", "ask") and node.args
                and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
            continue
        keywords = {keyword.arg: keyword.value for keyword in node.keywords}
        wait = keywords.get("wait")
        flags = LAND_ARGS + (["--wait"] if isinstance(wait, ast.Constant) and wait.value is True else [])
        flags += [f"--{name}" for name in ("bound", "tries") if name in keywords]
        flags += ["--keep-place", "--since", "--from-step"] if "since" in keywords else []
        sites.append(site("forge-claim", ["land", node.args[0].value], flags, path.name, path.name))
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):  # an argv written out whole, as `land forget` is
        items = node.elts if isinstance(node, ast.List) else node.args if isinstance(node, ast.Call) else []
        words = [item.value for item in items if isinstance(item, ast.Constant) and isinstance(item.value, str)]
        if "land" in words and words.index("land") + 1 < len(words) and not words[words.index("land") + 1].startswith("-"):
            tail = words[words.index("land") + 1:]
            sites.append(site("forge-claim", ["land", tail[0]], [word for word in tail if word.startswith("--")],
                              path.name, path.name))
    return sites


def release_lock_sites(path: Path) -> list[Site]:
    """The one-shot calls of `release_lock.py`: each action of its `OPTIONS`, with the `--` flags of its tail."""
    sites = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "OPTIONS" for t in node.targets)
                and isinstance(node.value, ast.Dict)):
            for action, tail in zip(node.value.keys, node.value.values):
                flags = LAND_ARGS + [word.value for word in tail.elts if word.value.startswith("--")]
                sites.append(site("forge-claim", ["land", action.value], flags, path.name, path.name))
    return sites


def spawn_sites(path: Path) -> list[Site]:
    """The `land` processes `spawn_beater` and `spawn_keeper` start: the constant words of their argv list, each
    form read with and without the owner flags `_spawn` appends."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    functions = {node.name: node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}

    def constants(node) -> list[str]:
        return [item.value for item in ast.walk(node) if isinstance(item, ast.Constant) and isinstance(item.value, str)]

    owner = [word for node in ast.walk(functions["_spawn"]) if isinstance(node, ast.AugAssign)
             for word in constants(node.value) if word.startswith("--")]
    sites = []
    for name in sorted(functions):
        if not name.startswith("spawn_"):
            continue
        for node in ast.walk(functions[name]):
            words = constants(node) if isinstance(node, ast.List) else []
            if "land" in words:
                verb, flags = words[words.index("land") + 1], [word for word in words if word.startswith("--")]
                sites += [site("forge-claim", ["land", verb], [*flags, *tail], path.name, f"{path.name}:{name}")
                          for tail in ([], owner)]
    return sites


def files(patterns: tuple[str, ...], root: Path) -> list[Path]:
    return sorted(path for pattern in patterns for path in root.glob(pattern))


def all_text_sites(text: str, source: str, where: str) -> list[Site]:
    """The calls of both commands in one text source."""
    detached = [site("forge-claim", ["land", "hold"], [*LAND_ARGS, found.group(1)], source, where)
                for found in DETACHED.finditer(text)]
    return (detached + text_sites(text, source, where, FORGE_CLAIM, "forge-claim")
            + text_sites(text, source, where, OWNER_LAUNCHED, "owner-actions")
            + text_sites(text, source, where, OWNER_PLAIN, "owner-actions"))


def repository_sites(root: Path = REPO) -> list[Site]:
    """Every call site of the repository, `land` included."""
    sites = procedure_sites(root / PROCEDURES.relative_to(REPO)) + engine_runs_sites(root / ENGINE_RUNS.relative_to(REPO))
    sites += landing_sites(root / LANDING.relative_to(REPO)) + landing_sites(root / LOCK_CHILD.relative_to(REPO))
    sites += release_lock_sites(root / RELEASE_LOCK.relative_to(REPO))
    sites += spawn_sites(root / LAND_LOCK.relative_to(REPO))
    for name in ("deliver-standard.js", "deliver-batch.js"):
        path = root / PROGRAMS.relative_to(REPO) / name
        sites += all_text_sites(path.read_text(encoding="utf-8"), name, name)
    for source, patterns in (("skills", SKILL_FILES), ("standards", STANDARD_FILES), ("nix", NIX_FILES)):
        for path in files(patterns, root):
            sites += all_text_sites(path.read_text(encoding="utf-8"), source, str(path.relative_to(root)))
    return sites


def recorded_forms(directory: Path = claims_parity.CORPUS) -> set[tuple[str, str]]:
    """The forms of the cases' own argv and of the processes a case recorded as started (`spawned`)."""
    cases = claims_parity.load_corpus(directory)
    return ({("owner-actions" if command == "owner-actions" else "forge-claim", claims_parity.form_of(case["argv"]))
             for command, case in cases}
            | {("forge-claim", claims_parity.form_of(argv)) for _, case in cases for argv in case["result"].get("spawned", [])})


def uncovered(sites: list[Site], recorded: set[tuple[str, str]]) -> dict[tuple[str, str], list[str]]:
    """The forms no case records, each with the places that call it."""
    missing: dict[tuple[str, str], list[str]] = {}
    for one in sites:
        if (one.command, one.form) not in recorded:
            missing.setdefault((one.command, one.form), []).append(f"{one.source}:{one.where}")
    return missing


def report(missing: dict[tuple[str, str], list[str]]) -> str:
    return "\n".join(f"{command} {form}: {', '.join(sorted(set(places)))}" for (command, form), places in sorted(missing.items()))


class CallFormCoverageTest(unittest.TestCase):
    def test_every_call_form_has_a_recorded_case(self):
        sites = repository_sites()
        for source in SOURCES:
            self.assertTrue(any(one.source == source for one in sites), f"the extractor read nothing from {source}")
        self.assertTrue(any(one.command == "owner-actions" for one in sites))
        self.assertTrue(any(one.land for one in sites), "no land call found: the extractor reads too little")
        self.assertTrue(recorded_forms(), "the corpus holds no case")
        self.assertIn(RESUME_FORM, recorded_forms(), "ship-release's resume form has no recorded case")
        missing = uncovered(sites, recorded_forms())
        self.assertEqual(missing, {}, "call forms with no recorded case in tests/fixtures/claims-parity:\n" + report(missing))

    def test_every_land_caller_form_is_read(self):
        found: dict[str, set[str]] = {}
        for one in repository_sites():
            if one.land:
                found.setdefault(one.form, set()).add(one.source)
        shown = lambda extra: " ".join(sorted(["--branch", "--repo", "--sha", *extra.split()]))  # noqa: E731
        expected = {f"land {verb} {shown(extra)}".replace("  ", " ") for verb, extra in (
            ("acquire", ""), ("acquire", "--wait"), ("acquire", "--tries"), ("acquire", "--bound --wait"),
            ("acquire", "--lease"), ("acquire", "--lease --wait"),
            ("acquire", "--release --tries"), ("acquire", "--follow-head --release --wait"),
            ("release", ""), ("release", "--tries"), ("release", "--from-step --keep-place --since"), ("status", ""), ("refresh", ""),
            ("hold", ""), ("hold", "--seconds"), ("hold", "--detach"), ("hold", "--owner --owner-start --seconds"),
            ("keep", "--pr --seconds --since"), ("keep", "--owner --owner-start --pr --seconds --since"))}
        expected.add("land forget --branch --pr --repo")
        self.assertEqual(set(found), expected)
        self.assertEqual(found["land forget --branch --pr --repo"], {"lock_child.py"})
        for form in ("land acquire --branch --lease --repo --sha", "land acquire --branch --lease --repo --sha --wait"):
            self.assertTrue({"deliver-standard.js", "deliver-batch.js"} <= found[form], form)
        self.assertIn("landing.py", found["land release --branch --from-step --keep-place --repo --sha --since"])
        self.assertIn("landing.py", found["land status --branch --repo --sha"])
        self.assertIn("release_lock.py", found["land acquire --branch --release --repo --sha --tries"])
        self.assertIn("release_lock.py", found["land release --branch --repo --sha --tries"])
        self.assertEqual(found["land hold --branch --detach --repo --sha"], {"deliver-standard.js", "deliver-batch.js"})
        self.assertEqual(found["land keep --branch --owner --owner-start --pr --repo --seconds --sha --since"],
                         {"forge_land_lock.py"})
        self.assertIn("forge_land_lock.py", found["land hold --branch --repo --seconds --sha"])

    def test_a_synthetic_uncovered_form_is_reported_by_name(self):
        recorded = recorded_forms()
        text = ("run alone and exactly: forge-claim release --repo <slug> --issue 7 --holder h --reason done --sweep now. "
                "Then forge-claim land release --repo <slug> --branch b --sha s and forge-claim release (no flags).\n"
                "- `forge-claim owner-action end --repo <slug> --issue 7 --reason decision --everything`\n")
        synthetic = text_sites(text, "synthetic", "synthetic.md", FORGE_CLAIM, "forge-claim")
        missing = uncovered(synthetic, recorded)
        self.assertEqual(sorted(missing), [("forge-claim", "owner-action end --everything --issue --reason --repo"),
                                           ("forge-claim", "release --holder --issue --reason --repo --sweep")])
        self.assertIn("release --holder --issue --reason --repo --sweep", report(missing))
        nix = text_sites('command = "${agentTools.launchers.owner-actions} statusline --bogus";',
                         "synthetic", "synthetic.nix", OWNER_LAUNCHED, "owner-actions")
        self.assertEqual(sorted(uncovered(nix, recorded)), [("owner-actions", "statusline --bogus")])

        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "synthetic.json").write_text(json.dumps({"steps": [
                {"id": "a", "command": "forge-claim", "subcommand": "renew", "in": ["run.repo", "run.issue", "run.owner_note"]},
                {"id": "b", "command": "forge-claim", "subcommand": "status", "in": ["run.repo"], "check": {
                    "command": "forge-claim", "subcommand": "release"}}]}), encoding="utf-8")
            engine = procedure_sites(Path(tmp))
        self.assertEqual(sorted(uncovered(engine, recorded)), [("forge-claim", "release --repo"),
                                                               ("forge-claim", "renew --issue --owner-note --repo"),
                                                               ("forge-claim", "status --repo")])

    def test_an_unfamiliar_verb_or_command_is_reported_wherever_a_source_calls_it(self):
        recorded = recorded_forms()
        text = ("Run `forge-claim sweep --repo <slug> --force` and `forge-claim owner-action nudge --repo <slug>`.\n"
                "Then `owner-actions statusline --sweep` and ${agentTools.launchers.owner-actions} sweep; "
                "owner-actions the landings posted, owner-actions refresh and owner-actions then run.\n")
        found = (text_sites(text, "skills", "SKILL.md", FORGE_CLAIM, "forge-claim")
                 + text_sites(text, "skills", "SKILL.md", OWNER_LAUNCHED, "owner-actions")
                 + text_sites(text, "skills", "SKILL.md", OWNER_PLAIN, "owner-actions"))
        self.assertEqual(sorted(uncovered(found, recorded)), [("forge-claim", "owner-action nudge --repo"),
                                                              ("forge-claim", "sweep --force --repo"),
                                                              ("owner-actions", "statusline --sweep"),
                                                              ("owner-actions", "sweep")])

    def test_the_extractor_reads_flags_as_the_callers_write_them(self):
        found = text_sites("`forge-claim acquire --repo <slug> --issue ${ISSUE} --holder <host>/${H} --branch <b>`; stop. "
                           "forge-claim release` (no `--branch`) last", "synthetic", "s.md", FORGE_CLAIM, "forge-claim")
        self.assertEqual([one.form for one in found], ["acquire --branch --holder --issue --repo"])

    def test_a_multiword_placeholder_value_does_not_end_the_flags(self):
        found = text_sites("forge-claim owner-action post --repo <slug> --issue 7 --items-file <that file> --sweep now\n",
                           "synthetic", "s.md", FORGE_CLAIM, "forge-claim")
        self.assertEqual([one.form for one in found], ["owner-action post --issue --items-file --repo --sweep"])


if __name__ == "__main__":
    unittest.main()
