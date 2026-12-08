using global::System.Runtime.CompilerServices;
using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;
using Xunit;
using static AgentTools.Claims.Tests.ForgeClaimWorld;

namespace AgentTools.Claims.Tests;

/// <summary>CliTest and NoHostClockTest of the removed Python test_forge_claim: the command as a whole, one JSON line and its exit
/// code. The Python runs the module as a child process; here the command runs in-process over the same worlds.</summary>
public sealed class ForgeClaimCliTests
{
    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private static string[] Common(string command, string holder = Me) => [command, "--repo", Slug, "--issue", Issue.ToString(), "--holder", holder];

    private static async Task<(int Exit, JsonObject Line)> Run(IGh gh, params string[] argv)
    {
        var forge = new Forge(gh, NullLogger<Forge>.Instance);
        var command = new ForgeClaimCommand(new ForgeClaim(forge, new ClaimHost(_ => null, new StubLiveness())), NullLogger<ForgeClaimCommand>.Instance);
        var output = new StringWriter();

        var exit = await command.RunAsync(argv, output, Token);

        var text = output.ToString();
        Assert.Equal(text.Length - 1, text.IndexOf('\n')); // exactly one JSON object, one line (D8)
        return (exit, (JsonObject)JsonNode.Parse(text)!);
    }

    private static string SourceFile([CallerFilePath] string path = "") => path;

    private static string Str(JsonObject line, string key) => line[key]!.GetValue<string>();

    [Fact]
    public async Task AnAcquireExits0WithOneJsonLine()
    {
        var (exit, line) = await Run(new ForgeClaimWorld(), Common("acquire"));

        Assert.Equal((0, "acquired", 40), (exit, Str(line, "verdict"), line["comment_id"]!.GetValue<int>()));
    }

    [Fact]
    public async Task AHeldByExits3()
    {
        var (exit, line) = await Run(new ForgeClaimWorld(Claim(5, Other)), Common("acquire"));

        Assert.Equal((3, "held_by", Other), (exit, Str(line, "verdict"), Str(line, "by")));
    }

    [Fact]
    public async Task AForgeErrorExits1()
    {
        var world = new ForgeClaimWorld();
        world.FailNext(argv => argv.SequenceEqual(ForgeMarkersWorld.List), "gh: Forbidden (HTTP 403)");

        var (exit, line) = await Run(world, Common("acquire"));

        Assert.Equal((1, "gh_failed", false), (exit, Str(line, "error"), line["transient"]!.GetValue<bool>()));
    }

    [Fact]
    public async Task AUsageErrorExits2()
    {
        var (exit, line) = await Run(new ForgeClaimWorld(), Common("acquire", holder: "no-slash"));

        Assert.Equal((2, "error", "usage"), (exit, Str(line, "verdict"), Str(line, "error")));
    }

    [Fact]
    public async Task RacingAcquiresLeaveOneClaim()
    {
        var world = new ForgeMarkersWorld(nextId: 101, schedule: ["list", "list", $"post:holder={Me}", $"post:holder={Other}", "list", "list"]);
        var gh = new LabelsAnswered(world);

        var results = await Task.WhenAll(Run(gh, Common("acquire")), Run(gh, Common("acquire", holder: Other)));

        var (mine, theirs) = (results[0], results[1]);
        Assert.Equal((0, "acquired", 101), (mine.Exit, Str(mine.Line, "verdict"), mine.Line["comment_id"]!.GetValue<int>()));
        Assert.Equal((3, "lost_to", Me), (theirs.Exit, Str(theirs.Line, "verdict"), Str(theirs.Line, "by")));
        var stored = world.Stored();
        Assert.Equal([101], stored.Select(comment => comment["id"]!.GetValue<int>()));
    }

    [Fact]
    public void TheCommandReadsNoHostClock()
    {
        // The Python scanned forge_claim.py (removed) for the host clock's spellings; the .NET has no clock seam to patch, so the same scan
        // runs over the sources of the verbs and the command.
        var claims = Path.Combine(Path.GetDirectoryName(SourceFile())!, "..", "Claims");
        var sources = Directory.GetFiles(claims, "ForgeClaim*.cs");
        Assert.NotEmpty(sources);
        foreach (var source in sources)
        {
            var text = File.ReadAllText(source);
            foreach (var spelling in new[] { "UtcNow", "DateTime.Now", "DateTimeOffset.Now", "DateTime.Today", "TimeProvider", "Stopwatch", "TickCount" })
            {
                Assert.DoesNotContain(spelling, text);
            }
        }
    }

    /// <summary>The comment store with the label calls answered, as the label routes of the Python's fake gh.</summary>
    private sealed class LabelsAnswered(ForgeMarkersWorld inner) : IGh
    {
        public Task<ProcessResult> RunAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken) =>
            argv.Any(token => token.Contains("/labels", StringComparison.Ordinal))
                ? Task.FromResult(new ProcessResult(0, "", "", false))
                : inner.RunAsync(argv, cancellationToken);
    }
}
