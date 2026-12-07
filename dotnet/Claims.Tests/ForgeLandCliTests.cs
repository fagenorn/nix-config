using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;
using Xunit;

namespace AgentTools.Claims.Tests;

/// <summary>The land grammar, help and usage of forge-claim as Python's argparse printed them: one JSON line and an exit
/// code, or a help text. The corpus cases are recorded from the Python (tests/fixtures/claims-parity/forge-claim.json);
/// the argparse error details were read from it too.</summary>
public sealed class ForgeLandCliTests
{
    private const string Sha = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    public static TheoryData<string> CorpusCases()
    {
        var data = new TheoryData<string>();
        foreach (var name in Corpus().Keys.Where(name => name.StartsWith("land/usage/", StringComparison.Ordinal) || name.StartsWith("land/help/", StringComparison.Ordinal)))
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

    private static async Task<(int Exit, string Output, InMemoryGh Gh)> Run(params string[] argv)
    {
        var gh = new InMemoryGh();
        var command = new ForgeClaimCommand(new ForgeClaim(new Forge(gh, NullLogger<Forge>.Instance), new ClaimHost(_ => null, new StubLiveness())), NullLogger<ForgeClaimCommand>.Instance);
        var output = new StringWriter();
        var exit = await command.RunAsync(argv, output, Token);
        return (exit, output.ToString(), gh);
    }

    [Fact]
    public async Task AUsageErrorIsOneLandShapedLine()
    {
        var (exit, output, gh) = await Run("land", "acquire", "--repo", "octo/widgets");

        Assert.Equal(2, exit);
        Assert.Equal(output.Length - 1, output.IndexOf('\n'));
        Assert.Equal(
            "{\"action\": \"acquire\", \"branch\": null, \"by\": null, \"command\": \"land\", "
            + "\"detail\": \"the following arguments are required: --branch, --sha\", \"error\": \"usage\", "
            + "\"lock_sha\": null, \"pr\": null, \"repo\": null, \"sha\": null, \"took_over\": null, "
            + "\"verdict\": \"error\", \"waited_s\": null}\n",
            output);
        Assert.Empty(gh.Calls);
    }

    [Theory]
    [MemberData(nameof(CorpusCases))]
    public async Task TheCorpusLandUsageAndHelpCasesPrintAsThePythonPrintedThem(string name)
    {
        var recorded = Corpus()[name];
        var argv = recorded["argv"]!.AsArray().Select(node => node!.GetValue<string>());

        var (exit, output, gh) = await Run([.. argv]);

        Assert.Equal(recorded["result"]!["exit"]!.GetValue<int>(), exit);
        Assert.Equal(recorded["result"]!["stdout"]!.GetValue<string>(), output);
        Assert.Empty(gh.Calls);
    }

    // Port of test_release_is_only_an_acquire_flag: with otherwise valid arguments, `status` and `release` refuse --release before any forge call.
    [Theory]
    [InlineData("status")]
    [InlineData("release")]
    public async Task ReleaseIsOnlyAnAcquireFlag(string action)
    {
        var (exit, output, gh) = await Run("land", action, "--repo", "octo/widgets", "--branch", "main", "--sha", Sha, "--release");

        var answer = (JsonObject)JsonNode.Parse(output)!;
        Assert.Equal((2, "usage", action), (exit, answer["error"]!.GetValue<string>(), answer["action"]!.GetValue<string>()));
        Assert.Empty(gh.Calls);
    }

    // The details below are what the Python parser raised for the same argv (build_parser().parse_args under Python 3.13).
    [Theory]
    [InlineData("land", "the following arguments are required: action")]
    [InlineData("land bogus", "argument action: invalid choice: 'bogus' (choose from acquire, release, status, refresh, hold, keep, forget)")]
    [InlineData("land status --repo octo/widgets --branch main --sha abc", "argument --sha: sha 'abc' is outside [0-9a-f]{40}")]
    [InlineData("land status --repo octo/widgets --branch main --sha AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", "argument --sha: sha 'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA' is outside [0-9a-f]{40}")]
    [InlineData("land status --repo octo/widgets --branch main --sha SHA --wait", "unrecognized arguments: --wait")]
    [InlineData("land release --repo octo/widgets --branch main --sha SHA --since x", "argument --since: 'x' is not a non-negative integer")]
    [InlineData("land release --repo octo/widgets --branch main --sha SHA --since", "argument --since: expected one argument")]
    [InlineData("land acquire --repo octo/widgets --branch main --sha SHA --wait=yes", "argument --wait: ignored explicit argument 'yes'")]
    [InlineData("land acquire --repo octo/widgets --branch main --sha SHA --re", "ambiguous option: --re could match --repo, --release")]
    [InlineData("land hold --repo octo/widgets --branch main --sha SHA --seconds 99999", "argument --seconds: seconds '99999' is not an integer from 0 to 3000")]
    [InlineData("land keep --repo octo/widgets --branch main --sha SHA --pr 0 --since 1", "argument --pr: issue '0' is not an integer of at least 1")]
    [InlineData("land hold --repo octo/widgets --branch main --sha SHA --owner x", "argument --owner: invalid int value: 'x'")]
    public async Task ArgparseDetailsMatchThePython(string line, string detail)
    {
        var (exit, output, _) = await Run([.. line.Replace("SHA", Sha, StringComparison.Ordinal).Split(' ')]);

        Assert.Equal(2, exit);
        Assert.Equal(detail.Replace("SHA", Sha, StringComparison.Ordinal), ((JsonObject)JsonNode.Parse(output)!)["detail"]!.GetValue<string>());
    }
}
