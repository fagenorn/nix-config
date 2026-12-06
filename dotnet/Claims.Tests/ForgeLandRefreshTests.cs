using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;
using Xunit;
using static AgentTools.Claims.Tests.ForgeLandWorld;

namespace AgentTools.Claims.Tests;

/// <summary>forge-claim <c>land refresh</c> (D11, issue 971): a holder whose lock stays at one sha moves the beat ref one step
/// down the first-parent history, so a waiter's idle watch restarts. Ports the one-shot tests of RefreshTest of
/// the removed Python test_forge_land_lock; the waiter's tests (the train wait and the idle watch) belong to <c>--wait</c>. The lock is at
/// B, held by pull request 12.</summary>
public sealed class ForgeLandRefreshTests
{
    private const string Beat = "refs/agent-locks/land-beat/main";
    private const string Refusal = "Could not resolve to a Ref";

    private static readonly string E = new('e', 40);

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    /// <summary>A gh over <paramref name="inner"/> that refuses, with <paramref name="refusal"/>, every swap onto one of
    /// <paramref name="refused"/> and, when asked, every ref create; whatever it does not refuse is forwarded.</summary>
    private sealed class Forge422(IGh inner, string[] refused, string refusal = Refusal, bool refuseCreate = false) : IGh
    {
        public Task<ProcessResult> RunAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken)
        {
            var swap = argv.Count > 1 && argv[1] == "graphql" && argv.Any(part => part.Contains("updateRefs(", StringComparison.Ordinal));
            var create = argv is ["api", "-X", "POST", var path, ..] && path == $"repos/{Slug}/git/refs";
            return (swap && refused.Contains(argv[^1]["after=".Length..])) || (create && refuseCreate)
                ? Task.FromResult(new ProcessResult(1, "", $"gh: {refusal}", false))
                : inner.RunAsync(argv, cancellationToken);
        }
    }

    private static ForgeLandWorld Locked(bool held = true)
    {
        var world = new ForgeLandWorld(held ? B : null);
        world.Pulls(B, LandPull(12, sha: B));
        return world;
    }

    /// <summary>The history <paramref name="chain"/>[0] to [1] and so on; the last commit is a root.</summary>
    private static void Parents(ForgeLandWorld world, params string[] chain)
    {
        for (var i = 0; i < chain.Length; i++)
        {
            Edges(world, chain[i], i + 1 < chain.Length ? [chain[i + 1]] : []);
        }
    }

    private static void Edges(ForgeLandWorld world, string sha, string[] parents) =>
        world.Refs.Scripted.Respond(
            ["api", $"repos/{Slug}/git/commits/{sha}"],
            stdout: new JsonObject { ["sha"] = sha, ["parents"] = new JsonArray([.. parents.Select(parent => (JsonNode)new JsonObject { ["sha"] = parent })]) }.ToJsonString());

    private static async Task<(int Exit, JsonObject Out)> Run(IGh gh, string action, string sha, FakeLandClock? clock = null)
    {
        var forge = new Forge(gh, NullLogger<Forge>.Instance);
        var command = new ForgeClaimCommand(
            new ForgeClaim(forge, new ClaimHost(_ => null, new StubLiveness())),
            NullLogger<ForgeClaimCommand>.Instance,
            (_, _) => Task.CompletedTask, // the command's transient-retry backoff, none taken
            land: new ForgeLand(forge, clock ?? new FakeLandClock()));
        var output = new StringWriter();
        var exit = await command.RunAsync(["land", action, "--repo", Slug, "--branch", Branch, "--sha", sha], output, Token);
        var lines = output.ToString().Split('\n', StringSplitOptions.RemoveEmptyEntries);
        return lines.Length == 1 ? (exit, (JsonObject)JsonNode.Parse(lines[0])!) : throw new InvalidOperationException(output.ToString());
    }

    private static string Verdict(JsonObject answer) => answer["verdict"]!.GetValue<string>();

    private static string? Beaten(ForgeLandWorld world) => world.Refs.Refs().GetValueOrDefault(Beat);

    private static IReadOnlyList<IReadOnlyList<string>> Swaps(ForgeLandWorld world) =>
        [.. world.Calls.Where(call => call.Count > 1 && call[1] == "graphql" && call.Any(part => part.Contains("updateRefs(", StringComparison.Ordinal)))];

    [Fact]
    public async Task RefreshMovesTheBeatOneStepDownTheFirstParentHistory()
    {
        var world = Locked();
        Parents(world, B, C, D);
        var seen = new List<string?>();
        foreach (var expected in new string?[] { B, C, D, null })
        {
            var (exit, answer) = await Run(world.Refs, "refresh", B);

            Assert.Equal((0, "refreshed", B), (exit, Verdict(answer), answer["lock_sha"]!.GetValue<string>()));
            Assert.Equal(expected, answer["beat"]?.GetValue<string>());
            Assert.Equal(expected is null ? new Dictionary<string, string> { [Ref] = B } : new Dictionary<string, string> { [Ref] = B, [Beat] = expected }, world.Refs.Refs());
            seen.Add(expected);
        }

        // No value repeats before the walk reaches the root; past it the walk begins again, at the caller's sha.
        Assert.Equal(seen.Count, seen.Distinct().Count());
        var (_, again) = await Run(world.Refs, "refresh", B);
        Assert.Equal(B, again["beat"]!.GetValue<string>());
        Assert.Equal(
            [[$"before={B}", $"after={C}"], [$"before={C}", $"after={D}"], [$"before={D}", $"after={ForgeMarkers.ZeroOid}"]],
            Swaps(world).Select(swap => new[] { swap[^3], swap[^1] }));
    }

    [Fact]
    public async Task RefreshWritesNothingUnlessTheLockIsAtTheCallersSha()
    {
        var held = Locked();

        var (exit, answer) = await Run(held.Refs, "refresh", A);

        Assert.Equal((3, "not_held", B, 12), (exit, Verdict(answer), answer["lock_sha"]!.GetValue<string>(), answer["pr"]!.GetValue<int>()));
        Assert.Empty(held.Writes());
        Assert.Equal(new Dictionary<string, string> { [Ref] = B }, held.Refs.Refs());

        var free = Locked(false);

        var (freeExit, none) = await Run(free.Refs, "refresh", A);

        Assert.Equal((3, "not_held"), (freeExit, Verdict(none)));
        Assert.Null(none["lock_sha"]);
        Assert.Empty(free.Writes());
        Assert.Empty(free.Refs.Refs());
    }

    [Fact]
    public async Task AnUnappliedBeatSwapIsAForgeError()
    {
        var world = Locked();
        Parents(world, B, C);
        await world.Forge.PostAllowingAsync($"repos/{Slug}/git/refs", [KeyValuePair.Create("ref", Beat), KeyValuePair.Create("sha", B)], [], Token);

        var (exit, answer) = await Run(new Forge422(world.Refs, [C, B, ForgeMarkers.ZeroOid], "Server Error"), "refresh", B);

        Assert.Equal((1, "error", "gh_failed"), (exit, Verdict(answer), answer["error"]!.GetValue<string>()));
        Assert.Equal(new Dictionary<string, string> { [Ref] = B, [Beat] = B }, world.Refs.Refs());
    }

    [Theory]
    [InlineData("merge")]
    [InlineData("root")]
    [InlineData("ordinary")]
    public async Task ARefreshSucceedsWhateverCommitShapeTheBeatHas(string shape)
    {
        // Issue 1132: the beat at a merge commit whose first parent the forge refuses, at a root commit and at an ordinary one.
        var world = Locked();
        string[] refused = [];
        switch (shape)
        {
            case "merge":
                Edges(world, C, [D, E]);
                refused = [D];
                break;
            case "root":
                Edges(world, C, []);
                break;
            default:
                Parents(world, C, D);
                break;
        }

        await world.Forge.PostAllowingAsync($"repos/{Slug}/git/refs", [KeyValuePair.Create("ref", Beat), KeyValuePair.Create("sha", C)], [], Token);

        var (exit, answer) = await Run(new Forge422(world.Refs, refused), "refresh", B);

        Assert.Equal((0, "refreshed"), (exit, Verdict(answer)));
        Assert.NotEqual(C, Beaten(world));
    }

    [Fact]
    public async Task ARefusedRefreshReportsTheForgesReasonAndANextStep()
    {
        var world = Locked();
        Parents(world, C, D);
        await world.Forge.PostAllowingAsync($"repos/{Slug}/git/refs", [KeyValuePair.Create("ref", Beat), KeyValuePair.Create("sha", C)], [], Token);

        var (exit, answer) = await Run(new Forge422(world.Refs, [D, B, ForgeMarkers.ZeroOid]), "refresh", B);

        Assert.Equal((1, "error", "gh_failed"), (exit, Verdict(answer), answer["error"]!.GetValue<string>()));
        Assert.Contains(Refusal, answer["detail"]!.GetValue<string>(), StringComparison.Ordinal);
        Assert.Contains("forge-claim land release", answer["detail"]!.GetValue<string>(), StringComparison.Ordinal);
        Assert.StartsWith("the beat write was not applied.", answer["detail"]!.GetValue<string>(), StringComparison.Ordinal);
        Assert.Equal(new Dictionary<string, string> { [Ref] = B, [Beat] = C }, world.Refs.Refs());
    }

    [Fact]
    public async Task ABeatAtTheCallersShaWhoseStepIsRefusedStillChangesEveryRefresh()
    {
        // Issue 1132: the beat at the lock's own merge commit, the forge refusing its first parent. The refresh must not delete
        // it for the next refresh to create at the same sha again: a waiter polling between two refreshes would see no change.
        var world = Locked();
        Parents(world, B, D, E);
        await world.Forge.PostAllowingAsync($"repos/{Slug}/git/refs", [KeyValuePair.Create("ref", Beat), KeyValuePair.Create("sha", B)], [], Token);
        var gh = new Forge422(world.Refs, [D]);
        var seen = new List<string?> { B };
        for (var refresh = 0; refresh < 5; refresh++)
        {
            var (exit, answer) = await Run(gh, "refresh", B);

            Assert.Equal((0, "refreshed"), (exit, Verdict(answer)));
            seen.Add(Beaten(world));
        }

        Assert.All(seen.Zip(seen.Skip(1)), pair => Assert.NotEqual(pair.First, pair.Second));
        Assert.Equal([B, D, E], seen.Take(3));
    }

    [Fact]
    public async Task ALongRefusalStillCarriesTheNextStep()
    {
        var world = Locked();
        Parents(world, C, D);
        await world.Forge.PostAllowingAsync($"repos/{Slug}/git/refs", [KeyValuePair.Create("ref", Beat), KeyValuePair.Create("sha", C)], [], Token);

        var (exit, answer) = await Run(new Forge422(world.Refs, [D, B, ForgeMarkers.ZeroOid], string.Concat(Enumerable.Repeat("the forge declined the update ", 20))), "refresh", B);

        Assert.Equal((1, "gh_failed"), (exit, answer["error"]!.GetValue<string>()));
        Assert.Contains("forge-claim land release", answer["detail"]!.GetValue<string>(), StringComparison.Ordinal);
        Assert.Contains("the forge declined", answer["detail"]!.GetValue<string>(), StringComparison.Ordinal);
    }

    [Fact]
    public async Task ARefusedBeatCreationReportsTheForgesReasonAndANextStep()
    {
        var world = Locked();

        var (exit, answer) = await Run(new Forge422(world.Refs, [], refuseCreate: true), "refresh", B);

        Assert.Equal((1, "error", "gh_failed"), (exit, Verdict(answer), answer["error"]!.GetValue<string>()));
        Assert.Contains(Refusal, answer["detail"]!.GetValue<string>(), StringComparison.Ordinal);
        Assert.Contains("forge-claim land release", answer["detail"]!.GetValue<string>(), StringComparison.Ordinal);
        Assert.Equal(new Dictionary<string, string> { [Ref] = B }, world.Refs.Refs());
    }

    [Fact]
    public async Task AnAcquireAtTheSameShaRefreshesNothing()
    {
        // What the train could do before D11: `already_held` writes nothing, whatever the holder re-asserted.
        var world = Locked();

        for (var again = 0; again < 5; again++)
        {
            var (exit, answer) = await Run(world.Refs, "acquire", B);

            Assert.Equal((0, "already_held"), (exit, Verdict(answer)));
        }

        Assert.Equal(new Dictionary<string, string> { [Ref] = B }, world.Refs.Refs());
        Assert.Empty(Swaps(world));
    }
}
