using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;
using Xunit;
using static AgentTools.Claims.Tests.ForgeLandWorld;

namespace AgentTools.Claims.Tests;

/// <summary>forge-claim <c>land release --keep-place --since</c> (ADR-claims-013): a landing that frees the lock to sync keeps its
/// place by a return registration and a free time written before the delete, and starts the keeper that beats the registration.
/// Ports test_a_release_whose_freed_lock_another_caller_took_before_the_read_back_still_starts_the_beater and
/// test_a_second_keep_place_release_of_the_same_pull_request_changes_nothing of the removed Python test_forge_land_return.</summary>
public sealed class ForgeLandReturnTests
{
    private const string Returns = "refs/agent-locks/land-return/main/";

    // The forge's clock, in seconds, when the test begins: 2026-11-06T10:00:00Z; the tests set it 100 seconds on.
    private const long Epoch = 1793959200;

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private sealed class Keepers : ILandProcesses
    {
        public List<IReadOnlyList<string>> Started { get; } = [];

        /// <summary>What starting raises, as a spawn that cannot be made does; null for a start that answers its pid.</summary>
        public Exception? Failure { get; init; }

        public async Task<int?> StartKeeperAsync(IReadOnlyList<string> argv, bool fromStep, CancellationToken cancellationToken)
        {
            await Task.Yield(); // a start that finishes asynchronously, as the owner lookup does
            Started.Add(argv);
            return Failure is null ? 4343 : throw Failure;
        }

        public Task<bool> OwnerAliveAsync(int pid, string? start, CancellationToken cancellationToken) => Task.FromResult(true);

        public Task<int> StartBeaterAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken) => throw new NotSupportedException();
    }

    /// <summary>A gh that runs <paramref name="after"/> once each call has been applied by <paramref name="inner"/>.</summary>
    private sealed class Tap(IGh inner, Func<IReadOnlyList<string>, Task> after) : IGh
    {
        public async Task<ProcessResult> RunAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken)
        {
            var reply = await inner.RunAsync(argv, cancellationToken);
            await after(argv);
            return reply;
        }
    }

    /// <summary>A gh that loses the reply of the first read of the lock after the delete was applied: the delete went through, the
    /// read-back did not.</summary>
    private sealed class LosesTheReadBack(IGh inner) : IGh
    {
        private bool deleted;
        private bool lost;

        public async Task<ProcessResult> RunAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken)
        {
            var reply = await inner.RunAsync(argv, cancellationToken);
            if (argv.Any(part => part.Contains("updateRefs(", StringComparison.Ordinal)) && argv[^1] == $"after={ForgeMarkers.ZeroOid}")
            {
                deleted = true;
            }
            else if (deleted && !lost && argv.SequenceEqual(["api", $"repos/{Slug}/git/ref/agent-locks/land/{Branch}"]))
            {
                lost = true;
                return new ProcessResult(1, "", "Post \"https://api.github.com/graphql\": dial tcp 20.250.119.72:443: connect: network is unreachable", false);
            }

            return reply;
        }
    }

    private static ForgeLandWorld Freeing(bool holding)
    {
        var world = new ForgeLandWorld(holding ? A : null);
        world.Pulls(A, LandPull(11, sha: A));
        world.Refs.Scripted.Respond(ForgeClaimWorld.Now, stdout: "HTTP/2.0 200 OK\r\nDate: Fri, 06 Nov 2026 10:01:40 GMT\r\n\r\n{}");
        return world;
    }

    private static async Task<(int Exit, JsonObject Out)> Release(IGh gh, Keepers keepers, CancellationToken cancellationToken)
    {
        var forge = new Forge(gh, NullLogger<Forge>.Instance);
        var command = new ForgeClaimCommand(
            new ForgeClaim(forge, new ClaimHost(_ => null, new StubLiveness())),
            NullLogger<ForgeClaimCommand>.Instance,
            (_, _) => Task.CompletedTask,
            new ForgeLand(forge, new FakeLandClock(), keepers));
        var output = new StringWriter();
        var exit = await command.RunAsync(["land", "release", "--repo", Slug, "--branch", Branch, "--sha", A, "--keep-place", "--since", Epoch.ToString(global::System.Globalization.CultureInfo.InvariantCulture)], output, cancellationToken);
        return (exit, (JsonObject)JsonNode.Parse(output.ToString())!);
    }

    private static Dictionary<string, string> Returned(ForgeLandWorld world) =>
        world.Refs.Refs().Where(pair => pair.Key.StartsWith(Returns, StringComparison.Ordinal)).ToDictionary(pair => pair.Key[Returns.Length..], pair => pair.Value);

    [Fact]
    public async Task AReleaseWhoseFreedLockAnotherCallerTookBeforeTheReadBackStillStartsTheBeater()
    {
        var world = Freeing(true);
        var keepers = new Keepers();
        var gh = new Tap(world.Refs, async argv =>
        {
            if (argv.Any(part => part.Contains("updateRefs(", StringComparison.Ordinal)) && argv[^1] == $"after={ForgeMarkers.ZeroOid}")
            {
                // 12 creates the free lock between the delete and the read-back.
                await world.Forge.PostAllowingAsync($"repos/{Slug}/git/refs", [KeyValuePair.Create("ref", Ref), KeyValuePair.Create("sha", B)], [], Token);
            }
        });

        var (exit, answer) = await Release(gh, keepers, Token);

        Assert.Equal((0, "released", Epoch, 11, 4343), (exit, answer["verdict"]!.GetValue<string>(), answer["place"]!["since"]!.GetValue<long>(), answer["place"]!["pr"]!.GetValue<int>(), answer["pid"]!.GetValue<int>()));
        var started = Assert.Single(keepers.Started); // without a keeper the registration lapses and a later waiter jumps ahead
        Assert.Equal(["land", "keep", "--repo", Slug, "--branch", Branch, "--sha", A, "--pr", "11", "--since", Epoch.ToString(global::System.Globalization.CultureInfo.InvariantCulture), "--seconds", "2400"], started);
        Assert.Equal(B, world.Refs.Refs()[Ref]);
        Assert.Equal(new Dictionary<string, string> { [$"{Epoch}-11-{Epoch + 100}"] = A, [$"freed-11-{Epoch + 100}"] = A }, Returned(world));
    }

    [Fact]
    public async Task ASecondKeepPlaceReleaseOfTheSamePullRequestChangesNothing()
    {
        var world = Freeing(true);
        var keepers = new Keepers();
        await Release(world.Refs, keepers, Token);
        var refs = world.Refs.Refs();
        Assert.Single(keepers.Started);

        var (exit, answer) = await Release(world.Refs, keepers, Token);

        Assert.Equal((0, "released", Epoch, 11), (exit, answer["verdict"]!.GetValue<string>(), answer["place"]!["since"]!.GetValue<long>(), answer["place"]!["pr"]!.GetValue<int>()));
        Assert.Null(answer["pid"]);
        Assert.Single(keepers.Started);
        Assert.Equal(refs, world.Refs.Refs());
    }

    [Fact]
    public async Task AReleaseRetriedAfterItsReadBackWasLostStillStartsTheKeeperOnce()
    {
        var world = Freeing(true);
        var keepers = new Keepers();

        var (exit, answer) = await Release(new LosesTheReadBack(world.Refs), keepers, Token);

        Assert.Equal((0, "released", Epoch, 11, 4343), (exit, answer["verdict"]!.GetValue<string>(), answer["place"]!["since"]!.GetValue<long>(), answer["place"]!["pr"]!.GetValue<int>(), answer["pid"]!.GetValue<int>()));
        Assert.Single(keepers.Started); // the retry found the registration it had written and must still keep it beating
        Assert.DoesNotContain(Ref, world.Refs.Refs().Keys);
        Assert.Equal(new Dictionary<string, string> { [$"{Epoch}-11-{Epoch + 100}"] = A, [$"freed-11-{Epoch + 100}"] = A }, Returned(world));
    }

    [Fact]
    public async Task AKeeperThatCannotBeStartedLeavesTheReleaseAnsweredWithNoPid()
    {
        var world = Freeing(true);
        var keepers = new Keepers { Failure = new UnauthorizedAccessException("the spawn record is not writable") };

        var (exit, answer) = await Release(world.Refs, keepers, Token);

        Assert.Equal((0, "released", Epoch, 11), (exit, answer["verdict"]!.GetValue<string>(), answer["place"]!["since"]!.GetValue<long>(), answer["place"]!["pr"]!.GetValue<int>()));
        Assert.Null(answer["pid"]);
        Assert.Single(keepers.Started);
        Assert.False(world.Refs.Refs().ContainsKey(Ref));
    }
}
