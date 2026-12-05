using global::System.Globalization;
using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;
using Xunit;
using static AgentTools.Claims.Tests.ForgeLandWorld;

namespace AgentTools.Claims.Tests;

/// <summary>forge-claim <c>land hold --seconds N</c> (D13): the beater that keeps the lease of the lock at <c>--sha</c> beating.
/// Ports test_hold_beats_every_sixty_seconds_while_the_lock_is_at_its_sha, test_hold_answers_not_held_once_the_lock_moved,
/// test_hold_with_no_lease_answers_unleased_and_writes_nothing, test_a_beater_whose_owner_is_gone_stops_beating_and_lets_the_lease_lapse
/// and test_a_beater_with_a_live_owner_beats_to_its_end of tests/test_forge_land_lease.py.</summary>
public sealed class ForgeLandHoldTests
{
    private const string Leases = "refs/agent-locks/land-lease/main/";
    private const string Start = "Thu Nov 26 07:28:26 2026";

    // The forge's clock, in seconds, when the test begins: 2026-11-06T10:00:00Z.
    private const long Epoch = 1793959200;

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    /// <summary>The production land processes of a hold, over a ps that answers the owner's recorded line for <paramref name="reads"/>
    /// reads, then nothing (exit 1), as ps does for a pid that is gone: the owner check is the production one, only ps is fake.</summary>
    private sealed class Owners
    {
        private readonly int reads;
        private int read;

        public Owners(int reads)
        {
            this.reads = reads;
            Processes = new LandProcesses(_ => null, Ps);
        }

        public LandProcesses Processes { get; }

        /// <summary>The pid of each ps asked, in order.</summary>
        public List<string> Asked { get; } = [];

        private Task<ProcessResult> Ps(IReadOnlyList<string> arguments, TimeSpan timeout, CancellationToken cancellationToken)
        {
            Asked.Add(arguments[3]);
            return Task.FromResult(++read <= reads
                ? new ProcessResult(0, $"    50 {Start} claude\n", "", false)
                : new ProcessResult(1, "", "", false));
        }
    }

    /// <summary>A gh over the world that, as the first lease is written, has a release delete the lock and every lease first: the
    /// release that runs between the hold's reads and its write.</summary>
    private sealed class Releasing(ForgeLandWorld world) : IGh
    {
        private bool released;

        public async Task<ProcessResult> RunAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken)
        {
            if (!released
                && argv.Take(4).SequenceEqual(["api", "-X", "POST", $"repos/{Slug}/git/refs"])
                && argv.Any(part => part.StartsWith($"ref={Leases}", StringComparison.Ordinal)))
            {
                released = true;
                world.Refs.Set(Ref, null);
                foreach (var lease in world.Refs.Refs().Keys.Where(name => name.StartsWith(Leases, StringComparison.Ordinal)))
                {
                    world.Refs.Set(lease, null);
                }
            }

            return await world.Refs.RunAsync(argv, cancellationToken);
        }
    }

    /// <summary>The forge's clock <paramref name="elapsed"/> seconds after the test began.</summary>
    private static void ServerAt(ForgeLandWorld world, double elapsed) =>
        world.Refs.Scripted.Respond(
            ForgeClaimWorld.Now,
            stdout: $"HTTP/2.0 200 OK\r\nDate: {DateTimeOffset.FromUnixTimeSeconds(Epoch + (long)elapsed).ToString("R", CultureInfo.InvariantCulture)}\r\n\r\n{{}}");

    private static ForgeLandWorld Leased(long since, long beat)
    {
        var world = new ForgeLandWorld(A);
        world.Pulls(A, LandPull(11, sha: A));
        world.Refs.Set($"{Leases}{Epoch + since}-11-{Epoch + beat}", A);
        ServerAt(world, 0);
        return world;
    }

    private static async Task<(int Exit, JsonObject Out)> Hold(ForgeLandWorld world, FakeLandClock clock, ILandProcesses? processes, params string[] extra)
    {
        var command = new ForgeClaimCommand(
            new ForgeClaim(world.Forge, new ClaimHost(_ => null)),
            NullLogger<ForgeClaimCommand>.Instance,
            land: new ForgeLand(world.Forge, clock, processes));
        var output = new StringWriter();
        var exit = await command.RunAsync(["land", "hold", "--repo", Slug, "--branch", Branch, "--sha", A, .. extra], output, Token);
        return (exit, (JsonObject)JsonNode.Parse(output.ToString())!);
    }

    /// <summary>The beats written, as seconds after the test began: the lease refs the beater created.</summary>
    private static long[] Beats(ForgeLandWorld world) =>
        [.. world.Calls
            .Where(call => call.Take(4).SequenceEqual(["api", "-X", "POST", $"repos/{Slug}/git/refs"]))
            .SelectMany(call => call.Where(part => part.StartsWith($"ref={Leases}", StringComparison.Ordinal)))
            .Select(part => long.Parse(part[(part.LastIndexOf('-') + 1)..], CultureInfo.InvariantCulture) - Epoch)];

    [Fact]
    public async Task ABeaterWhoseOwnerIsGoneStopsBeatingAndLetsTheLeaseLapse()
    {
        // C2: a lander that died with its pull request open must not keep the lock for the 40-minute bound.
        var world = Leased(0, 0);
        var owners = new Owners(2);

        var (exit, answer) = await Hold(world, new FakeLandClock(elapsed => ServerAt(world, elapsed)), owners.Processes, "--seconds", "3000", "--owner", "77", "--owner-start", Start);

        Assert.Equal((0, "abandoned"), (exit, answer["verdict"]!.GetValue<string>()));
        Assert.Equal([60], Beats(world)); // the lease written at 0 stands; the beat at 60 is the last, and none follows the owner's death at 120
        Assert.Equal(["77", "77", "77"], owners.Asked);
    }

    [Fact]
    public async Task ABeaterWithALiveOwnerBeatsToItsEnd()
    {
        var world = Leased(0, 0);

        var (exit, answer) = await Hold(world, new FakeLandClock(elapsed => ServerAt(world, elapsed)), new Owners(int.MaxValue).Processes, "--seconds", "120", "--owner", "77", "--owner-start", Start);

        Assert.Equal((0, "held"), (exit, answer["verdict"]!.GetValue<string>()));
        Assert.Equal([60, 120], Beats(world));
    }

    [Fact]
    public async Task HoldBeatsEverySixtySecondsWhileTheLockIsAtItsSha()
    {
        var world = Leased(-30, -30);
        var clock = new FakeLandClock(elapsed => ServerAt(world, elapsed));

        var (exit, answer) = await Hold(world, clock, null, "--seconds", "180");

        Assert.Equal((0, "held"), (exit, answer["verdict"]!.GetValue<string>()));
        Assert.Equal([0, 60, 120, 180], Beats(world));
        Assert.Equal([60, 60, 60], clock.Slept.Select(span => (int)span.TotalSeconds));
        Assert.Equal((Epoch - 30, Epoch + 180, 210, 11), (answer["lease"]!["since"]!.GetValue<long>(), answer["lease"]!["beat"]!.GetValue<long>(), answer["held_s"]!.GetValue<int>(), answer["pr"]!.GetValue<int>()));
        Assert.Equal(new Dictionary<string, string> { [Ref] = A, [$"{Leases}{Epoch - 30}-11-{Epoch + 180}"] = A }, world.Refs.Refs());
    }

    [Fact]
    public async Task ABeaterSleepsOnlyWhatIsLeftOfItsSeconds()
    {
        var world = Leased(0, 0);
        var clock = new FakeLandClock(elapsed => ServerAt(world, elapsed));

        var (_, answer) = await Hold(world, clock, null, "--seconds", "90");

        Assert.Equal("held", answer["verdict"]!.GetValue<string>());
        Assert.Equal([60, 30], clock.Slept.Select(span => (int)span.TotalSeconds));
    }

    [Fact]
    public async Task HoldAnswersNotHeldOnceTheLockMovedAndStopsBeating()
    {
        var world = Leased(0, 0);
        world.Pulls(B, LandPull(13, sha: B));
        var clock = new FakeLandClock(elapsed =>
        {
            ServerAt(world, elapsed);
            if (elapsed >= 70)
            {
                world.Refs.Set(Ref, B);
            }
        });

        var (exit, answer) = await Hold(world, clock, null, "--seconds", "300");

        Assert.Equal((3, "not_held", B, 13), (exit, answer["verdict"]!.GetValue<string>(), answer["lock_sha"]!.GetValue<string>(), answer["pr"]!.GetValue<int>()));
        Assert.Equal([60], Beats(world));
    }

    [Fact]
    public async Task HoldWithNoLeaseAnswersUnleasedAndWritesNothing()
    {
        var world = new ForgeLandWorld(A);
        world.Pulls(A, LandPull(11, sha: A));
        ServerAt(world, 0);

        var (exit, answer) = await Hold(world, new FakeLandClock(), null, "--seconds", "60");

        Assert.Equal((0, "unleased", A), (exit, answer["verdict"]!.GetValue<string>(), answer["lock_sha"]!.GetValue<string>()));
        Assert.Empty(world.Writes());
    }

    [Fact]
    public async Task ABeatThatAReleaseLandedBeforeItsWriteIsTakenBackAndAnsweredNotHeld()
    {
        var world = Leased(-30, -30);
        var command = new ForgeClaimCommand(
            new ForgeClaim(world.Forge, new ClaimHost(_ => null)),
            NullLogger<ForgeClaimCommand>.Instance,
            land: new ForgeLand(new Forge(new Releasing(world), NullLogger<Forge>.Instance), new FakeLandClock(), null));
        var output = new StringWriter();

        var exit = await command.RunAsync(["land", "hold", "--repo", Slug, "--branch", Branch, "--sha", A, "--seconds", "0"], output, Token);

        var answer = (JsonObject)JsonNode.Parse(output.ToString())!;
        Assert.Equal((3, "not_held"), (exit, answer["verdict"]!.GetValue<string>()));
        Assert.Empty(world.Refs.Refs()); // the lease the late beat wrote is deleted again: no lease outlives the lock
    }

    [Theory]
    [InlineData("2147483648")]
    [InlineData("-2147483649")]
    public async Task AnOwnerBeyondThePidRangeIsGoneAndEndsTheHoldAbandoned(string owner)
    {
        var world = Leased(0, 0);
        var owners = new Owners(int.MaxValue);

        var (exit, answer) = await Hold(world, new FakeLandClock(), owners.Processes, "--seconds", "60", "--owner", owner, "--owner-start", Start);

        Assert.Equal((0, "abandoned"), (exit, answer["verdict"]!.GetValue<string>()));
        Assert.Empty(owners.Asked); // no process has such a pid, so ps is not asked
        Assert.Empty(Beats(world));
    }
}
