"""Every `forge-claim` (except `land`) and `owner-actions` call form has a recorded case (issue 2071).

The extractor reads the call sites fresh from the tree on every run, so a caller that adds a form the
parity corpus (`tests/fixtures/claims-parity/*.json`) has no case for fails this test, with the form
named. A form is the verb path plus the sorted set of its flags (`claims_parity.form_of`, the
normalization the recorder stores); values never count. The sources it reads:

- `engine`: the procedures' `command` steps, their `check` and the `keep_alive` entry naming
  `forge-claim`, each `in` member read as the flag the engine passes (`run.repo` is `--repo`,
  `preflight.branch` is `--branch`), and a `check` taking its step's members;
- `engine_runs`: the `forge-claim` call of `engine_runs.py`, found in its syntax tree;
- `deliver-standard.js` and `deliver-batch.js`: the command strings of their prompts;
- `skills` and `standards`: the `SKILL.md` files and the agent-skills standards;
- `nix`: the `owner-actions` launcher calls of `claude-code/default.nix` and `verify-pending`.

In text a `forge-claim` call is `forge-claim <verb>` followed by at least one `--flag`: a mention without a flag
(`run forge-claim release`, "what forge-claim status posts") refers to a call whose flags the prose
gave elsewhere, so it is no form of its own; an `owner-actions` verb stands alone. A flag takes the one word after it as its value.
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
SOURCES = ("engine", "engine_runs", "deliver-standard.js", "deliver-batch.js", "skills", "standards", "nix")

FORGE_CLAIM = re.compile(r"forge-claim\s+(owner-action\s+(?:post|end|status)|acquire|renew|release|status|land(?:\s+[a-z]+)?)\b((?:(?!forge-claim)[^\n])*)")
OWNER_ACTIONS = re.compile(r"(?:\bowner-actions\}|@ownerActions@\"?)\s+(refresh|statusline)\b([^\n]*)")
FLAG = re.compile(r"`?(--[a-z][a-z-]*)[`,.;:)\"']*")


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
    """The flags a call's remaining words name, in order; a flag takes the one word after it."""
    found, words, i = [], tail.split(), 0
    while i < len(words):
        flag = FLAG.fullmatch(words[i])
        if not flag:
            break
        found.append(flag.group(1))
        i += 2
    return found


def text_sites(text: str, source: str, where: str, command_pattern: re.Pattern, command: str) -> list[Site]:
    """The calls of `command_pattern` in `text`; a `forge-claim` mention with no flag is prose, an
    `owner-actions` verb with no flag is a call of its own (`statusline`)."""
    sites = []
    for found in command_pattern.finditer(text):
        flags = flags_of(found.group(2))
        if flags or command == "owner-actions":
            sites.append(site(command, found.group(1).split(), flags, source, where))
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


def files(patterns: tuple[str, ...], root: Path) -> list[Path]:
    return sorted(path for pattern in patterns for path in root.glob(pattern))


def repository_sites(root: Path = REPO) -> list[Site]:
    """Every call site of the repository, `land` included."""
    sites = procedure_sites(root / PROCEDURES.relative_to(REPO)) + engine_runs_sites(root / ENGINE_RUNS.relative_to(REPO))
    for name in ("deliver-standard.js", "deliver-batch.js"):
        path = root / PROGRAMS.relative_to(REPO) / name
        sites += text_sites(path.read_text(encoding="utf-8"), name, name, FORGE_CLAIM, "forge-claim")
    for source, patterns in (("skills", SKILL_FILES), ("standards", STANDARD_FILES)):
        for path in files(patterns, root):
            sites += text_sites(path.read_text(encoding="utf-8"), source, str(path.relative_to(root)),
                                FORGE_CLAIM, "forge-claim")
    for path in files(NIX_FILES, root):
        sites += text_sites(path.read_text(encoding="utf-8"), "nix", str(path.relative_to(root)),
                            OWNER_ACTIONS, "owner-actions")
    return sites


def recorded_forms(directory: Path = claims_parity.CORPUS) -> set[tuple[str, str]]:
    return {("owner-actions" if command == "owner-actions" else "forge-claim", claims_parity.form_of(case["argv"]))
            for command, case in claims_parity.load_corpus(directory)}


def uncovered(sites: list[Site], recorded: set[tuple[str, str]]) -> dict[tuple[str, str], list[str]]:
    """The forms no case records (`land` dropped), each with the places that call it."""
    missing: dict[tuple[str, str], list[str]] = {}
    for one in sites:
        if not one.land and (one.command, one.form) not in recorded:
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
        missing = uncovered(sites, recorded_forms())
        self.assertEqual(missing, {}, "call forms with no recorded case in tests/fixtures/claims-parity:\n" + report(missing))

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
                         "synthetic", "synthetic.nix", OWNER_ACTIONS, "owner-actions")
        self.assertEqual(sorted(uncovered(nix, recorded)), [("owner-actions", "statusline --bogus")])

        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "synthetic.json").write_text(json.dumps({"steps": [
                {"id": "a", "command": "forge-claim", "subcommand": "renew", "in": ["run.repo", "run.issue", "run.owner_note"]},
                {"id": "b", "command": "forge-claim", "subcommand": "status", "in": ["run.repo"], "check": {
                    "command": "forge-claim", "subcommand": "status"}}]}), encoding="utf-8")
            engine = procedure_sites(Path(tmp))
        self.assertEqual(sorted(uncovered(engine, recorded)), [("forge-claim", "renew --issue --owner-note --repo"),
                                                               ("forge-claim", "status --repo")])

    def test_the_extractor_reads_flags_as_the_callers_write_them(self):
        found = text_sites("`forge-claim acquire --repo <slug> --issue ${ISSUE} --holder <host>/${H} --branch <b>`; stop. "
                           "forge-claim release` (no `--branch`) last", "synthetic", "s.md", FORGE_CLAIM, "forge-claim")
        self.assertEqual([one.form for one in found], ["acquire --branch --holder --issue --repo"])


if __name__ == "__main__":
    unittest.main()
