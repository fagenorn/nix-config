using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;
using Xunit;
using static AgentTools.Claims.Tests.ForgeLandWorld;

namespace AgentTools.Claims.Tests;

/// <summary>TransientRetryTest of the removed Python test_forge_land_lock (issue 740 D3), its acquire tests and the status half of
/// test_wait_and_status_run_once: a one-shot land <c>acquire</c> retries whole on a transient forge error (three tries, the
/// injected 20 s then 40 s between them) and carries one <see cref="LandAttempts"/> across the tries; <c>status</c> runs once.</summary>
public sealed class ForgeLandRetryTests
{
    private const string NetworkDown = "Post \"https://api.github.com/graphql\": dial tcp 20.250.119.72:443: connect: network is unreachable";
    private static readonly TimeSpan[] Backoff = [TimeSpan.FromSeconds(20), TimeSpan.FromSeconds(40)];

    private readonly List<TimeSpan> slept = [];

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private async Task<(int Exit, JsonObject Out)> Run(IGh gh, string action, string sha)
    {
        var forge = new Forge(gh, NullLogger<Forge>.Instance);
        var command = new ForgeClaimCommand(
            new ForgeClaim(forge, new ClaimHost(_ => null, new StubLiveness())),
            NullLogger<ForgeClaimCommand>.Instance,
            (span, _) =>
            {
                slept.Add(span);
                return Task.CompletedTask;
            },
            new ForgeLand(forge, new FakeLandClock()));
        var output = new StringWriter();
        var exit = await command.RunAsync(["land", action, "--repo", Slug, "--branch", Branch, "--sha", sha], output, Token);
        var text = output.ToString();
        Assert.Equal(text.Length - 1, text.IndexOf('\n'));
        return (exit, (JsonObject)JsonNode.Parse(text)!);
    }

    private static string Verdict(JsonObject answer) => answer["verdict"]!.GetValue<string>();

    private static bool IsSwap(IReadOnlyList<string> argv) =>
        argv.Count > 1 && argv[1] == "graphql" && argv.Any(part => part.Contains("updateRefs(", StringComparison.Ordinal));

    private static bool IsCreate(IReadOnlyList<string> argv) => argv is ["api", "-X", "POST", var path, ..] && path == $"repos/{Slug}/git/refs";

    /// <summary>A gh over <paramref name="inner"/> that answers <paramref name="outage"/> calls (all when negative) with a network
    /// failure first, and may rewrite the answer to a call it forwarded (its write is applied either way).</summary>
    private sealed class Flaky(IGh inner, int outage = 0, Func<IReadOnlyList<string>, bool>? loseReply = null) : IGh
    {
        private int remaining = outage;
        private bool lost;

        public async Task<ProcessResult> RunAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken)
        {
            if (remaining != 0)
            {
                remaining = remaining > 0 ? remaining - 1 : remaining;
                return new ProcessResult(1, "", NetworkDown, false);
            }

            var reply = await inner.RunAsync(argv, cancellationToken);
            if (!lost && loseReply is not null && loseReply(argv))
            {
                lost = true;
                return new ProcessResult(1, "", NetworkDown, false);
            }

            return reply;
        }
    }

    [Fact]
    public async Task AcquireAfterTwoNetworkFailuresIsAcquired()
    {
        var world = new ForgeLandWorld();
        world.Pulls(A, LandPull(11, sha: A));

        var (exit, answer) = await Run(new Flaky(world.Refs, 2), "acquire", A);

        Assert.Equal((0, "acquired", A), (exit, Verdict(answer), answer["lock_sha"]!.GetValue<string>()));
        Assert.Equal(Backoff, slept);
    }

    [Fact]
    public async Task AcquireRetriedAfterItsCreateLostItsReplyIsAcquired()
    {
        // The retry cannot tell its own lost-reply create from a lock already held, so it reports acquired: the programs
        // recheck the base before merging on acquired, never on already_held.
        var world = new ForgeLandWorld();
        world.Pulls(A, LandPull(11, sha: A));

        var (exit, answer) = await Run(new Flaky(world.Refs, loseReply: IsCreate), "acquire", A);

        Assert.Equal((0, "acquired", A), (exit, Verdict(answer), answer["lock_sha"]!.GetValue<string>()));
        Assert.Equal(new Dictionary<string, string> { [Ref] = A }, world.Refs.Refs());
        Assert.Equal([Backoff[0]], slept);
    }

    [Fact]
    public async Task AcquireRetriedAfterAnUnapplied502SwapTakesTheClosedLock()
    {
        var world = new ForgeLandWorld(B);
        world.Pulls(A, LandPull(11, sha: A));
        world.Pulls(B, LandPull(12, "closed", true, sha: B));
        var failed = false;
        var gh = new Tap(world.Refs, argv =>
        {
            if (!IsSwap(argv) || failed)
            {
                return null;
            }

            failed = true;
            return new ProcessResult(1, "", "gh: Bad Gateway (HTTP 502)", false);
        });

        var (exit, answer) = await Run(gh, "acquire", A);

        Assert.Equal((0, "acquired", A), (exit, Verdict(answer), answer["lock_sha"]!.GetValue<string>()));
        Assert.Equal(new Dictionary<string, string> { [Ref] = A }, world.Refs.Refs());
        Assert.Equal([Backoff[0]], slept);
    }

    [Fact]
    public async Task ALastingOutageIsErrorTransientAfterThreeTries()
    {
        var world = new ForgeLandWorld(A);
        world.Pulls(A, LandPull(11, sha: A));

        var (exit, answer) = await Run(new Flaky(world.Refs, -1), "acquire", A);

        Assert.Equal((1, "error", true), (exit, Verdict(answer), answer["transient"]!.GetValue<bool>()));
        Assert.Equal(Backoff, slept);
    }

    [Fact]
    public async Task StatusRunsOnce()
    {
        var world = new ForgeLandWorld(B);
        world.Pulls(A, LandPull(11, sha: A));

        var (exit, answer) = await Run(new Flaky(world.Refs, -1), "status", A);

        Assert.Equal((1, "error", true), (exit, Verdict(answer), answer["transient"]!.GetValue<bool>()));
        Assert.Empty(slept);
    }

    /// <summary>A gh over <paramref name="inner"/> that answers the calls <paramref name="answer"/> returns a result for itself.</summary>
    private sealed class Tap(IGh inner, Func<IReadOnlyList<string>, ProcessResult?> answer) : IGh
    {
        public Task<ProcessResult> RunAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken) =>
            answer(argv) is { } own ? Task.FromResult(own) : inner.RunAsync(argv, cancellationToken);
    }
}
