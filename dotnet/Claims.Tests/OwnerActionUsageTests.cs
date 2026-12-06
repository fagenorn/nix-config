using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;
using Xunit;
using static AgentTools.Claims.Tests.ForgeClaimWorld;

namespace AgentTools.Claims.Tests;

/// <summary>The help and the argparse-level usage cases of <c>forge-claim owner-action</c> in the recorded parity corpus
/// (tests/fixtures/claims-parity/forge-claim.json), as the Python printed them. The usage cases that read a file or pair a
/// reason with its files belong to the post verb and are not argparse's.</summary>
public sealed class OwnerActionUsageTests
{
    private static readonly string[] ArgparseUsage =
    [
        "no-action", "unknown-action", "post-missing-reason", "end-missing-reason", "status-missing-reason",
        "post-missing-holder", "post-missing-repo", "reason-outside-the-choices", "status-reason-outside-the-choices",
        "post-reason-outside-the-choices", "end-takes-no-holder", "status-takes-no-items-file",
    ];

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    public static TheoryData<string> CorpusCases()
    {
        var corpus = Corpus();
        var data = new TheoryData<string>();
        foreach (var name in ArgparseUsage.Select(name => "owner-action/usage/" + name))
        {
            // A name the corpus no longer holds fails here instead of silently shrinking the cases.
            data.Add(corpus.ContainsKey(name) ? name : throw new InvalidOperationException("the corpus has no case " + name));
        }

        foreach (var name in corpus.Keys.Where(name => name.StartsWith("owner-action/help/", StringComparison.Ordinal)))
        {
            data.Add(name);
        }

        return data;
    }

    private static Dictionary<string, JsonNode> Corpus()
    {
        var root = AppContext.BaseDirectory;
        while (!File.Exists(Path.Combine(root, "AgentTools.slnx")))
        {
            root = Path.GetDirectoryName(root.TrimEnd(Path.DirectorySeparatorChar))
                ?? throw new DirectoryNotFoundException("no AgentTools.slnx above " + AppContext.BaseDirectory);
        }

        var path = Path.GetFullPath(Path.Combine(root, "..", "tests", "fixtures", "claims-parity", "forge-claim.json"));
        return JsonNode.Parse(File.ReadAllText(path))!["cases"]!.AsArray().ToDictionary(node => node!["name"]!.GetValue<string>(), node => node!);
    }

    [Theory]
    [MemberData(nameof(CorpusCases))]
    public async Task TheCorpusOwnerActionHelpAndArgparseUsageCasesPrintAsThePythonPrintedThem(string name)
    {
        var recorded = Corpus()[name];
        var argv = recorded["argv"]!.AsArray().Select(node => node!.GetValue<string>()).ToList();
        var gh = new InMemoryGh();
        var command = new ForgeClaimCommand(new ForgeClaim(new Forge(gh, NullLogger<Forge>.Instance), new ClaimHost(_ => null, new StubLiveness())), NullLogger<ForgeClaimCommand>.Instance);
        var output = new StringWriter();

        var exit = await command.RunAsync(argv, output, Token);

        Assert.Equal(recorded["result"]!["exit"]!.GetValue<int>(), exit);
        Assert.Equal(recorded["result"]!["stdout"]!.GetValue<string>(), output.ToString());
        Assert.Empty(gh.Calls);
    }
}
