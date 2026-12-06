using global::System.Globalization;
using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;
using Xunit;
using static AgentTools.Claims.Tests.ForgeLandWorld;

namespace AgentTools.Claims.Tests;

/// <summary>forge-claim <c>land keep</c> (ADR-claims-013): the keeper that beats the return registration of a kept place.
/// Ports test_the_keeper_beats_the_registration_every_minute_and_ends_when_it_is_gone,
/// test_a_forget_that_runs_between_a_keepers_read_and_its_write_leaves_no_registration and
/// test_a_keeper_that_cannot_take_back_its_late_beat_reports_the_ref_that_survives of the removed Python test_forge_land_return.</summary>
public sealed class ForgeLandKeepTests
{
    private const string Returns = "refs/agent-locks/land-return/main/";

    // The forge's clock, in seconds, when the test begins: 2026-11-06T10:00:00Z.
    private const long Epoch = 1793959200;

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    /// <summary>A gh that runs <paramref name="before"/> ahead of each call, and may answer it itself.</summary>
    private sealed class Before(IGh inner, Func<IReadOnlyList<string>, Task<ProcessResult?>> before) : IGh
    {
        public async Task<ProcessResult> RunAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken) =>
            await before(argv) ?? await inner.RunAsync(argv, cancellationToken);
    }

    private static void ServerAt(ForgeLandWorld world, double elapsed) =>
        world.Refs.Scripted.Respond(
            ForgeClaimWorld.Now,
            stdout: $"HTTP/2.0 200 OK\r\nDate: {DateTimeOffset.FromUnixTimeSeconds(Epoch + (long)elapsed).ToString("R", CultureInfo.InvariantCulture)}\r\n\r\n{{}}");

    private static ForgeLandWorld Kept()
    {
        var world = new ForgeLandWorld();
        world.Refs.Set($"{Returns}freed-11-{Epoch}", A);
        world.Refs.Set($"{Returns}{Epoch}-11-{Epoch}", A);
        return world;
    }

    private static Dictionary<string, string> Returned(ForgeLandWorld world) =>
        world.Refs.Refs().Where(pair => pair.Key.StartsWith(Returns, StringComparison.Ordinal)).ToDictionary(pair => pair.Key[Returns.Length..], pair => pair.Value);

    private static string[] Keep() => ["land", "keep", "--repo", Slug, "--branch", Branch, "--sha", A, "--pr", "11", "--since", Epoch.ToString(CultureInfo.InvariantCulture), "--seconds", "600"];

    private static string[] Forget() => ["land", "forget", "--repo", Slug, "--branch", Branch, "--pr", "11"];

    private static async Task<(int Exit, JsonObject Out)> Run(Forge forge, FakeLandClock clock, params string[] argv)
    {
        var command = new ForgeClaimCommand(
            new ForgeClaim(forge, new ClaimHost(_ => null, new StubLiveness())),
            NullLogger<ForgeClaimCommand>.Instance,
            land: new ForgeLand(forge, clock));
        var output = new StringWriter();
        var exit = await command.RunAsync(argv, output, Token);
        return (exit, (JsonObject)JsonNode.Parse(output.ToString())!);
    }

    [Fact]
    public async Task TheKeeperBeatsTheRegistrationEveryMinuteAndEndsWhenItIsGone()
    {
        var world = Kept();
        ServerAt(world, 0);
        List<string[]> beats = [];
        var clock = new FakeLandClock(elapsed =>
        {
            ServerAt(world, elapsed);
            beats.Add([.. Returned(world).Keys.Where(name => !name.StartsWith("freed-", StringComparison.Ordinal)).Order(StringComparer.Ordinal)]);
            if (elapsed >= 120)
            {
                world.Refs.Set($"{Returns}{Epoch}-11-{Epoch + 60}", null); // the returning wait took the lock
            }
        });

        var (exit, answer) = await Run(world.Forge, clock, Keep());

        Assert.Equal((0, "ended", 11), (exit, answer["verdict"]!.GetValue<string>(), answer["pr"]!.GetValue<int>()));
        Assert.Equal([60, 60], clock.Slept.Select(span => (int)span.TotalSeconds));
        Assert.Equal([[$"{Epoch}-11-{Epoch}"], [$"{Epoch}-11-{Epoch + 60}"]], beats); // as each sleep ends
    }

    [Fact]
    public async Task AKeeperThatRunsItsSecondsAnswersKeptWithTheSinceOfTheRegistration()
    {
        var world = Kept();
        ServerAt(world, 0);

        var (exit, answer) = await Run(world.Forge, new FakeLandClock(elapsed => ServerAt(world, elapsed)), [.. Keep()[..^1], "120"]);

        Assert.Equal((0, "kept", 11, Epoch), (exit, answer["verdict"]!.GetValue<string>(), answer["pr"]!.GetValue<int>(), answer["since"]!.GetValue<long>()));
        Assert.Equal([$"{Epoch}-11-{Epoch + 120}", $"freed-11-{Epoch}"], Returned(world).Keys.Order(StringComparer.Ordinal));
    }

    /// <summary>Land processes that start nothing and are never asked: no process has the pid the owner names.</summary>
    private sealed class NoProcess : ILandProcesses
    {
        public Task<int?> StartKeeperAsync(IReadOnlyList<string> argv, bool fromStep, CancellationToken cancellationToken) => throw new NotSupportedException();

        public Task<int> StartBeaterAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken) => throw new NotSupportedException();

        public Task<bool> OwnerAliveAsync(int pid, string? start, CancellationToken cancellationToken) => throw new NotSupportedException();
    }

    [Fact]
    public async Task AnOwnerBeyondThePidRangeIsGoneAndEndsTheKeeperAbandoned()
    {
        var world = Kept();
        ServerAt(world, 0);
        var command = new ForgeClaimCommand(
            new ForgeClaim(world.Forge, new ClaimHost(_ => null, new StubLiveness())),
            NullLogger<ForgeClaimCommand>.Instance,
            land: new ForgeLand(world.Forge, new FakeLandClock(), new NoProcess()));
        var output = new StringWriter();

        var exit = await command.RunAsync([.. Keep(), "--owner", "2147483648", "--owner-start", "Thu Nov 26 07:28:26 2026"], output, Token);

        Assert.Equal((0, "abandoned"), (exit, JsonNode.Parse(output.ToString())!["verdict"]!.GetValue<string>()));
        Assert.Empty(world.Writes());
    }

    [Fact]
    public async Task AKeeperWithoutAFreeTimeEndsAtOnceAndWritesNothing()
    {
        var world = Kept();
        world.Refs.Set($"{Returns}freed-11-{Epoch}", null);
        ServerAt(world, 0);

        var (exit, answer) = await Run(world.Forge, new FakeLandClock(), Keep());

        Assert.Equal((0, "ended"), (exit, answer["verdict"]!.GetValue<string>()));
        Assert.Empty(world.Writes());
    }

    /// <summary>A forge whose <c>land forget</c> of pull request 11 runs once ahead of the first beat the keeper writes.</summary>
    private static (Forge Forge, List<(int Exit, JsonObject Out)> Forgot) ForgetBeforeTheBeat(ForgeLandWorld world, bool refuseDeletes)
    {
        List<(int, JsonObject)> forgot = [];
        var started = false;
        var gh = new Before(world.Refs, async argv =>
        {
            if (!started && argv.Any(part => part == $"ref={Returns}{Epoch}-11-{Epoch + 60}"))
            {
                started = true;
                forgot.Add(await Run(world.Forge, new FakeLandClock(), Forget())); // the landing's forget lands after the keeper's read
            }

            return refuseDeletes && started && argv.Any(part => part.Contains("updateRefs(", StringComparison.Ordinal))
                ? new ProcessResult(1, "", "forge refused the delete", false)
                : null;
        });
        return (new Forge(gh, NullLogger<Forge>.Instance), forgot);
    }

    [Fact]
    public async Task AForgetThatRunsBetweenAKeepersReadAndItsWriteLeavesNoRegistration()
    {
        var world = Kept();
        ServerAt(world, 60); // the keeper's beat is a new name, not the seeded one
        var (forge, forgot) = ForgetBeforeTheBeat(world, refuseDeletes: false);

        var (exit, answer) = await Run(forge, new FakeLandClock(), Keep());

        var forgotten = Assert.Single(forgot);
        Assert.Equal((0, "forgotten"), (forgotten.Exit, forgotten.Out["verdict"]!.GetValue<string>()));
        Assert.Equal((0, "ended"), (exit, answer["verdict"]!.GetValue<string>()));
        Assert.Contains(world.Calls, call => call.Any(part => part == $"ref={Returns}{Epoch}-11-{Epoch + 60}")); // the keeper wrote a beat after the forget...
        Assert.Empty(Returned(world)); // ...and took it back
    }

    [Fact]
    public async Task AKeeperThatCannotTakeBackItsLateBeatReportsTheRefThatSurvives()
    {
        var world = Kept();
        ServerAt(world, 60);
        var (forge, forgot) = ForgetBeforeTheBeat(world, refuseDeletes: true);

        // the forget goes straight to the world; only the keeper's deletes, after the forget, are refused
        var (exit, answer) = await Run(forge, new FakeLandClock(), Keep());

        Assert.Single(forgot);
        Assert.Equal((1, "error", "gh_failed"), (exit, answer["verdict"]!.GetValue<string>(), answer["error"]!.GetValue<string>()));
        Assert.Contains($"{Epoch}-11-{Epoch + 60}", answer["detail"]!.GetValue<string>());
        Assert.Equal(new Dictionary<string, string> { [$"{Epoch}-11-{Epoch + 60}"] = A }, Returned(world));
    }
}
