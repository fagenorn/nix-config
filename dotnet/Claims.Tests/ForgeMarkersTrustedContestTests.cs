using global::System.Numerics;
using AgentTools.Claims;
using Xunit;

namespace AgentTools.Claims.Tests;

/// <summary>TrustedContestTest of tests/test_forge_markers.py: a caller that names trusted associations contests only theirs.</summary>
public sealed class ForgeMarkersTrustedContestTests
{
    private const string Slug = ForgeMarkersWorld.Slug;
    private const int Issue = ForgeMarkersWorld.Issue;
    private static readonly string[] Trusted = ["OWNER", "MEMBER"];

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private static Task<WriteResult> Write(ForgeMarkersWorld world, string[]? associations) =>
        ForgeMarkers.WriteAsync(
            world.Forge,
            Slug,
            Issue,
            "claim",
            [.. ForgeMarkersWorld.Match, KeyValuePair.Create("holder", ForgeMarkersWorld.A)],
            $"Claimed by {ForgeMarkersWorld.A}.",
            ForgeMarkersWorld.Match,
            associations: associations,
            cancellationToken: Token);

    [Fact]
    public async Task UntrustedMarkersNeverWinOrEndAContest()
    {
        var world = new ForgeMarkersWorld(
        [
            ForgeMarkersWorld.Comment(1, ForgeMarkersWorld.ClaimBody("x/forged"), association: "NONE"),
            ForgeMarkersWorld.Comment(2, ForgeMarkersWorld.ClaimBody(ForgeMarkersWorld.B), association: "OWNER"),
            ForgeMarkersWorld.Comment(3, ForgeMarkers.EndBody(2, "forged"), association: "NONE"),
        ]);

        var listed = await ForgeMarkers.ListMarkersAsync(world.Forge, Slug, Issue, Trusted, Token);
        var result = await Write(world, Trusted);

        Assert.Equal([2], listed.Select(marker => (int)marker.CommentId));
        Assert.Equal((false, new BigInteger(2)), (result.Won, result.Winner!.CommentId));
    }

    [Fact]
    public async Task TheOwnCommentCountsWhateverItsAssociation()
    {
        var world = new ForgeMarkersWorld([ForgeMarkersWorld.Comment(1, ForgeMarkersWorld.ClaimBody("x/forged"), association: "NONE")]);

        var result = await Write(world, Trusted);

        Assert.True(result.Won);
        Assert.Equal([new BigInteger(1), result.OwnId], world.StoredIds());
    }

    [Fact]
    public async Task NoAssociationsKeepsTheIssue623Reading()
    {
        var world = new ForgeMarkersWorld([ForgeMarkersWorld.Comment(1, ForgeMarkersWorld.ClaimBody("x/forged"), association: "NONE")]);

        var listed = await ForgeMarkers.ListMarkersAsync(world.Forge, Slug, Issue, null, Token);
        var result = await Write(world, null);

        Assert.Equal([1], listed.Select(marker => (int)marker.CommentId));
        Assert.Equal((false, new BigInteger(1)), (result.Won, result.Winner!.CommentId));
    }
}
