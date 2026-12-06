using global::System.Numerics;
using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;
using Xunit;
using static AgentTools.Claims.Tests.ForgeClaimWorld;

namespace AgentTools.Claims.Tests;

/// <summary>TransientRetryTest of the removed Python test_forge_claim (issue 740): a transport error retries the whole verb, three
/// tries with the injected sleep of 20 s then 40 s between them, and the tries running out is <c>transient</c>.</summary>
public sealed class ForgeClaimRetryTests
{
    private const string NetworkDown = "Post \"https://api.github.com/graphql\": dial tcp 20.250.119.72:443: connect: network is unreachable";
    private static readonly TimeSpan[] Backoff = [TimeSpan.FromSeconds(20), TimeSpan.FromSeconds(40)];

    private readonly List<TimeSpan> slept = [];

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private static KeyValuePair<string, string> F(string key, string value) => KeyValuePair.Create(key, value);

    private static string[] Common(string command, string holder = Me) => [command, "--repo", Slug, "--issue", Issue.ToString(), "--holder", holder];

    private async Task<(int Exit, JsonObject Line)> Run(IGh gh, params string[] argv)
    {
        var forge = new Forge(gh, NullLogger<Forge>.Instance);
        var command = new ForgeClaimCommand(new ForgeClaim(forge, new ClaimHost(_ => null, new StubLiveness())), NullLogger<ForgeClaimCommand>.Instance, Sleep);
        var output = new StringWriter();

        var exit = await command.RunAsync(argv, output, Token);

        var text = output.ToString();
        Assert.Equal(text.Length - 1, text.IndexOf('\n')); // exactly one JSON object, one line (D8)
        return (exit, (JsonObject)JsonNode.Parse(text)!);
    }

    private Task Sleep(TimeSpan delay, CancellationToken cancellationToken)
    {
        slept.Add(delay);
        return Task.CompletedTask;
    }

    private static string Str(JsonObject line, string key) => line[key]!.GetValue<string>();

    private static IEnumerable<string> Holders(ForgeClaimWorld world, string kind = "claim") =>
        world.Live(kind).Select(marker => marker.Fields.Single(pair => pair.Key == "holder").Value);

    [Theory]
    [InlineData("acquire")]
    [InlineData("renew")]
    [InlineData("release")]
    [InlineData("status")]
    public async Task ALastingOutageIsErrorTransientAfterThreeTries(string verb)
    {
        var world = new ForgeClaimWorld(Claim(5, Me));
        var gh = new Flaky(world) { Outage = -1 };

        var (exit, line) = await Run(gh, Common(verb));

        Assert.Equal((1, "error", "gh_failed", true), (exit, Str(line, "verdict"), Str(line, "error"), line["transient"]!.GetValue<bool>()));
        Assert.Equal(Backoff, slept);
        Assert.Equal([ForgeMarkersWorld.List, ForgeMarkersWorld.List, ForgeMarkersWorld.List], gh.Calls); // each try stops at its first listing
        Assert.Equal(verb == "acquire", line.ContainsKey("takeover"));
        Assert.True(line["takeover"] is null);
    }

    [Fact]
    public async Task TwoNetworkFailuresThenSuccessAcquires()
    {
        var world = new ForgeClaimWorld();

        var (exit, line) = await Run(new Flaky(world) { Outage = 2 }, Common("acquire"));

        Assert.Equal((0, "acquired", 40), (exit, Str(line, "verdict"), line["comment_id"]!.GetValue<int>()));
        Assert.False(line.ContainsKey("transient"));
        Assert.Equal(Backoff, slept);
        Assert.Equal([Me], Holders(world));
    }

    [Fact]
    public async Task TwoNetworkFailuresThenSuccessRenews()
    {
        var world = new ForgeClaimWorld(Claim(5, Me));

        var (exit, line) = await Run(new Flaky(world) { Outage = 2 }, Common("renew"));

        Assert.Equal((0, "renewed", 5), (exit, Str(line, "verdict"), line["comment_id"]!.GetValue<int>()));
        Assert.Equal(Backoff, slept);
        Assert.Equal("1", world.Live()[0].Fields.Single(pair => pair.Key == "renewed").Value); // the failed tries changed nothing
    }

    [Fact]
    public async Task ANonTransportErrorIsNotRetried()
    {
        var world = new ForgeClaimWorld();
        world.FailNext(argv => argv.SequenceEqual(ForgeMarkersWorld.List), "gh: Forbidden (HTTP 403)");

        var (exit, line) = await Run(world, Common("acquire"));

        Assert.Equal((1, "gh_failed", false), (exit, Str(line, "error"), line["transient"]!.GetValue<bool>()));
        Assert.Empty(slept);
        Assert.Equal([ForgeMarkersWorld.List], world.Calls);
    }

    [Fact]
    public async Task ContentionIsNeverRetried()
    {
        var world = new ForgeClaimWorld(Claim(5, Other));

        Assert.Equal("held_by", Str((await Run(world, Common("acquire"))).Line, "verdict"));
        Assert.Equal("not_held", Str((await Run(world, Common("renew"))).Line, "verdict"));
        Assert.Empty(slept);
    }

    [Fact]
    public async Task AnAcquireRetriedAfterItsClaimPostLostItsReplyIsAlreadyHeld()
    {
        var world = new ForgeClaimWorld();
        var gh = new Flaky(world) { LoseReplyOf = ["post"] };

        var (exit, line) = await Run(gh, Common("acquire"));

        Assert.Equal((0, "already_held", 40), (exit, Str(line, "verdict"), line["comment_id"]!.GetValue<int>()));
        Assert.Equal([TimeSpan.FromSeconds(20)], slept);
        Assert.Equal([(BigInteger)40], world.Store.StoredIds()); // one claim, no second post
        Assert.Equal([Ensure, Add], world.Mutations().TakeLast(2));
    }

    [Fact]
    public async Task ARenewRetriedAfterItsEditLostItsReplyRenewsAgain()
    {
        var world = new ForgeClaimWorld(Claim(5, Me));
        var gh = new Flaky(world) { LoseReplyOf = ["edit"] };

        var (exit, line) = await Run(gh, Common("renew"));

        Assert.Equal((0, "renewed", 5), (exit, Str(line, "verdict"), line["comment_id"]!.GetValue<int>()));
        Assert.Equal([TimeSpan.FromSeconds(20)], slept);
        Assert.Equal([(BigInteger)5], world.Store.StoredIds());
        Assert.Equal("2", world.Live()[0].Fields.Single(pair => pair.Key == "renewed").Value);
    }

    [Fact]
    public async Task ARenewRetriedAfterItsOwnerActionEndLostItsReplyRemovesTheLabel()
    {
        // The end marker landed, its reply was lost; the retry finds no live marker and must still shed the owner-action
        // label before it reports renewed.
        var world = new ForgeClaimWorld(Claim(5, Me), ForgeMarkersWorld.Comment(30, OwnerActionBody(5, Me)));
        var gh = new Flaky(world) { LoseReplyOf = ["post"] };

        var (exit, line) = await Run(gh, Common("renew"));

        Assert.Equal((0, "renewed", 5), (exit, Str(line, "verdict"), line["comment_id"]!.GetValue<int>()));
        Assert.Equal([TimeSpan.FromSeconds(20)], slept);
        Assert.Empty(world.Live("owner-action"));
        Assert.Equal(1, world.Mutations().Count(argv => argv.SequenceEqual(Post(EndBody(30, "renewed")))));
        Assert.Equal(OwnerActionRemove, world.Mutations()[^1]);
    }

    [Fact]
    public async Task AReleaseRetriedAfterItsEndPostLostItsReplyEndsOnce()
    {
        var world = new ForgeClaimWorld(Claim(5, Me));
        var gh = new Flaky(world) { LoseReplyOf = ["post"] };

        var (exit, line) = await Run(gh, Common("release"));

        Assert.Equal((0, "released", 5, true), (exit, Str(line, "verdict"), line["comment_id"]!.GetValue<int>(), line["label_removed"]!.GetValue<bool>()));
        Assert.Equal([TimeSpan.FromSeconds(20)], slept);
        Assert.Equal(1, world.Mutations().Count(argv => argv.SequenceEqual(Post(EndBody(5, "done")))));
        Assert.Empty(world.Live());
    }

    [Fact]
    public async Task AStatusRetriedAfterItsAbandonedEndLostItsReplyFinishesTheRelease()
    {
        var world = new ForgeClaimWorld(ForgeMarkersWorld.Comment(5, ClaimBody(Other), "2026-11-01T00:00:00Z"));
        var gh = new Flaky(world) { LoseReplyOf = ["post"] };

        var (exit, line) = await Run(gh, Common("status"));

        Assert.Equal((0, "free"), (exit, Str(line, "verdict")));
        Assert.Equal([5], line["released_abandoned"]!.AsArray().Select(id => id!.GetValue<int>()));
        Assert.Equal([TimeSpan.FromSeconds(20)], slept);
        Assert.Equal(1, world.Mutations().Count(argv => argv.SequenceEqual(Post(EndBody(5, "abandoned")))));
        Assert.Equal(ClaimBody(Other, KeyValuePair.Create("released", "abandoned")), world.Body(5));
        Assert.Empty(world.Live("owner-action"));
        Assert.Contains(world.Mutations(), argv => argv.SequenceEqual(Remove)); // the in-progress label
    }

    /// <summary>Transport faults of tests/forge_world.py: <see cref="Outage"/> fails that many calls (every call when -1)
    /// after logging them and changing nothing; each operation of <see cref="LoseReplyOf"/> (<c>post</c>, <c>edit</c>)
    /// makes its change once and then loses the reply.</summary>
    private sealed class Flaky(IGh inner) : IGh
    {
        private readonly List<IReadOnlyList<string>> calls = [];

        public int Outage { get; set; }

        public List<string> LoseReplyOf { get; set; } = [];

        public IReadOnlyList<IReadOnlyList<string>> Calls => calls;

        public async Task<ProcessResult> RunAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken)
        {
            calls.Add([.. argv]);
            if (Outage != 0)
            {
                Outage = Outage > 0 ? Outage - 1 : Outage;
                return new ProcessResult(1, "", NetworkDown, false);
            }

            var result = await inner.RunAsync(argv, cancellationToken);
            var operation = argv switch
            {
                ["api", "-X", "POST", var path, ..] when path.EndsWith("/comments", StringComparison.Ordinal) => "post",
                ["api", "-X", "PATCH", ..] => "edit",
                _ => null,
            };
            if (operation is not null && LoseReplyOf.Remove(operation))
            {
                return new ProcessResult(1, "", NetworkDown, false);
            }

            return result;
        }
    }
}
