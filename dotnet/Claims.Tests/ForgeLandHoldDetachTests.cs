using global::System.Globalization;
using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;
using Xunit;
using static AgentTools.Claims.Tests.ForgeLandWorld;

namespace AgentTools.Claims.Tests;

/// <summary>forge-claim <c>land hold --detach</c> (D13): one beat, then one background <c>hold</c> beater. Ports the detach tests of
/// the removed Python test_forge_land_lease, and the uncaught <c>OSError</c> of <c>spawn_beater</c> in <c>_detach</c>.</summary>
public sealed class ForgeLandHoldDetachTests
{
    private const string Leases = "refs/agent-locks/land-lease/main/";

    // The forge's clock, in seconds: 2026-11-06T10:00:00Z.
    private const long Epoch = 1793959200;

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private sealed class Beaters : ILandProcesses
    {
        public List<IReadOnlyList<string>> Started { get; } = [];

        /// <summary>What starting raises, as a spawn that cannot be made does; null for a start that answers its pid.</summary>
        public Exception? Failure { get; init; }

        public Task<int?> StartKeeperAsync(IReadOnlyList<string> argv, bool fromStep, CancellationToken cancellationToken) => throw new NotSupportedException();

        public Task<bool> OwnerAliveAsync(int pid, string? start, CancellationToken cancellationToken) => Task.FromResult(true);

        public async Task<int> StartBeaterAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken)
        {
            await Task.Yield(); // a start that finishes asynchronously, as the owner lookup does
            Started.Add(argv);
            return Failure is null ? 4343 : throw Failure;
        }
    }

    private static ForgeLandWorld Leased()
    {
        var world = new ForgeLandWorld(A);
        world.Pulls(A, LandPull(11, sha: A));
        world.Refs.Set($"{Leases}{Epoch - 500}-11-{Epoch - 100}", A);
        world.Refs.Scripted.Respond(
            ForgeClaimWorld.Now,
            stdout: $"HTTP/2.0 200 OK\r\nDate: {DateTimeOffset.FromUnixTimeSeconds(Epoch).ToString("R", CultureInfo.InvariantCulture)}\r\n\r\n{{}}");
        return world;
    }

    private static async Task<(int Exit, string Output)> Run(ForgeLandWorld world, ILandProcesses processes, params string[] action)
    {
        var command = new ForgeClaimCommand(
            new ForgeClaim(world.Forge, new ClaimHost(_ => null, new StubLiveness())),
            NullLogger<ForgeClaimCommand>.Instance,
            land: new ForgeLand(world.Forge, new FakeLandClock(), processes));
        var output = new StringWriter();
        var exit = await command.RunAsync(["land", .. action], output, Token);
        return (exit, output.ToString());
    }

    private static string[] Hold(params string[] extra) => ["hold", "--repo", Slug, "--branch", Branch, "--sha", A, .. extra];

    private static int Beats(ForgeLandWorld world) =>
        world.Calls.Count(call => call.Take(4).SequenceEqual(["api", "-X", "POST", $"repos/{Slug}/git/refs"])
            && call.Any(part => part.StartsWith($"ref={Leases}", StringComparison.Ordinal)));

    [Fact]
    public async Task HoldDetachBeatsOnceAndStartsExactlyOneBeaterForTheWholeStep()
    {
        var world = Leased();
        var beaters = new Beaters();

        var (exit, output) = await Run(world, beaters, Hold("--detach"));

        var answer = (JsonObject)JsonNode.Parse(output)!;
        Assert.Equal((0, "beating", 3000, 4343, 11, A), (exit, answer["verdict"]!.GetValue<string>(), answer["seconds"]!.GetValue<int>(), answer["pid"]!.GetValue<int>(), answer["pr"]!.GetValue<int>(), answer["lock_sha"]!.GetValue<string>()));
        Assert.Equal((Epoch - 500, Epoch), (answer["lease"]!["since"]!.GetValue<long>(), answer["lease"]!["beat"]!.GetValue<long>()));
        Assert.Equal(1, Beats(world));
        var argv = Assert.Single(beaters.Started);
        Assert.Equal(["land", "hold", "--repo", Slug, "--branch", Branch, "--sha", A, "--seconds", "3000"], argv);
    }

    [Fact]
    public async Task ASecondsOfDetachIsPassedThroughToTheBeater()
    {
        var beaters = new Beaters();

        var (_, output) = await Run(Leased(), beaters, Hold("--detach", "--seconds", "600"));

        Assert.Equal(600, JsonNode.Parse(output)!["seconds"]!.GetValue<int>());
        Assert.Equal(["land", "hold", "--repo", Slug, "--branch", Branch, "--sha", A, "--seconds", "600"], Assert.Single(beaters.Started));
    }

    [Fact]
    public async Task ALockThatMovedOrHasNoLeaseStartsNoBeater()
    {
        var moved = Leased();
        moved.Pulls(B, LandPull(13, sha: B));
        moved.Refs.Set(Ref, B);
        var unleased = new ForgeLandWorld(A);
        unleased.Pulls(A, LandPull(11, sha: A));
        unleased.Refs.Scripted.Respond(
            ForgeClaimWorld.Now,
            stdout: $"HTTP/2.0 200 OK\r\nDate: {DateTimeOffset.FromUnixTimeSeconds(Epoch).ToString("R", CultureInfo.InvariantCulture)}\r\n\r\n{{}}");
        var beaters = new Beaters();

        var (movedExit, movedOut) = await Run(moved, beaters, Hold("--detach"));
        var (unleasedExit, unleasedOut) = await Run(unleased, beaters, Hold("--detach"));

        Assert.Equal((3, "not_held"), (movedExit, JsonNode.Parse(movedOut)!["verdict"]!.GetValue<string>()));
        Assert.Equal((0, "unleased"), (unleasedExit, JsonNode.Parse(unleasedOut)!["verdict"]!.GetValue<string>()));
        Assert.Empty(beaters.Started);
    }

    [Fact]
    public async Task APlainHoldStartsNoBeater()
    {
        var beaters = new Beaters();

        var (_, output) = await Run(Leased(), beaters, Hold("--seconds", "0"));

        Assert.Equal("held", JsonNode.Parse(output)!["verdict"]!.GetValue<string>());
        Assert.Empty(beaters.Started);
    }

    [Fact]
    public async Task AFailedBeaterStartPropagatesAsInPython()
    {
        // spawn_beater's OSError rises out of _detach uncaught: no beating line is answered, and the command is not given a new answer.
        var world = Leased();
        var beaters = new Beaters { Failure = new ProcessNotStarted("forge-claim: not found or not executable") };
        var command = new ForgeClaimCommand(
            new ForgeClaim(world.Forge, new ClaimHost(_ => null, new StubLiveness())),
            NullLogger<ForgeClaimCommand>.Instance,
            land: new ForgeLand(world.Forge, new FakeLandClock(), beaters));
        var output = new StringWriter();

        await Assert.ThrowsAsync<ProcessNotStarted>(() => command.RunAsync(["land", .. Hold("--detach")], output, Token));

        Assert.Equal(1, Beats(world));
        Assert.Single(beaters.Started);
        Assert.Equal("", output.ToString());
    }
}
