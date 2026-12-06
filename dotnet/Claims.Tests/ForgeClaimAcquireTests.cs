using global::System.Numerics;
using AgentTools.Claims;
using AgentTools.System;
using Xunit;
using static AgentTools.Claims.Tests.ForgeClaimWorld;

namespace AgentTools.Claims.Tests;

/// <summary>AcquireTest of the removed Python test_forge_claim, for the verb itself, against the forge-claim world with a host that
/// records no session, sprint or process. Its usage test belongs to the command's parser.</summary>
public sealed class ForgeClaimAcquireTests
{
    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private static Task<ForgeClaimOutcome> Acquire(ForgeClaimWorld world, string holder = Me, string? branch = null) =>
        new ForgeClaim(world.Forge, new ClaimHost(_ => null, new StubLiveness())).RunAsync(new AcquireRequest(Slug, Issue, holder, branch), Token);

    [Fact]
    public async Task AFreeIssueIsAcquiredAndLabelled()
    {
        var world = new ForgeClaimWorld();

        var (result, exit) = await Acquire(world);

        Assert.Equal((0, "acquired", (BigInteger?)40, (string?)null), (exit, result.Verdict, result.CommentId, result.By));
        Assert.Equal([Post(ClaimBody(Me)), Ensure, Add], world.Mutations());
        Assert.Equal([Me], world.Live().Select(marker => marker.Fields.Single(pair => pair.Key == "holder").Value));
        Assert.Empty(result.Acquire!.ReleasedByOwner);
        Assert.Null(result.Acquire.Takeover);
    }

    [Fact]
    public async Task TheBranchIsRecorded()
    {
        var world = new ForgeClaimWorld();

        var (result, exit) = await Acquire(world, branch: "issue-7-x");

        Assert.Equal((0, "acquired"), (exit, result.Verdict));
        Assert.Equal("issue-7-x", world.Live()[0].Fields.Single(pair => pair.Key == "branch").Value);
    }

    [Fact]
    public async Task AnOwnClaimResumes()
    {
        var world = new ForgeClaimWorld(Claim(5, Me));

        var (result, exit) = await Acquire(world);

        Assert.Equal((0, "already_held", (BigInteger?)5), (exit, result.Verdict, result.CommentId));
        Assert.Equal([Ensure, Add], world.Mutations());
    }

    [Fact]
    public async Task AnotherClaimIsHeldByAndUntouched()
    {
        var world = new ForgeClaimWorld(Claim(5, Other));

        var (result, exit) = await Acquire(world);

        Assert.Equal((3, "held_by", Other), (exit, result.Verdict, result.By));
        Assert.Null(result.Acquire!.Takeover);
        Assert.Empty(world.Mutations());
    }

    [Fact]
    public async Task ALostRaceIsLostToTheSmallerClaim()
    {
        // OTHER's claim lands between this caller's listing and its own post, so it wins the contest and this one is deleted.
        var world = new ForgeClaimWorld();
        var landed = false;
        world.After(
            argv => !landed && argv.SequenceEqual(ForgeMarkersWorld.List),
            1,
            async () =>
            {
                landed = true;
                await ForgeMarkers.WriteAsync(
                    world.Store.Forge,
                    Slug,
                    Issue,
                    "claim",
                    [.. ForgeMarkersWorld.Match, KeyValuePair.Create("holder", Other)],
                    $"Claimed by {Other}.",
                    ForgeMarkersWorld.Match,
                    cancellationToken: Token);
            });

        var (result, exit) = await Acquire(world);

        Assert.Equal((3, "lost_to", Other, (BigInteger?)40), (exit, result.Verdict, result.By, result.CommentId));
        Assert.Equal([Other], world.Live().Select(marker => marker.Fields.Single(pair => pair.Key == "holder").Value));
    }

    [Fact]
    public async Task AForgeErrorOfTheListingIsTheCallers()
    {
        var world = new ForgeClaimWorld();
        world.FailNext(argv => argv.SequenceEqual(ForgeMarkersWorld.List), "gh: Server Error (HTTP 500)");

        var failure = await Assert.ThrowsAsync<ForgeError>(() => Acquire(world));

        Assert.Equal("gh_failed", failure.Code);
    }
}
