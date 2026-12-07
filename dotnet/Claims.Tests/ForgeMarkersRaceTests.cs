using global::System.Numerics;
using global::System.Text.Json;
using AgentTools.Claims;
using AgentTools.System;
using Xunit;

namespace AgentTools.Claims.Tests;

/// <summary>RaceTest of tests/test_forge_markers.py: two writers run concurrently on one scheduled comment store.</summary>
public sealed class ForgeMarkersRaceTests
{
    private const string Slug = ForgeMarkersWorld.Slug;
    private const int Issue = ForgeMarkersWorld.Issue;
    private const string A = ForgeMarkersWorld.A;
    private const string B = ForgeMarkersWorld.B;

    // Each row forces one interleaving of the two writers' post and re-read on the shared store; the store assigns
    // ids in post order, so the first poster wins. A writer that lists before it posts never reaches its first
    // scheduled entry and fails with the fake's exit 66.
    public static TheoryData<string, string[], string> Schedules => new()
    {
        { "A post, A read, B post, B read", [PostOf(A), "list", PostOf(B), "list"], A },
        { "A post, B post, both read", [PostOf(A), PostOf(B), "list", "list"], A },
        { "B post, A post, both read", [PostOf(B), PostOf(A), "list", "list"], B },
        { "B post, B read, A post, A read", [PostOf(B), "list", PostOf(A), "list"], B },
    };

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    [Theory]
    [MemberData(nameof(Schedules))]
    public async Task TwoWritersConvergeToOneLiveClaim(string name, string[] schedule, string winner)
    {
        Assert.NotEmpty(name);
        var world = new ForgeMarkersWorld(nextId: 101, schedule: schedule);

        var results = await Race(holder => ForgeMarkers.WriteAsync(
            world.Forge,
            Slug,
            Issue,
            "claim",
            [.. ForgeMarkersWorld.Match, KeyValuePair.Create("holder", holder)],
            $"Claimed by {holder}.",
            ForgeMarkersWorld.Match,
            cancellationToken: Token));

        var loser = winner == A ? B : A;
        Assert.True(results[winner].Won);
        Assert.False(results[loser].Won);
        Assert.Equal(results[winner].OwnId, results[loser].Winner!.CommentId);
        Assert.Equal(winner, results[loser].Winner!.Fields.Single(pair => pair.Key == "holder").Value);
        Assert.Equal([winner], LiveClaims(world).Select(marker => marker.Fields.Single(pair => pair.Key == "holder").Value));
        Assert.DoesNotContain(results[loser].OwnId, world.StoredIds());
        Assert.Equal(2, world.CommentPosts().Count);
        var deletes = world.Calls.Where(argv => argv.Contains("DELETE")).ToList();
        Assert.Equal([ForgeMarkersWorld.Delete(results[loser].OwnId)], deletes, new ArgvComparer());
    }

    [Fact]
    public async Task TheTableCatchesAWriterThatReadsBeforePosting()
    {
        var world = new ForgeMarkersWorld(nextId: 101, schedule: ["list", "list", PostOf(A), PostOf(B)]);

        await Race(async holder =>
        {
            var listed = await ForgeMarkers.ListMarkersAsync(world.Forge, Slug, Issue, null, Token);
            if (ForgeMarkers.Contest(listed, "claim", ForgeMarkersWorld.Match).Count == 0)
            {
                await ForgeMarkers.PostAsync(world.Forge, Slug, Issue, ForgeMarkersWorld.ClaimBody(holder), Token);
            }

            return holder;
        });

        Assert.Equal(2, LiveClaims(world).Count); // the final-state check above would reject it
    }

    private static string PostOf(string holder) => $"post:holder={holder}";

    private static async Task<Dictionary<string, T>> Race<T>(Func<string, Task<T>> writer)
    {
        string[] holders = [A, B];
        var tasks = holders.Select(holder => Task.Run(() => writer(holder), Token)).ToArray();
        var done = await Task.WhenAll(tasks);
        return holders.Zip(done).ToDictionary(pair => pair.First, pair => pair.Second);
    }

    private static IReadOnlyList<Marker> LiveClaims(ForgeMarkersWorld world) =>
        ForgeMarkers.Contest(
            [.. world.Stored().Select(comment => ForgeMarkers.Parse(JsonDocument.Parse(comment.ToJsonString()).RootElement)).OfType<Marker>()],
            "claim",
            ForgeMarkersWorld.Match);

    private sealed class ArgvComparer : IEqualityComparer<IReadOnlyList<string>>
    {
        public bool Equals(IReadOnlyList<string>? x, IReadOnlyList<string>? y) => x is not null && y is not null && x.SequenceEqual(y);

        public int GetHashCode(IReadOnlyList<string> obj) => obj.Count;
    }
}
