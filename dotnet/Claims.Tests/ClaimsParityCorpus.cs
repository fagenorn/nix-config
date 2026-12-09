using global::System.Text.Json.Nodes;
using AgentTools.System;

namespace AgentTools.Claims.Tests;

/// <summary>The recorded parity corpus (tests/fixtures/claims-parity/forge-claim.json) as the Python printed it, its cases by name.</summary>
internal static class ClaimsParityCorpus
{
    public static Dictionary<string, JsonNode> Cases()
    {
        var root = AppContext.BaseDirectory;
        while (!File.Exists(Path.Combine(root, "AgentTools.slnx")))
        {
            root = Path.GetDirectoryName(root.TrimEnd(Path.DirectorySeparatorChar))
                ?? throw new DirectoryNotFoundException("no AgentTools.slnx above " + AppContext.BaseDirectory);
        }

        var path = Path.GetFullPath(Path.Combine(root, "..", "tests", "fixtures", "claims-parity", "forge-claim.json"));
        return JsonNode.Parse(FileBytes.Read(path))!["cases"]!.AsArray().ToDictionary(node => node!["name"]!.GetValue<string>(), node => node!);
    }
}
