using global::System.Numerics;
using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using AgentTools.System;
using Xunit;
using static AgentTools.Claims.Tests.ForgeClaimWorld;

namespace AgentTools.Claims.Tests;

/// <summary>ReleaseRenewTest of the removed Python test_forge_claim, plus park (D12), against the forge-claim world with a host that
/// records no session, sprint or process.</summary>
public sealed class ForgeClaimReleaseRenewTests
{
    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private static KeyValuePair<string, string> F(string key, string value) => KeyValuePair.Create(key, value);

    private static ForgeClaim ClaimOf(ForgeClaimWorld world, IClaimHost? host = null) => new(world.Forge, host ?? new ClaimHost(_ => null, new StubLiveness()));

    private static Task<ForgeClaimOutcome> Renew(ForgeClaimWorld world, string holder = Me, string? branch = null, IClaimHost? host = null) =>
        ClaimOf(world, host).RunAsync(new RenewRequest(Slug, Issue, holder, branch), Token);

    private static Task<ForgeClaimOutcome> Release(ForgeClaimWorld world, string holder = Me, string reason = "done") =>
        ClaimOf(world).RunAsync(new ReleaseRequest(Slug, Issue, holder, reason), Token);

    private static Task<ForgeClaimOutcome> Park(ForgeClaimWorld world, string holder = Me, string stop = "plan-blocked") =>
        ClaimOf(world).RunAsync(new ParkRequest(Slug, Issue, holder, stop), Token);

    private static bool IsPatch(IReadOnlyList<string> argv) => argv is ["api", "-X", "PATCH", ..];

    private static bool IsListing(IReadOnlyList<string> argv) => argv.SequenceEqual(ForgeMarkersWorld.List);

    [Fact]
    public async Task ReleaseRemovesTheLabelWhenNoLiveClaimRemains()
    {
        var world = new ForgeClaimWorld(Claim(5, Me));

        var (result, exit) = await Release(world);

        Assert.Equal((0, "released", (BigInteger)5, true), (exit, result.Verdict, result.CommentId, result.LabelRemoved));
        Assert.Equal(
            [Post(EndBody(5, "done")), Patch(5, ClaimBody(Me, F("released", "done"))), Remove],
            world.Mutations());
        Assert.Empty(world.Live());
    }

    [Fact]
    public async Task RenewEditsTheSameComment()
    {
        foreach (var (before, after) in new[] { (Array.Empty<KeyValuePair<string, string>>(), "1"), ([F("renewed", "1")], "2") })
        {
            var world = new ForgeClaimWorld(Claim(5, Me, before));

            var (result, exit) = await Renew(world);

            Assert.Equal((0, "renewed", (BigInteger)5), (exit, result.Verdict, result.CommentId));
            Assert.Equal([Patch(5, ClaimBody(Me, F("renewed", after)))], world.Mutations());
            Assert.Equal([(BigInteger)5], world.Store.StoredIds());
        }
    }

    [Fact]
    public async Task RenewByAnotherHolderIsNotHeld()
    {
        var world = new ForgeClaimWorld(Claim(5, Other));

        var (result, exit) = await Renew(world);

        Assert.Equal((3, "not_held", Other), (exit, result.Verdict, result.By));
        Assert.Empty(world.Mutations());
    }

    [Fact]
    public async Task RenewRetiresTheOwnerActionOnItsClaim()
    {
        var world = new ForgeClaimWorld(Claim(5, Me), ForgeMarkersWorld.Comment(30, OwnerActionBody(5, Me)));

        var (result, exit) = await Renew(world);

        Assert.Equal((0, "renewed"), (exit, result.Verdict));
        Assert.Equal(
            [Patch(5, ClaimBody(Me, F("renewed", "1"))), Post(EndBody(30, "renewed")), OwnerActionRemove],
            world.Mutations());
        Assert.Empty(world.Live("owner-action"));
    }

    [Fact]
    public async Task ReleaseKeepsTheLabelWhileAnotherLiveClaimRemains()
    {
        var world = new ForgeClaimWorld(Claim(5, Me), Claim(9, Other));

        var (result, exit) = await Release(world, reason: "merged");

        Assert.Equal((0, "released", false), (exit, result.Verdict, result.LabelRemoved));
        Assert.Equal([Post(EndBody(5, "merged")), Patch(5, ClaimBody(Me, F("released", "merged")))], world.Mutations());
    }

    [Fact]
    public async Task ReleaseRetiresTheOwnerActionAndItsLabel()
    {
        var world = new ForgeClaimWorld(Claim(5, Me), ForgeMarkersWorld.Comment(30, OwnerActionBody(5, Me)));

        var (result, exit) = await Release(world);

        Assert.Equal((0, "released"), (exit, result.Verdict));
        Assert.Equal(
            [
                Post(EndBody(5, "done")),
                Patch(5, ClaimBody(Me, F("released", "done"))),
                Post(EndBody(30, "released")),
                OwnerActionRemove,
                Remove,
            ],
            world.Mutations());
        Assert.Empty(world.Live("owner-action"));
    }

    [Fact]
    public async Task ReleaseEndsOnlyTheClaimOfItsOwnHolder()
    {
        var world = new ForgeClaimWorld(Claim(3, Other), Claim(5, Me));

        var (result, exit) = await Release(world);

        Assert.Equal((0, "released", (BigInteger)5, false), (exit, result.Verdict, result.CommentId, result.LabelRemoved));
        Assert.Equal([Post(EndBody(5, "done")), Patch(5, ClaimBody(Me, F("released", "done")))], world.Mutations());
    }

    [Fact]
    public async Task RenewLeavesAnOwnerActionOfAnotherClaim()
    {
        var world = new ForgeClaimWorld(Claim(5, Me), ForgeMarkersWorld.Comment(30, OwnerActionBody(99, Other)));

        var (result, exit) = await Renew(world);

        Assert.Equal((0, "renewed"), (exit, result.Verdict));
        Assert.Equal([Patch(5, ClaimBody(Me, F("renewed", "1")))], world.Mutations());
        Assert.Equal([(BigInteger)30], world.Live("owner-action").Select(marker => marker.CommentId));
    }

    [Fact]
    public async Task ReleaseWithoutAClaimIsNotHeld()
    {
        var world = new ForgeClaimWorld();

        var (result, exit) = await Release(world);

        Assert.Equal((3, "not_held"), (exit, result.Verdict));
        Assert.Equal([Remove], world.Mutations()); // a free issue carries no in-progress label
    }

    [Fact]
    public async Task ADelayedRenewalCannotReviveAReleasedClaim()
    {
        // renew reads claim 5; release ends it; OTHER acquires; only then does renew's PATCH land.
        var world = new ForgeClaimWorld(Claim(5, Me));
        world.After(
            IsListing,
            1,
            async () =>
            {
                var released = await Release(world);
                Assert.Equal((0, "released"), (released.Exit, released.Result.Verdict));
                var written = await ForgeMarkers.WriteAsync(
                    world.Store.Forge,
                    Slug,
                    Issue,
                    "claim",
                    [.. ForgeMarkersWorld.Match, F("holder", Other)],
                    $"Claimed by {Other}.",
                    ForgeMarkersWorld.Match,
                    cancellationToken: Token);
                Assert.True(written.Won);
            });

        var (result, exit) = await Renew(world);

        Assert.Equal((3, "not_held", (BigInteger)5), (exit, result.Verdict, result.CommentId));
        Assert.Equal(ClaimBody(Me, F("renewed", "1")), world.Body(5)); // the stale PATCH dropped `released` ...
        Assert.Equal([Other], world.Live().Select(marker => marker.Fields.Single(pair => pair.Key == "holder").Value)); // ... and the end still holds
    }

    [Fact]
    public async Task ReleaseDoesNotStripTheLabelFromAClaimAcquiredMeanwhile()
    {
        // release lists no live claim, OTHER acquires and labels, then release removes the label.
        var world = new ForgeClaimWorld(Claim(5, Me));
        var listings = 0;
        world.After(
            argv => IsListing(argv) && ++listings > 0,
            2,
            async () =>
            {
                var written = await ForgeMarkers.WriteAsync(
                    world.Store.Forge,
                    Slug,
                    Issue,
                    "claim",
                    [.. ForgeMarkersWorld.Match, F("holder", Other)],
                    $"Claimed by {Other}.",
                    ForgeMarkersWorld.Match,
                    cancellationToken: Token);
                Assert.True(written.Won);
            });

        var (result, exit) = await Release(world);

        Assert.Equal((0, "released", false), (exit, result.Verdict, result.LabelRemoved));
        Assert.Equal([Remove, Ensure, Add], world.Mutations().TakeLast(3));
        Assert.Equal([Other], world.Live().Select(marker => marker.Fields.Single(pair => pair.Key == "holder").Value));
    }

    [Fact]
    public async Task ReleaseRetryFinishesAfterTheCommentEditFailed()
    {
        // The end marker is written, the PATCH fails; the same release again completes it.
        var world = new ForgeClaimWorld(Claim(5, Me));
        world.FailNext(IsPatch, "gh: Bad Request (HTTP 400)");

        var failure = await Assert.ThrowsAsync<ForgeError>(() => Release(world));

        Assert.Equal("gh_failed", failure.Code);
        Assert.Equal([Post(EndBody(5, "done")), Patch(5, ClaimBody(Me, F("released", "done")))], world.Mutations());

        var (result, exit) = await Release(world);

        Assert.Equal((0, "released", (BigInteger)5, true), (exit, result.Verdict, result.CommentId, result.LabelRemoved));
        Assert.Equal(
            [Post(EndBody(5, "done")), Patch(5, ClaimBody(Me, F("released", "done"))), Patch(5, ClaimBody(Me, F("released", "done"))), Remove],
            world.Mutations());
        Assert.Equal([(BigInteger)5, 40], world.Store.StoredIds()); // no second end marker
    }

    [Fact]
    public async Task ReleaseRetryRemovesTheLabelAfterItsRemovalFailed()
    {
        // Everything is written, only the label removal failed; the retry removes it.
        var world = new ForgeClaimWorld(Claim(5, Me));
        world.FailNext(argv => argv.SequenceEqual(Remove), "gh: Server Error (HTTP 500)");

        var failure = await Assert.ThrowsAsync<ForgeError>(() => Release(world));
        Assert.Equal("gh_failed", failure.Code);

        var (result, exit) = await Release(world);

        Assert.Equal((0, "released", (BigInteger)5, true), (exit, result.Verdict, result.CommentId, result.LabelRemoved));
        Assert.Equal(Remove, world.Mutations()[^1]);
        Assert.Equal(2, world.Store.StoredIds().Count); // no second end marker
        Assert.Equal(1, world.Mutations().Count(argv => argv.SequenceEqual(Patch(5, ClaimBody(Me, F("released", "done")))))); // no second edit
    }

    [Theory]
    [InlineData("end")]
    [InlineData("label")]
    public async Task ReleaseRetryFinishesRetiringTheOwnerActions(string failing)
    {
        // The claim is ended and edited, then retirement fails at the marker's end or at the label removal; the same
        // release again ends the marker and removes the label.
        var world = new ForgeClaimWorld(Claim(5, Me), ForgeMarkersWorld.Comment(30, OwnerActionBody(5, Me)));
        world.FailNext(
            failing == "label" ? argv => argv.SequenceEqual(OwnerActionRemove) : argv => Post(EndBody(30, "released")).SequenceEqual(argv),
            "gh: Server Error (HTTP 500)");

        var failure = await Assert.ThrowsAsync<ForgeError>(() => Release(world));
        Assert.Equal("gh_failed", failure.Code);

        var (result, exit) = await Release(world);

        Assert.Equal((0, "released", (BigInteger)5), (exit, result.Verdict, result.CommentId));
        Assert.Empty(world.Live("owner-action"));
        Assert.Equal([OwnerActionRemove, Remove], world.Mutations().TakeLast(2));
        Assert.Equal(1, world.Mutations().Count(argv => argv.SequenceEqual(Post(EndBody(5, "done")))));
    }

    [Fact]
    public async Task ReleaseAfterALaterClaimDoesNotTouchAnOldClaim()
    {
        // Claim 5 was released, a delayed renew PATCH dropped its `released` field and OTHER claimed since; a release by ME
        // now holds nothing and leaves claim 5 as it is.
        var dropped = ClaimBody(Me, F("renewed", "1"));
        var world = new ForgeClaimWorld(
            ForgeMarkersWorld.Comment(5, dropped),
            ForgeMarkersWorld.Comment(6, EndBody(5, "done")),
            Claim(7, Other));

        var (result, exit) = await Release(world);

        Assert.Equal((3, "not_held", (BigInteger?)null, false), (exit, result.Verdict, result.CommentId, result.LabelRemoved));
        Assert.Empty(world.Mutations());
        Assert.Equal(dropped, world.Body(5));
    }

    [Fact]
    public async Task ReleaseByANonHolderLeavesTheLabelOfALiveClaim()
    {
        var world = new ForgeClaimWorld(Claim(5, Other));

        var (result, exit) = await Release(world);

        Assert.Equal((3, "not_held", false), (exit, result.Verdict, result.LabelRemoved));
        Assert.Empty(world.Mutations());
    }

    [Fact]
    public async Task RenewRewritesTheCallerFieldsAndKeepsTookOnlyForTheSameSessionAndSprint()
    {
        const string Sprint = "0123456789abcdef";
        JsonObject Held() => Claim(
            5,
            Me,
            F("branch", "old"),
            F("session", "s-old"),
            F("sprint", Sprint),
            F("pid", "11"),
            F("took", "3"),
            F("tookbranch", "topic"),
            F("stopped", "plan-blocked"));

        // The same session and sprint: took and tookbranch stay, stopped goes, branch and the process are rewritten.
        var same = new ForgeClaimWorld(Held());
        var (renewed, exit) = await Renew(same, branch: "new", host: new Caller("s-old", Sprint, new Dictionary<string, string> { ["pid"] = "22", ["pstart"] = "7" }));
        Assert.Equal((0, "renewed"), (exit, renewed.Verdict));
        Assert.Equal(
            ClaimBody(Me, F("branch", "new"), F("renewed", "1"), F("session", "s-old"), F("sprint", Sprint), F("pid", "22"), F("pstart", "7"), F("took", "3"), F("tookbranch", "topic")),
            same.Body(5));

        // Another session: took and tookbranch go, and a field the caller cannot record (pid) goes.
        var other = new ForgeClaimWorld(Held());
        await Renew(other, branch: "new", host: new Caller("s-new", Sprint, new Dictionary<string, string>()));
        Assert.Equal(
            ClaimBody(Me, F("branch", "new"), F("renewed", "1"), F("session", "s-new"), F("sprint", Sprint)),
            other.Body(5));
    }

    [Fact]
    public async Task ParkRecordsTheStopOnTheHoldersLiveClaimAndRenewClearsIt()
    {
        var world = new ForgeClaimWorld(Claim(5, Me, F("branch", "topic")));

        var (parked, exit) = await Park(world);

        Assert.Equal((0, "parked", (BigInteger?)5), (exit, parked.Verdict, parked.CommentId));
        Assert.Equal([Patch(5, ClaimBody(Me, F("branch", "topic"), F("stopped", "plan-blocked")))], world.Mutations());

        await Renew(world);

        Assert.Equal(ClaimBody(Me, F("branch", "topic"), F("renewed", "1")), world.Body(5));
    }

    [Fact]
    public async Task ParkWithoutTheHoldersLiveClaimIsNotHeld()
    {
        var world = new ForgeClaimWorld(Claim(5, Other));

        var (result, exit) = await Park(world);

        Assert.Equal((3, "not_held", Other), (exit, result.Verdict, result.By));
        Assert.Empty(world.Mutations());
    }

    private sealed class Caller(string session, string sprint, IReadOnlyDictionary<string, string> process) : IClaimHost
    {
        public string ThisHost => "mbp";

        public IReadOnlyDictionary<string, string> Identity() => new Dictionary<string, string> { ["session"] = session, ["sprint"] = sprint };

        public IReadOnlyDictionary<string, string> ProcessFields(string? holder) => process;

        public SessionReading SessionReading(string? session, string caller, long? pid, string? start) => Claims.SessionReading.Unreadable;

        public WorktreeReport WorktreeReport(string slug, string? branch) => new(null, null);

        public bool WorktreeHeld(string? worktree, string caller) => false;
    }
}
