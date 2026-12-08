"""Each NET11 analyzer id the solution turns on fails a real build as an error.

Only a real C# compile with the solution's analyzers and policy files shows that an id fires.
This test builds the platform's .NET tools directory, copies the solution into a scratch
directory and adds a reference-free probe project under the copied `dotnet/`, so the probe
inherits the real `Directory.Build.props`, `.editorconfig` and `BannedSymbols.txt`. The probe
holds one planted file per table row and is built once. The build must fail, and the set of
`error <id>` lines must equal the table's (id, file) pairs with no other error: an id that is
not an error, or one that never fires for want of an option, is missing from the set, and a
planted file that trips a second id shows as an extra.
Run: just dotnet-analyzer-probe (nightly; `agent-workflow-tests` and `just test-touched` leave it out)
"""

import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_tools.delivery.dotnet_format_lint import child_env

try:
    from . import accounts_sandbox
    from .dotnet_solution_copy import copy_solution, tools_directory
except ImportError:  # run directly: no parent package, and tests/ is sys.path[0]
    import accounts_sandbox
    from dotnet_solution_copy import copy_solution, tools_directory

TIER = "nightly"  # one `nix build` of the tools directory and one `dotnet build` of the probe

ROOT = Path(__file__).resolve().parent.parent
PROBE = "dotnet/AnalyzerProbe"
# One Nix build and one `dotnet build`, each under its own limit.
BUILD_TIMEOUT = 600
DOTNET_BUILD_TIMEOUT = 600

PROJECT = """<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <OutputType>Library</OutputType>
  </PropertyGroup>
</Project>
"""

# (id, planted file, its source): each file is a violation of its own id and of no other, except
# that an unsealed internal class is both CA1852 and MA0053, so the MA0053 row names that file and has no source.
ROWS = (
    ("RS0030", "PlantedDateTimeNow.cs", """namespace Probe;

public static class PlantedDateTimeNow
{
    public static DateTime Read() => DateTime.Now;
}
"""),
    ("CA1507", "PlantedParameterName.cs", """namespace Probe;

public static class PlantedParameterName
{
    public static string Check(string value)
    {
        if (value.Length == 0)
        {
            throw new ArgumentNullException("value");
        }
        return value;
    }
}
"""),
    ("CA1852", "PlantedUnsealed.cs", """namespace Probe;

internal class PlantedUnsealed
{
    public int Value => 1;
}
"""),
    ("MA0053", "PlantedUnsealed.cs", None),
    ("IDE0161", "PlantedBlockNamespace.cs", """namespace Probe
{
    public static class PlantedBlockNamespace
    {
        public static int Value() => 1;
    }
}
"""),
    ("IDE0029", "PlantedTernaryNull.cs", """namespace Probe;

public static class PlantedTernaryNull
{
    public static string Read(string? value) => value == null ? "none" : value;
}
"""),
    ("IDE0270", "PlantedAssignThenThrow.cs", """namespace Probe;

public static class PlantedAssignThenThrow
{
    public static string Read(Func<string?> source)
    {
        var value = source();
        if (value is null)
        {
            throw new InvalidOperationException("none");
        }
        return value;
    }
}
"""),
    ("IDE0290", "PlantedConstructor.cs", """namespace Probe;

public sealed class PlantedConstructor
{
    private readonly int _value;

    public PlantedConstructor(int value)
    {
        _value = value;
    }

    public int Value => _value;
}
"""),
    ("IDE0300", "PlantedArrayInitializer.cs", """namespace Probe;

public static class PlantedArrayInitializer
{
    public static int[] Read()
    {
        int[] values = new int[] { 1, 2, 3 };
        return values;
    }
}
"""),
    ("IDE0301", "PlantedEmptyArray.cs", """namespace Probe;

public static class PlantedEmptyArray
{
    public static int[] Read() => Array.Empty<int>();
}
"""),
    ("IDE0302", "PlantedStackalloc.cs", """namespace Probe;

public static class PlantedStackalloc
{
    public static int Read()
    {
        Span<int> values = stackalloc int[] { 1, 2, 3 };
        return values.Length;
    }
}
"""),
    ("IDE0303", "PlantedImmutableArrayCreate.cs", """using System.Collections.Immutable;

namespace Probe;

public static class PlantedImmutableArrayCreate
{
    public static ImmutableArray<int> Read() => ImmutableArray.Create(1, 2, 3);
}
"""),
    ("IDE0304", "PlantedBuilder.cs", """using System.Collections.Immutable;

namespace Probe;

public static class PlantedBuilder
{
    public static ImmutableArray<int> Read()
    {
        var builder = ImmutableArray.CreateBuilder<int>();
        builder.Add(1);
        builder.Add(2);
        return builder.ToImmutable();
    }
}
"""),
    ("IDE0305", "PlantedToList.cs", """namespace Probe;

public static class PlantedToList
{
    public static List<int> Read(int[] source) => source.ToList();
}
"""),
)

ERROR_LINE = re.compile(r"(?:(?P<file>[^\s()]+\.cs)\(\d+,\d+\): )?error (?P<id>[A-Za-z]+\d+)\b")


def reported_errors(output):
    """The set of (id, file name) pairs of the `error <id>` lines; the file name is "" when the line has none."""
    return {(found["id"], Path(found["file"]).name if found["file"] else "")
            for found in ERROR_LINE.finditer(output)}


def evidence_lines(output):
    """One compiler line per (id, file name) pair, the scratch path and the project suffix cut off, in id order."""
    first = {}
    for line in output.splitlines():
        found = ERROR_LINE.search(line)
        if found and found["file"]:
            text = re.sub(r"\s*\[[^\]]*\]$", "", line.strip()).replace(found["file"], Path(found["file"]).name)
            first.setdefault((found["id"], Path(found["file"]).name), text)
    return [first[key] for key in sorted(first)]


class DotnetAnalyzerPolicyTest(unittest.TestCase):
    def test_each_planted_violation_fails_the_build_with_its_id_and_nothing_else(self):
        tools = tools_directory(ROOT, BUILD_TIMEOUT)
        with tempfile.TemporaryDirectory() as scratch:
            copy = Path(scratch)
            env = {**child_env(tools), **(copy_solution(ROOT, copy) or {})}
            probe = copy / PROBE
            probe.mkdir()
            (probe / "AnalyzerProbe.csproj").write_text(PROJECT)
            for _, name, source in ROWS:
                if source is not None:
                    (probe / name).write_text(source)
            done = subprocess.run(
                [f"{tools}/dotnet", "build", f"{PROBE}/AnalyzerProbe.csproj"],
                cwd=copy, capture_output=True, text=True, timeout=DOTNET_BUILD_TIMEOUT, env=env,
            )
        output = done.stdout + done.stderr
        self.assertNotEqual(0, done.returncode, output[-4000:])
        self.assertEqual({(found, name) for found, name, _ in ROWS}, reported_errors(output), output[-4000:])
        lines = evidence_lines(output)
        self.assertEqual(len(ROWS), len(lines), lines)
        print("\n".join(lines))  # the planted failing lines a pull request states


if __name__ == "__main__":
    unittest.main()
