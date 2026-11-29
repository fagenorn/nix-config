using System.Text.RegularExpressions;

namespace AgentTools.Hosts.Tests.Architecture;

public static class ProcessStarts
{
    // Each needle splits the word it looks for, so this file never matches itself.
    private static readonly Regex[] Needles =
    [
        new Regex("\\bPro" + "cess\\s*\\.\\s*Start\\b"),
        new Regex("\\bPro" + "cessStart" + "Info\\b"),
        new Regex("\\bnew\\s+(?:global::)?(?:System\\.Diagnostics\\.)?Pro" + "cess\\s*[({]"),
    ];

    public static IReadOnlyList<string> Find(string root)
    {
        var found = new List<string>();
        foreach (var file in SolutionTree.Files(root))
        {
            if (!file.EndsWith(".cs", StringComparison.Ordinal))
            {
                continue;
            }

            var text = File.ReadAllText(file);
            if (Needles.Any(needle => needle.IsMatch(text)))
            {
                found.Add(SolutionTree.Relative(root, file));
            }
        }

        found.Sort(StringComparer.Ordinal);
        return found;
    }
}
