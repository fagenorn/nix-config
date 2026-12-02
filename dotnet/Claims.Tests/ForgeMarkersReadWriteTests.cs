using global::System.Numerics;
using global::System.Text.Json;
using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;
using Xunit;

namespace AgentTools.Claims.Tests;

/// <summary>The marker tests of ReadWriteTest and RaceTest in tests/test_forge_markers.py that run on the comment store.</summary>
public sealed class ForgeMarkersReadWriteTests
{
    private const string Slug = ForgeMarkersWorld.Slug;
    private const int Issue = ForgeMarkersWorld.Issue;
    private const string A = ForgeMarkersWorld.A;
    private const string B = ForgeMarkersWorld.B;

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private static IReadOnlyList<KeyValuePair<string, string>> Fields(string holder, params KeyValuePair<string, string>[] extra) =>
        [.. ForgeMarkersWorld.Match, KeyValuePair.Create("holder", holder), .. extra];

    private static async Task<WriteResult> WriteClaim(ForgeMarkersWorld world, string holder) =>
        await ForgeMarkers.WriteAsync(world.Forge, Slug, Issue, "claim", Fields(holder), $"Claimed by {holder}.", ForgeMarkersWorld.Match, cancellationToken: Token);

    [Fact]
    public async Task ListFlattensPagesAndDropsNonMarkers()
    {
        var gh = new InMemoryGh();
        gh.Respond(
            ForgeMarkersWorld.List,
            stdout: new JsonArray(
                new JsonArray(ForgeMarkersWorld.Comment(4, ForgeMarkersWorld.ClaimBody(B)), ForgeMarkersWorld.Comment(1, "hello")),
                new JsonArray(ForgeMarkersWorld.Comment(2, ForgeMarkersWorld.ClaimBody(A)))).ToJsonString());

        var markers = await ForgeMarkers.ListMarkersAsync(new Forge(gh, NullLogger<Forge>.Instance), Slug, Issue, null, Token);

        Assert.Equal([2, 4], markers.Select(marker => (int)marker.CommentId));
    }

    [Fact]
    public async Task ToleratedStatusesLetNoListingFailureThrough()
    {
        var gh = new InMemoryGh();
        gh.Respond(ForgeMarkersWorld.List, exit: 1, stderr: "gh: Server Error (HTTP 500)");

        var error = await Assert.ThrowsAsync<ForgeError>(() => ForgeMarkers.ListMarkersAsync(new Forge(gh, NullLogger<Forge>.Instance), Slug, Issue, null, Token));

        Assert.Equal("gh_failed", error.Code);
    }

    [Fact]
    public async Task ALaterEditCannotReviveAnEndedMarker()
    {
        var world = new ForgeMarkersWorld([ForgeMarkersWorld.Comment(5, ForgeMarkersWorld.ClaimBody(A, KeyValuePair.Create("released", "done")))], nextId: 9);

        Assert.Equal(9, await ForgeMarkers.EndAsync(world.Forge, Slug, Issue, 5, "done", cancellationToken: Token));
        await ForgeMarkers.EditAsync(world.Forge, Slug, 5, ForgeMarkersWorld.ClaimBody(A, KeyValuePair.Create("renewed", "1")), Token); // a stale rewrite drops `released`
        var markers = await ForgeMarkers.ListMarkersAsync(world.Forge, Slug, Issue, null, Token);

        Assert.Equal([5, 9], markers.Select(marker => (int)marker.CommentId));
        Assert.Contains(KeyValuePair.Create("renewed", "1"), markers[0].Fields); // the edit landed
        Assert.DoesNotContain(markers[0].Fields, pair => pair.Key == "released");
        Assert.False(ForgeMarkers.IsLive(markers[0], markers));
        Assert.Empty(ForgeMarkers.Contest(markers, "claim", ForgeMarkersWorld.Match));
    }

    [Theory]
    [InlineData("of")]
    [InlineData("reason")]
    public async Task EndRefusesAnExtraThatWouldOverwriteAReservedField(string key)
    {
        var world = new ForgeMarkersWorld(
            [ForgeMarkersWorld.Comment(5, ForgeMarkersWorld.ClaimBody(A)), ForgeMarkersWorld.Comment(9, ForgeMarkersWorld.ClaimBody(B))],
            nextId: 101);

        await Assert.ThrowsAsync<ArgumentException>(() =>
            ForgeMarkers.EndAsync(world.Forge, Slug, Issue, 5, "done", [KeyValuePair.Create(key, "9")], Token));
        var markers = await ForgeMarkers.ListMarkersAsync(world.Forge, Slug, Issue, null, Token);

        Assert.Empty(world.CommentPosts());
        Assert.Equal([5, 9], markers.Select(marker => (int)marker.CommentId));
        Assert.All(markers, marker => Assert.True(ForgeMarkers.IsLive(marker, markers)));
    }

    [Fact]
    public async Task EndAcceptsAnExtraOfAnotherName()
    {
        var world = new ForgeMarkersWorld([ForgeMarkersWorld.Comment(5, ForgeMarkersWorld.ClaimBody(A))], nextId: 101);

        await ForgeMarkers.EndAsync(world.Forge, Slug, Issue, 5, "done", [KeyValuePair.Create("by", "m5")], Token);
        var markers = await ForgeMarkers.ListMarkersAsync(world.Forge, Slug, Issue, null, Token);

        Assert.Equal([KeyValuePair.Create("of", "5"), KeyValuePair.Create("reason", "done"), KeyValuePair.Create("by", "m5")], markers[1].Fields);
    }

    [Fact]
    public async Task WriteContestsOnlyTheMarkersAcceptAdmits()
    {
        var rival = ForgeMarkersWorld.Comment(
            50,
            ForgeMarkers.Render("claim", Fields(A, KeyValuePair.Create("extra", "x")), "x"));
        IReadOnlyList<KeyValuePair<string, string>> fields = [.. Fields(A)];
        var delete = ForgeMarkersWorld.Delete(101);

        async Task<(ForgeMarkersWorld World, WriteResult Result)> Written(Func<Marker, bool>? accept)
        {
            var world = new ForgeMarkersWorld([(JsonObject)rival.DeepClone()], nextId: 101);
            return (world, await ForgeMarkers.WriteAsync(world.Forge, Slug, Issue, "claim", fields, "s", fields, accept: accept, cancellationToken: Token));
        }

        var (admitting, won) = await Written(marker => marker.Fields.All(pair => pair.Key != "extra"));
        Assert.Equal((true, new BigInteger(101)), (won.Won, won.OwnId));
        Assert.DoesNotContain(delete, admitting.Calls, new ArgvComparer());

        var (plain, lost) = await Written(null);
        Assert.Equal((false, new BigInteger(50)), (lost.Won, lost.Winner!.CommentId));
        Assert.Contains(delete, plain.Calls, new ArgvComparer());

        var refusing = new ForgeMarkersWorld([(JsonObject)rival.DeepClone()], nextId: 101);
        await Assert.ThrowsAsync<ArgumentException>(() =>
            ForgeMarkers.WriteAsync(refusing.Forge, Slug, Issue, "claim", fields, "s", fields, accept: _ => false, cancellationToken: Token));
        Assert.Empty(refusing.CommentPosts());
    }

    [Fact]
    public async Task AnEndedClaimDoesNotWin()
    {
        var world = new ForgeMarkersWorld(
            [ForgeMarkersWorld.Comment(90, ForgeMarkersWorld.ClaimBody(B)), ForgeMarkersWorld.Comment(91, ForgeMarkers.EndBody(90, "done"))],
            nextId: 101);

        var result = await WriteClaim(world, A);

        Assert.Equal((true, new BigInteger(101)), (result.Won, result.OwnId));
        Assert.DoesNotContain(world.Calls, argv => argv.Contains("DELETE"));
    }

    private sealed class ArgvComparer : IEqualityComparer<IReadOnlyList<string>>
    {
        public bool Equals(IReadOnlyList<string>? x, IReadOnlyList<string>? y) => x is not null && y is not null && x.SequenceEqual(y);

        public int GetHashCode(IReadOnlyList<string> obj) => obj.Count;
    }
}
