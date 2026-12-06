using global::System.Numerics;
using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using AgentTools.System;
using Xunit;
using static AgentTools.Claims.Tests.ForgeClaimWorld;

namespace AgentTools.Claims.Tests;

/// <summary>ClaimInteractionTest, CliTest and TransientRetryTest of tests/test_forge_owner_action.py: the claim verbs never end a
/// decision marker, a forge error is exit 1 with the error line, and only <c>status</c> is retried whole (issue 740).</summary>
public sealed class OwnerActionCliTests
{
    private const string Old = "2026-11-01T00:00:00Z"; // the world's server now is 2026-11-06T10:00:00Z
    private const string StaleOnly = "2026-11-04T10:00:00Z"; // 48 hours before it: stale, not abandoned
    private const string NetworkDown = "Post \"https://api.github.com/graphql\": dial tcp 20.250.119.72:443: connect: network is unreachable";

    private readonly List<TimeSpan> slept = [];

    private Task Sleep(TimeSpan delay, CancellationToken cancellationToken)
    {
        slept.Add(delay);
        return Task.CompletedTask;
    }

    private Task<(int Exit, JsonObject Line, string Text)> Run(IGh gh, params string[] argv) => OwnerActionKit.Run(gh, Sleep, argv);

    private static string Str(JsonObject line, string key) => line[key]!.GetValue<string>();

    private static string[] Common(string command) => [command, "--repo", Slug, "--issue", Issue.ToString(), "--holder", Me];

    private static JsonObject Stamped(int id, string body) => StampedAt(id, body, Old);

    private static JsonObject StampedAt(int id, string body, string at) => ForgeMarkersWorld.Comment(id, body, at, "OWNER");

    private static IReadOnlyList<BigInteger> LiveIds(ForgeClaimWorld world) => [.. world.Live("owner-action").Select(marker => marker.CommentId)];

    // ClaimInteractionTest

    [Fact]
    public async Task RenewAndReleaseNeverEndADecisionMarker()
    {
        var world = new ForgeClaimWorld(Claim(5, Me), OwnerActionKit.Comment(30, OwnerActionKit.MarkerBody()));

        Assert.Equal("renewed", Str((await Run(world, Common("renew"))).Line, "verdict"));
        Assert.Equal("released", Str((await Run(world, Common("release"))).Line, "verdict"));

        Assert.Equal<BigInteger>([30], LiveIds(world));
        Assert.DoesNotContain(world.Mutations(), argv => argv.SequenceEqual(OwnerActionRemove));
    }

    [Fact]
    public async Task StatusOfAFreeIssueNeverEndsADecisionMarker()
    {
        var world = new ForgeClaimWorld(OwnerActionKit.Comment(30, OwnerActionKit.MarkerBody()));

        Assert.Equal("free", Str((await Run(world, Common("status"))).Line, "verdict"));
        Assert.Equal<BigInteger>([30], LiveIds(world));
    }

    [Fact]
    public async Task StatusOfAStaleClaimKeepsADecisionMarkerAndItsLabel()
    {
        // The batch keeps its claim while the owner thinks; 24 h later the claim is stale and the relaunch's facts agent runs
        // `forge-claim status` before `owner-action status`.
        // A stale claim asks nobody, so it adds no marker of its own.
        var world = new ForgeClaimWorld(StampedAt(5, ClaimBody(Me), StaleOnly), StampedAt(30, OwnerActionKit.MarkerBody(), StaleOnly));

        var (exit, line, _) = await Run(world, Common("status"));

        Assert.Equal((0, "stale"), (exit, Str(line, "verdict")));
        Assert.False(line.ContainsKey("owner_action_comment_id"));
        Assert.Equal<BigInteger>([30], LiveIds(world)); // the decision marker only
        Assert.DoesNotContain(world.Mutations(), argv => argv.SequenceEqual(OwnerActionRemove));
        Assert.DoesNotContain(world.Mutations(), argv => argv.SequenceEqual(Post(EndBody(30, "released"))));
        Assert.Equal("open", Str((await Run(world, OwnerActionKit.Action("status"))).Line, "verdict"));
    }

    [Fact]
    public async Task StatusOfAStaleClaimStillRetiresAnObsoleteStaleClaimMarker()
    {
        // Unchanged behaviour for markers that name a claim: one naming an older, ended claim goes.
        var world = new ForgeClaimWorld(
            Stamped(3, ClaimBody("h2/b9")),
            Stamped(4, EndBody(3, "done")),
            StampedAt(5, ClaimBody(Me), StaleOnly),
            Stamped(20, OwnerActionBody(3, "h2/b9")),
            Stamped(30, OwnerActionKit.MarkerBody()));

        Assert.Equal("stale", Str((await Run(world, Common("status"))).Line, "verdict"));

        Assert.Contains(world.Mutations(), argv => argv.SequenceEqual(Post(EndBody(20, "released"))));
        Assert.Contains<BigInteger>(30, LiveIds(world));
    }

    [Fact]
    public async Task AFreshClaimStatusAndReleaseKeepADecisionMarkerAndItsLabel()
    {
        var world = new ForgeClaimWorld(
            Claim(5, Me),
            OwnerActionKit.Comment(30, OwnerActionKit.MarkerBody()),
            OwnerActionKit.Comment(31, OwnerActionKit.MarkerBody("conflict", "x")));

        Assert.Equal("held_by", Str((await Run(world, Common("status"))).Line, "verdict"));
        Assert.Equal("released", Str((await Run(world, Common("release"))).Line, "verdict"));

        Assert.Equal<BigInteger>([30, 31], LiveIds(world));
        Assert.DoesNotContain(world.Mutations(), argv => argv.SequenceEqual(OwnerActionRemove));
    }

    // CliTest

    [Fact]
    public async Task TheCommandPrintsOneJsonLineForOwnerActionStatus()
    {
        var world = new ForgeClaimWorld(OwnerActionKit.Comment(30, OwnerActionKit.MarkerBody()));

        var (exit, line, _) = await Run(world, OwnerActionKit.Action("status"));

        Assert.Equal((0, "open"), (exit, Str(line, "verdict")));
    }

    [Fact]
    public async Task AForgeErrorIsExit1WithTheErrorLine()
    {
        var world = new ForgeClaimWorld();
        world.FailNext(argv => argv.SequenceEqual(ForgeMarkersWorld.List), "gh: Forbidden (HTTP 403)");

        var (exit, line, text) = await Run(world, OwnerActionKit.Action("status"));

        Assert.Equal(1, exit);
        Assert.Equal(
            """{"action": "status", "command": "owner-action", "comment_id": null, "detail": "gh: Forbidden (HTTP 403)", "error": "gh_failed", "issue": 7, "reason": "decision", "repo": "octo/widgets", "transient": false, "verdict": "error"}""" + "\n",
            text);
        Assert.Empty(slept);
    }

    // TransientRetryTest (issue 740 D3)

    [Fact]
    public async Task StatusAfterTwoNetworkFailuresReadsThePrompt()
    {
        var world = new ForgeClaimWorld(OwnerActionKit.Comment(30, OwnerActionKit.MarkerBody()));

        var (exit, line, _) = await Run(new Flaky(world) { Outage = 2 }, OwnerActionKit.Action("status"));

        Assert.Equal((0, "open"), (exit, Str(line, "verdict")));
        Assert.Equal([TimeSpan.FromSeconds(20), TimeSpan.FromSeconds(40)], slept);
        Assert.Empty(world.Mutations());
    }

    [Fact]
    public async Task StatusInALastingOutageIsErrorTransient()
    {
        var world = new ForgeClaimWorld(OwnerActionKit.Comment(30, OwnerActionKit.MarkerBody()));

        var (exit, line, _) = await Run(new Flaky(world) { Outage = -1 }, OwnerActionKit.Action("status"));

        Assert.Equal((1, "error", true), (exit, Str(line, "verdict"), line["transient"]!.GetValue<bool>()));
        Assert.Equal([TimeSpan.FromSeconds(20), TimeSpan.FromSeconds(40)], slept);
    }

    [Theory]
    [InlineData("post")]
    [InlineData("end")]
    public async Task PostAndEndRunOnce(string verb)
    {
        var world = new ForgeClaimWorld(OwnerActionKit.Comment(30, OwnerActionKit.MarkerBody("conflict")));
        var items = Path.Combine(Path.GetTempPath(), $"owner-action-items-{Guid.NewGuid():N}.json");
        await File.WriteAllTextAsync(items, """["Which flag?"]""", OwnerActionKit.Token);
        try
        {
            string[] argv = verb == "post"
                ? [.. OwnerActionKit.Action("post", "conflict"), "--holder", Me, "--items-file", items]
                : OwnerActionKit.Action("end", "conflict");

            var (exit, line, _) = await Run(new Flaky(world) { Outage = -1 }, argv);

            Assert.Equal((1, "error", true), (exit, Str(line, "verdict"), line["transient"]!.GetValue<bool>()));
            Assert.Empty(slept);
        }
        finally
        {
            File.Delete(items);
        }
    }

    /// <summary>A transport fault of tests/forge_world.py: <see cref="Outage"/> fails that many calls (every call when -1) and changes nothing.</summary>
    private sealed class Flaky(IGh inner) : IGh
    {
        public int Outage { get; set; }

        public async Task<ProcessResult> RunAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken)
        {
            if (Outage != 0)
            {
                Outage = Outage > 0 ? Outage - 1 : Outage;
                return new ProcessResult(1, "", NetworkDown, false);
            }

            return await inner.RunAsync(argv, cancellationToken);
        }
    }
}
