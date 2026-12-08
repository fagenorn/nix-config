using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;
using Xunit;
using static AgentTools.Claims.Tests.ForgeClaimWorld;

namespace AgentTools.Claims.Tests;

/// <summary>AcquireTest's usage test of the removed Python test_forge_claim, and the help and usage cases of the recorded parity corpus
/// (tests/fixtures/claims-parity/forge-claim.json) as the Python printed them: the expected texts are the Python's.</summary>
public sealed class ForgeClaimUsageTests
{
    private static CancellationToken Token => TestContext.Current.CancellationToken;

    public static TheoryData<string> CorpusCases()
    {
        var data = new TheoryData<string>();
        foreach (var name in Corpus().Keys.Where(name => name.StartsWith("usage/", StringComparison.Ordinal) || name.StartsWith("help/", StringComparison.Ordinal)))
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

    private static async Task<(int Exit, string Output, InMemoryGh Gh)> Run(IEnumerable<string> argv)
    {
        var gh = new InMemoryGh();
        var command = new ForgeClaimCommand(new ForgeClaim(new Forge(gh, NullLogger<Forge>.Instance), new ClaimHost(_ => null, new StubLiveness())), NullLogger<ForgeClaimCommand>.Instance);
        var output = new StringWriter();
        var exit = await command.RunAsync([.. argv], output, Token);
        return (exit, output.ToString(), gh);
    }

    [Theory]
    [InlineData("acquire", "--repo", Slug, "--issue", "7", "--holder", "no-slash")]
    [InlineData("steal", "--repo", Slug)]
    public async Task UsageErrorsAreJsonExit2AndCallNoGh(params string[] argv)
    {
        var (exit, output, gh) = await Run(argv);

        var line = (JsonObject)JsonNode.Parse(output)!;
        Assert.Equal((2, "error", "usage"), (exit, line["verdict"]!.GetValue<string>(), line["error"]!.GetValue<string>()));
        Assert.NotEmpty(line["detail"]!.GetValue<string>());
        Assert.Empty(gh.Calls);
    }

    [Fact]
    public async Task NoArgumentsIsAUsageErrorToo()
    {
        var (exit, output, gh) = await Run([]);

        Assert.Equal(2, exit);
        Assert.Contains("\"error\": \"usage\"", output);
        Assert.Empty(gh.Calls);
    }

    [Theory]
    [MemberData(nameof(CorpusCases))]
    public async Task TheCorpusUsageAndHelpCasesPrintAsThePythonPrintedThem(string name)
    {
        var recorded = Corpus()[name];
        var argv = recorded["argv"]!.AsArray().Select(node => node!.GetValue<string>());

        var (exit, output, gh) = await Run(argv);

        Assert.Equal(recorded["result"]!["exit"]!.GetValue<int>(), exit);
        Assert.Equal(recorded["result"]!["stdout"]!.GetValue<string>(), output);
        Assert.Empty(gh.Calls);
    }
}
