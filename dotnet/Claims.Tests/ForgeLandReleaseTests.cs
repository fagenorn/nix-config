using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;
using Xunit;
using static AgentTools.Claims.Tests.ForgeLandWorld;

namespace AgentTools.Claims.Tests;

/// <summary>forge-claim <c>land release</c>: the lock deleted by compare-and-swap at the caller's sha, the answer classified by
/// a re-read, the leases at that sha dropped with it, and the whole verb retried on a transient error. Ports the release tests
/// of ReleaseStatusTest, the delete test of CasTransportTest, the release tests of TransientRetryTest and
/// ConcurrencyTest.test_wrong_release_through_the_cli of the removed Python test_forge_land_lock (every .NET run goes through the command
/// itself, so the last is the wrong-release test).</summary>
public sealed class ForgeLandReleaseTests
{
    private const string NetworkDown = "Post \"https://api.github.com/graphql\": dial tcp 20.250.119.72:443: connect: network is unreachable";
    private static readonly TimeSpan[] Backoff = [TimeSpan.FromSeconds(20), TimeSpan.FromSeconds(40)];
    private static readonly IReadOnlyList<string> LockRead = ["api", $"repos/{Slug}/git/ref/agent-locks/land/{Branch}"];
    private const string Leases = "refs/agent-locks/land-lease/main/";

    private readonly List<TimeSpan> slept = [];

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private async Task<(int Exit, JsonObject Out)> Run(IGh gh, string sha)
    {
        var forge = new Forge(gh, NullLogger<Forge>.Instance);
        var command = new ForgeClaimCommand(
            new ForgeClaim(forge, new ClaimHost(_ => null, new StubLiveness())),
            NullLogger<ForgeClaimCommand>.Instance,
            (span, _) =>
            {
                slept.Add(span);
                return Task.CompletedTask;
            });
        var output = new StringWriter();
        var exit = await command.RunAsync(["land", "release", "--repo", Slug, "--branch", Branch, "--sha", sha], output, Token);
        var text = output.ToString();
        Assert.Equal(text.Length - 1, text.IndexOf('\n'));
        return (exit, (JsonObject)JsonNode.Parse(text)!);
    }

    private static string Verdict(JsonObject answer) => answer["verdict"]!.GetValue<string>();

    private static bool IsSwap(IReadOnlyList<string> argv) =>
        argv.Count > 1 && argv[1] == "graphql" && argv.Any(part => part.Contains("updateRefs(", StringComparison.Ordinal));

    private static IReadOnlyList<IReadOnlyList<string>> Swaps(ForgeLandWorld world) => [.. world.Calls.Where(IsSwap)];

    /// <summary>A gh over <paramref name="inner"/> that answers the calls <paramref name="answer"/> returns a result for itself,
    /// and may lose the reply of a call it forwarded (<paramref name="loseReply"/>, once: the call is applied all the same).</summary>
    private sealed class Tap(IGh inner, Func<IReadOnlyList<string>, ProcessResult?>? answer = null, Func<IReadOnlyList<string>, bool>? loseReply = null, int outage = 0, Func<Task>? whenLost = null) : IGh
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

            if (answer?.Invoke(argv) is { } own)
            {
                return own;
            }

            var reply = await inner.RunAsync(argv, cancellationToken);
            if (!lost && loseReply is not null && loseReply(argv))
            {
                lost = true;
                if (whenLost is not null)
                {
                    await whenLost();
                }

                return new ProcessResult(1, "", NetworkDown, false);
            }

            return reply;
        }
    }

    private static ProcessResult Failed(string stderr) => new(1, "", stderr, false);

    private static ProcessResult ReportedApplied() =>
        new(0, new JsonObject { ["data"] = new JsonObject { ["updateRefs"] = new JsonObject { ["clientMutationId"] = null } } }.ToJsonString(), "", false);

    [Fact]
    public async Task AReleaseDeletesTheLockByCas()
    {
        var world = new ForgeLandWorld(A);

        var (exit, answer) = await Run(world.Refs, A);

        Assert.Equal((0, "released"), (exit, Verdict(answer)));
        Assert.Empty(world.Refs.Refs());
        var swap = Assert.Single(Swaps(world));
        Assert.Equal([$"before={A}", $"after={ForgeMarkers.ZeroOid}"], [swap[^3], swap[^1]]);
        Assert.Equal(["api", $"repos/{Slug}", "--jq", ".node_id"], world.Calls[0]);
        Assert.Equal(LockRead, world.Calls[2]); // no read of the lock comes before the delete
    }

    [Fact]
    public async Task AReleaseWithAWrongBeforeShaChangesNothingAndNamesTheHolder()
    {
        var world = new ForgeLandWorld(B);
        world.Pulls(B, LandPull(12, sha: B));
        world.Closing(12, 7);
        world.Claimed(7, Other);

        var (exit, answer) = await Run(world.Refs, A);

        Assert.Equal((3, "not_held", B, 12, Other), (exit, Verdict(answer), answer["lock_sha"]!.GetValue<string>(), answer["pr"]!.GetValue<int>(), answer["by"]!.GetValue<string>()));
        Assert.Equal(new Dictionary<string, string> { [Ref] = B }, world.Refs.Refs());
    }

    [Fact]
    public async Task ARepeatReleaseIsReleased()
    {
        var world = new ForgeLandWorld();

        var (exit, answer) = await Run(world.Refs, A);

        Assert.Equal((0, "released"), (exit, Verdict(answer)));
    }

    [Fact]
    public async Task AFailedDeleteThatLeavesTheLockIsAForgeError()
    {
        foreach (var (failure, code) in new (ProcessResult, string)[] { (Failed("gh: Server Error"), "gh_failed"), (new ProcessResult(-1, "", "", true), "gh_timeout") })
        {
            var world = new ForgeLandWorld(A);

            var (exit, answer) = await Run(new Tap(world.Refs, argv => IsSwap(argv) ? failure : null), A);

            Assert.Equal((1, "error", code), (exit, Verdict(answer), answer["error"]!.GetValue<string>()));
            Assert.Equal(new Dictionary<string, string> { [Ref] = A }, world.Refs.Refs());
        }
    }

    [Fact]
    public async Task AFailedDeleteThatLeavesTheLockKeepsTheLeasesAtItsSha()
    {
        // The lock is still the caller's and a holder may still beat its lease: a release that failed drops nothing.
        var world = new ForgeLandWorld(A);
        await world.Forge.PostAllowingAsync($"repos/{Slug}/git/refs", [KeyValuePair.Create("ref", Leases + "5-11-9"), KeyValuePair.Create("sha", A)], [], Token);

        var (exit, answer) = await Run(new Tap(world.Refs, argv => IsSwap(argv) && argv.Contains($"name={Ref}") ? Failed("gh: Forbidden (HTTP 403)") : null), A);

        Assert.Equal((1, "error"), (exit, Verdict(answer)));
        Assert.Equal(new Dictionary<string, string> { [Ref] = A, [Leases + "5-11-9"] = A }, world.Refs.Refs());
    }

    [Fact]
    public async Task AnUnappliedDeleteKeepsItsTransportClass()
    {
        (ProcessResult Failure, string Code, bool Transient)[] rows =
        [
            (Failed("gh: Bad Gateway (HTTP 502)"), "gh_failed", true),
            (new ProcessResult(-1, "", "", true), "gh_timeout", true),
            (Failed("gh: Forbidden (HTTP 403)"), "gh_failed", false),
        ];
        foreach (var (failure, code, transient) in rows)
        {
            var world = new ForgeLandWorld(A);
            slept.Clear();

            var (exit, answer) = await Run(new Tap(world.Refs, argv => IsSwap(argv) ? failure : null), A);

            Assert.Equal((1, code, transient), (exit, answer["error"]!.GetValue<string>(), answer["transient"]!.GetValue<bool>()));
            Assert.Equal(new Dictionary<string, string> { [Ref] = A }, world.Refs.Refs());
        }
    }

    [Fact]
    public async Task ADeleteReportedAppliedThatLeftTheLockIsNotTransient()
    {
        var world = new ForgeLandWorld(A);

        var (exit, answer) = await Run(new Tap(world.Refs, argv => IsSwap(argv) ? ReportedApplied() : null), A);

        Assert.Equal((1, "gh_failed", false), (exit, answer["error"]!.GetValue<string>(), answer["transient"]!.GetValue<bool>()));
        Assert.Equal(new Dictionary<string, string> { [Ref] = A }, world.Refs.Refs());
        Assert.Empty(slept);
    }

    [Fact]
    public async Task ADeleteThatAppliedWhileReportingFailureIsReleased()
    {
        var world = new ForgeLandWorld(A);

        var (exit, answer) = await Run(new Tap(world.Refs, loseReply: IsSwap), A);

        Assert.Equal((0, "released"), (exit, Verdict(answer)));
        Assert.Empty(slept);
        Assert.Empty(world.Refs.Refs());
    }

    [Fact]
    public async Task ReleaseRetriedAfterItsRereadLostItsReplyIsReleased()
    {
        var world = new ForgeLandWorld(A);

        var (exit, answer) = await Run(new Tap(world.Refs, loseReply: argv => argv.SequenceEqual(LockRead)), A);

        Assert.Equal((0, "released"), (exit, Verdict(answer)));
        Assert.Empty(world.Refs.Refs());
        Assert.Equal([Backoff[0]], slept);
    }

    [Fact]
    public async Task ReleaseRetriedAfterAnUnapplied502SwapIsReleased()
    {
        var world = new ForgeLandWorld(A);
        var failed = false;
        var gh = new Tap(world.Refs, argv =>
        {
            if (!IsSwap(argv) || failed)
            {
                return null;
            }

            failed = true;
            return Failed("gh: Bad Gateway (HTTP 502)");
        });

        var (exit, answer) = await Run(gh, A);

        Assert.Equal((0, "released"), (exit, Verdict(answer)));
        Assert.Empty(world.Refs.Refs());
        Assert.Equal([Backoff[0]], slept);
    }

    [Fact]
    public async Task ALastingOutageOnReleaseIsErrorTransientAfterThreeTries()
    {
        var world = new ForgeLandWorld(A);

        var (exit, answer) = await Run(new Tap(world.Refs, outage: -1), A);

        Assert.Equal((1, "error", true), (exit, Verdict(answer), answer["transient"]!.GetValue<bool>()));
        Assert.Equal(Backoff, slept);
    }

    [Fact]
    public async Task ARetriedReleaseNeverTouchesAnotherHoldersLock()
    {
        // The first try's delete applied and its re-read was lost; another caller took the lock before the retry.
        var world = new ForgeLandWorld(A);
        world.Pulls(B, LandPull(12, sha: B));
        var gh = new Tap(
            world.Refs,
            loseReply: argv => argv.SequenceEqual(LockRead),
            whenLost: () => world.Forge.PostAllowingAsync($"repos/{Slug}/git/refs", [KeyValuePair.Create("ref", Ref), KeyValuePair.Create("sha", B)], [], Token));

        var (exit, answer) = await Run(gh, A);

        Assert.Equal((3, "not_held", B), (exit, Verdict(answer), answer["lock_sha"]!.GetValue<string>()));
        Assert.Equal(new Dictionary<string, string> { [Ref] = B }, world.Refs.Refs());
        Assert.Equal([Backoff[0]], slept);
    }

    [Fact]
    public async Task TheLeasesAtTheReleasedShaGoWithTheLockAndAFailedDropIsIgnored()
    {
        var dropped = new ForgeLandWorld(A);
        await dropped.Forge.PostAllowingAsync($"repos/{Slug}/git/refs", [KeyValuePair.Create("ref", Leases + "5-11-9"), KeyValuePair.Create("sha", A)], [], Token);
        await dropped.Forge.PostAllowingAsync($"repos/{Slug}/git/refs", [KeyValuePair.Create("ref", Leases + "5-12-9"), KeyValuePair.Create("sha", B)], [], Token);

        var (exit, answer) = await Run(dropped.Refs, A);

        Assert.Equal((0, "released"), (exit, Verdict(answer)));
        Assert.Equal(new Dictionary<string, string> { [Leases + "5-12-9"] = B }, dropped.Refs.Refs());

        // A lease whose drop is refused stays, and the release is still released.
        var refused = new ForgeLandWorld(A);
        await refused.Forge.PostAllowingAsync($"repos/{Slug}/git/refs", [KeyValuePair.Create("ref", Leases + "5-11-9"), KeyValuePair.Create("sha", A)], [], Token);
        var swaps = 0;
        var gh = new Tap(refused.Refs, argv => IsSwap(argv) && ++swaps > 1 ? Failed("gh: Server Error") : null);

        var (refusedExit, released) = await Run(gh, A);

        Assert.Equal((0, "released"), (refusedExit, Verdict(released)));
        Assert.Equal(new Dictionary<string, string> { [Leases + "5-11-9"] = A }, refused.Refs.Refs());
    }
}
