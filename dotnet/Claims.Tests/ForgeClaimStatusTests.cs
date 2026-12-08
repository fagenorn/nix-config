using global::System.Numerics;
using AgentTools.Claims;
using AgentTools.System;
using Xunit;
using static AgentTools.Claims.Tests.ForgeClaimWorld;

namespace AgentTools.Claims.Tests;

/// <summary>StatusTest of the removed Python test_forge_claim against the forge-claim world: the server's clock is the only clock,
/// 24 hours unrenewed make a claim stale and ask nobody, 72 hours abandoned and released, and a ticked release box is honoured by status
/// and by acquire. The Python <c>test_the_clock_seam_reaches_both_modules</c> patches the host clock of two Python modules
/// and has no .NET counterpart: <c>ForgeClaimCliTests</c> holds the no-host-clock test.</summary>
public sealed class ForgeClaimStatusTests
{
    private const string Old = "2026-11-01T00:00:00Z"; // the world's server now is 2026-11-06T10:00:00Z: past the 72 hour abandonment
    private const string StaleOnly = "2026-11-04T10:00:00Z"; // 48 hours before it: stale, not abandoned
    private const string Sprint = "0123456789abcdef";
    private static readonly IReadOnlyList<string> Push = ["api", $"repos/{Slug}/activity?ref=refs/heads/topic&activity_type=push&per_page=1"];
    private static readonly IReadOnlyList<string> Prs = ["api", $"repos/{Slug}/pulls?state=all&head=octo:topic&per_page=100"];

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private static KeyValuePair<string, string> F(string key, string value) => KeyValuePair.Create(key, value);

    private static Task<ForgeClaimOutcome> Status(ForgeClaimWorld world, IClaimHost? host = null) =>
        new ForgeClaim(world.Forge, host ?? new ClaimHost(_ => null, new StubLiveness())).RunAsync(new StatusRequest(Slug, Issue, Me), Token);

    private static Task<ForgeClaimOutcome> Acquire(ForgeClaimWorld world, string holder = Me) =>
        new ForgeClaim(world.Forge, new ClaimHost(_ => null, new StubLiveness())).RunAsync(new AcquireRequest(Slug, Issue, holder, null), Token);

    private static Task<ForgeClaimOutcome> Renew(ForgeClaimWorld world, string holder) =>
        new ForgeClaim(world.Forge, new ClaimHost(_ => null, new StubLiveness())).RunAsync(new RenewRequest(Slug, Issue, holder, null), Token);

    private static bool IsListing(IReadOnlyList<string> argv) => argv.SequenceEqual(ForgeMarkersWorld.List);

    private static IEnumerable<string> Holders(ForgeClaimWorld world) =>
        world.Live().Select(marker => marker.Fields.Single(pair => pair.Key == "holder").Value);

    private static global::System.Text.Json.Nodes.JsonObject Stamped(int id, string body, string at) => ForgeMarkersWorld.Comment(id, body, at);

    private static readonly string VerifyPrompt = ForgeMarkers.Render(
        "owner-action",
        [F("reason", "verify-ask"), F("block", "10.0123456789abcdef"), F("check", "0"), F("host", "mbp")],
        "AC1: the owner's answer is needed.",
        "Is the dock icon bright?\n\n- [ ] Accept\n- [ ] Reject");

    [Fact]
    public async Task AStaleClaimPostsNoOwnerActionAndAddsNoLabel()
    {
        var world = new ForgeClaimWorld(Stamped(5, ClaimBody(Other), StaleOnly));

        var results = new[] { await Status(world), await Status(world) };

        Assert.Equal(
            [(0, "stale", Other), (0, "stale", Other)],
            results.Select(r => (r.Exit, r.Result.Verdict, r.Result.By)));
        Assert.All(results, r => Assert.Empty(r.Result.Status!.ReleasedAbandoned));
        Assert.Empty(world.Store.CommentPosts());
        Assert.DoesNotContain(world.Mutations(), argv => argv.SequenceEqual(OwnerActionAdd));
        Assert.Equal([Other], Holders(world));
    }

    [Fact]
    public async Task AStaleStatusWithdrawsAPromptPostedBefore()
    {
        var world = new ForgeClaimWorld(Stamped(5, ClaimBody(Other), StaleOnly), ForgeMarkersWorld.Comment(30, OwnerActionBody(5, Other)));

        var (result, exit) = await Status(world);

        Assert.Equal((0, "stale", Other), (exit, result.Verdict, result.By));
        Assert.Equal([Post(EndBody(30, "withdrawn")), OwnerActionRemove], world.Mutations());
        Assert.Empty(world.Live("owner-action"));
        Assert.Equal([Other], Holders(world));
    }

    [Fact]
    public async Task AStaleStatusRetriedAfterItsPromptWasEndedButItsLabelRemovalFailedRemovesTheLabel()
    {
        var world = new ForgeClaimWorld(Stamped(5, ClaimBody(Other), StaleOnly), ForgeMarkersWorld.Comment(30, OwnerActionBody(5, Other)));
        world.FailNext(argv => argv.SequenceEqual(OwnerActionRemove), "gh: Server Error (HTTP 500)");

        var failure = await Assert.ThrowsAsync<ForgeError>(() => Status(world));
        Assert.Equal("gh_failed", failure.Code);
        Assert.Contains(world.Mutations(), argv => argv.SequenceEqual(Post(EndBody(30, "withdrawn"))));

        var (result, exit) = await Status(world);

        Assert.Equal((0, "stale", Other), (exit, result.Verdict, result.By));
        Assert.Equal(1, world.Mutations().Count(argv => argv.SequenceEqual(Post(EndBody(30, "withdrawn")))));
        Assert.Equal(2, world.Mutations().Count(argv => argv.SequenceEqual(OwnerActionRemove)));
        Assert.Equal([Other], Holders(world));
    }

    [Fact]
    public async Task AnAbandonmentMarkerOfAnUntrustedAuthorPersistsNothingOnTheClaim()
    {
        const string Fresh = "2026-11-05T10:00:01Z";
        var stranger = ForgeMarkersWorld.Comment(6, EndBody(5, "abandoned"), Fresh, association: "NONE");
        var world = new ForgeClaimWorld(Stamped(5, ClaimBody(Other), Fresh), stranger);

        var (result, exit) = await Status(world);

        Assert.Equal(0, exit);
        Assert.Empty(result.Status!.ReleasedAbandoned);
        Assert.DoesNotContain(world.Mutations(), argv => argv.Contains("PATCH"));
        Assert.Equal(ClaimBody(Other), world.Body(5));
    }

    [Fact]
    public async Task AnAbandonmentMarkerOfACollaboratorIsFinished()
    {
        var collaborator = ForgeMarkersWorld.Comment(6, EndBody(5, "abandoned"), Old, association: "COLLABORATOR");
        var world = new ForgeClaimWorld(Stamped(5, ClaimBody(Other), Old), collaborator);

        var (result, exit) = await Status(world);

        Assert.Equal((0, "free"), (exit, result.Verdict));
        Assert.Equal([(BigInteger)5], result.Status!.ReleasedAbandoned);
        Assert.Equal(ClaimBody(Other, F("released", "abandoned")), world.Body(5));
    }

    [Fact]
    public async Task AClaimIdleFor72HoursIsReleasedByStatus()
    {
        var world = new ForgeClaimWorld(Stamped(5, ClaimBody(Other), "2026-11-03T10:00:00Z"));

        var (result, exit) = await Status(world);

        Assert.Equal((0, "free"), (exit, result.Verdict));
        Assert.Equal([(BigInteger)5], result.Status!.ReleasedAbandoned);
        Assert.Equal([Post(EndBody(5, "abandoned")), Remove, Patch(5, ClaimBody(Other, F("released", "abandoned")))], world.Mutations());
        Assert.Empty(world.Live());
    }

    [Fact]
    public async Task AClaimOneSecondShortOf72HoursIsKeptByStatus()
    {
        var world = new ForgeClaimWorld(Stamped(5, ClaimBody(Other), "2026-11-03T10:00:01Z"));

        var (result, exit) = await Status(world);

        Assert.Equal((0, "stale"), (exit, result.Verdict));
        Assert.Empty(result.Status!.ReleasedAbandoned);
        Assert.Empty(world.Mutations());
    }

    [Fact]
    public async Task AcquireReleasesAnAbandonedClaim()
    {
        var world = new ForgeClaimWorld(Stamped(5, ClaimBody(Other), Old));

        var (result, exit) = await Acquire(world);

        Assert.Equal((0, "acquired", (BigInteger?)41), (exit, result.Verdict, result.CommentId)); // the end is comment 40
        Assert.Equal([(BigInteger)5], result.Acquire!.ReleasedAbandoned);
        Assert.Equal(
            [Post(EndBody(5, "abandoned")), Remove, Patch(5, ClaimBody(Other, F("released", "abandoned"))), Post(ClaimBody(Me)), Ensure, Add],
            world.Mutations());
        Assert.Equal([Me], Holders(world));
    }

    [Fact]
    public async Task AcquireAgainstAStaleButNotAbandonedClaimIsHeldBy()
    {
        var world = new ForgeClaimWorld(Stamped(5, ClaimBody(Other), StaleOnly));

        var (result, exit) = await Acquire(world);

        Assert.Equal((3, "held_by", Other), (exit, result.Verdict, result.By));
        Assert.Empty(result.Acquire!.ReleasedAbandoned);
        Assert.Empty(world.Mutations());
    }

    [Fact]
    public async Task AFreeIssueReadsNoServerClock()
    {
        var world = new ForgeClaimWorld();

        var (result, exit) = await Status(world);

        Assert.Equal((0, "free", (BigInteger?)null), (exit, result.Verdict, result.CommentId));
        Assert.Empty(result.Status!.ReleasedByOwner);
        Assert.Null(result.Status.ActivityAt);
        Assert.DoesNotContain(Now, world.Calls, new ArgvComparer());
    }

    [Fact]
    public async Task AFreshClaimIsHeldBy()
    {
        var world = new ForgeClaimWorld(Stamped(5, ClaimBody(Other), "2026-11-05T10:00:01Z"));

        var (result, exit) = await Status(world);

        Assert.Equal((0, "held_by", Other, (BigInteger?)5, "2026-11-05T10:00:01Z"), (exit, result.Verdict, result.By, result.CommentId, result.Status!.ActivityAt));
        Assert.Empty(world.Mutations());
    }

    [Theory]
    [InlineData("push")]
    [InlineData("pr")]
    public async Task ABranchPushOrPullRequestEventKeepsAClaimFresh(string event_)
    {
        var world = new ForgeClaimWorld(Stamped(5, ClaimBody(Other, F("branch", "topic")), Old));
        world.Reply(Push, event_ == "push" ? """[{"timestamp": "2026-11-06T09:00:00Z"}]""" : "[]");
        world.Reply(Prs, event_ == "pr" ? """[{"updated_at": "2026-11-06T09:00:00Z"}]""" : "[]");

        var (result, exit) = await Status(world);

        Assert.Equal((0, "held_by", "2026-11-06T09:00:00Z"), (exit, result.Verdict, result.Status!.ActivityAt));
    }

    [Fact]
    public async Task AFreshClaimRetiresAnObsoleteOwnerAction()
    {
        var world = new ForgeClaimWorld(Claim(5, Other, F("renewed", "1")), ForgeMarkersWorld.Comment(30, OwnerActionBody(5, Other)));

        var (result, exit) = await Status(world);

        Assert.Equal((0, "held_by"), (exit, result.Verdict));
        Assert.Equal([Post(EndBody(30, "renewed")), OwnerActionRemove], world.Mutations());
    }

    [Fact]
    public async Task AFreshStatusKeepsTheLabelForAVerifyPendingPrompt()
    {
        var world = new ForgeClaimWorld(Claim(5, Other, F("renewed", "1")), ForgeMarkersWorld.Comment(30, OwnerActionBody(5, Other)), ForgeMarkersWorld.Comment(31, VerifyPrompt));

        var (result, exit) = await Status(world);

        Assert.Equal((0, "held_by"), (exit, result.Verdict));
        Assert.Equal([Post(EndBody(30, "renewed"))], world.Mutations());
    }

    [Fact]
    public async Task AStaleStatusLeavesAVerifyPendingPromptAndItsLabel()
    {
        var world = new ForgeClaimWorld(Stamped(5, ClaimBody(Other), StaleOnly), ForgeMarkersWorld.Comment(31, VerifyPrompt));

        var (result, exit) = await Status(world);

        Assert.Equal((0, "stale"), (exit, result.Verdict));
        Assert.DoesNotContain(world.Mutations(), argv => argv.SequenceEqual(Post(EndBody(31, "renewed"))) || argv.SequenceEqual(Post(EndBody(31, "released"))));
        Assert.DoesNotContain(OwnerActionRemove, world.Mutations(), new ArgvComparer());
        Assert.Contains(31, world.Live("owner-action").Select(marker => (int)marker.CommentId));
    }

    [Fact]
    public async Task ATickedBoxReleasesTheStaleClaimAndMakesStatusFree()
    {
        var world = new ForgeClaimWorld(Stamped(5, ClaimBody(Other), Old), ForgeMarkersWorld.Comment(30, OwnerActionBody(5, Other, ticked: true)));

        var (result, exit) = await Status(world);

        Assert.Equal((0, "free"), (exit, result.Verdict));
        Assert.Equal([(BigInteger)5], result.Status!.ReleasedByOwner);
        Assert.Empty(world.Live());
        Assert.Equal(
            [
                Post(EndBody(5, "owner-action")),
                Patch(5, ClaimBody(Other, F("released", "owner-action"))),
                Post(EndBody(30, "released")),
                Remove,
                OwnerActionRemove,
            ],
            world.Mutations());
    }

    [Fact]
    public async Task ATickOnAnAlreadyReleasedClaimOnlyEndsTheMarker()
    {
        var world = new ForgeClaimWorld(
            Stamped(5, ClaimBody(Other, F("released", "done")), Old),
            ForgeMarkersWorld.Comment(30, OwnerActionBody(5, Other, ticked: true)));

        var (result, exit) = await Status(world);

        Assert.Equal((0, "free"), (exit, result.Verdict));
        Assert.Empty(result.Status!.ReleasedByOwner);
        Assert.Equal([Post(EndBody(30, "released")), OwnerActionRemove], world.Mutations());
    }

    [Fact]
    public async Task ATickOnAClaimThatIsNoLongerStaleReleasesNothing()
    {
        var world = new ForgeClaimWorld(
            Stamped(5, ClaimBody(Other, F("branch", "topic")), Old),
            ForgeMarkersWorld.Comment(30, OwnerActionBody(5, Other, ticked: true)));
        world.Reply(Push, """[{"timestamp": "2026-11-06T09:00:00Z"}]""");
        world.Reply(Prs, "[]");

        var (result, exit) = await Status(world);

        Assert.Equal((0, "held_by"), (exit, result.Verdict));
        Assert.Empty(result.Status!.ReleasedByOwner);
        Assert.Equal([Post(EndBody(30, "renewed")), OwnerActionRemove], world.Mutations());
        Assert.Equal([Other], world.Live().Select(marker => marker.Fields.Single(pair => pair.Key == "holder").Value));
    }

    [Fact]
    public async Task TheHonourReadsNothingBetweenItsFreshListingAndTheEnd()
    {
        var world = new ForgeClaimWorld(
            Stamped(5, ClaimBody(Other, F("branch", "topic")), Old),
            ForgeMarkersWorld.Comment(30, OwnerActionBody(5, Other, ticked: true)));
        world.Reply(Push, "[]");
        world.Reply(Prs, "[]");

        var (result, exit) = await Status(world);

        Assert.Equal((0, "free"), (exit, result.Verdict));
        var calls = world.Calls;
        var ending = calls.ToList().FindIndex(argv => argv.SequenceEqual(Post(EndBody(5, "owner-action"))));
        Assert.Equal(ForgeMarkersWorld.List, calls[ending - 1]);
        Assert.Equal((1, 1), (calls.Take(ending).Count(argv => argv.SequenceEqual(Push)), calls.Take(ending).Count(argv => argv.SequenceEqual(Prs))));
    }

    [Fact]
    public async Task AClaimTheHostReadsGoneIsTakeoverEligible()
    {
        var world = new ForgeClaimWorld(
            Claim(5, "mbp/session-other", F("session", "s-other"), F("sprint", Sprint), F("pid", "4242"), F("pstart", "99")));

        var (result, exit) = await Status(world, new GoneHost());

        Assert.Equal((0, "takeover-eligible", (BigInteger?)5, "mbp/session-other"), (exit, result.Verdict, result.CommentId, result.By));
        Assert.Empty(world.Mutations());
    }

    [Fact]
    public async Task ATickAfterTheHolderRenewedReleasesNothing()
    {
        var world = new ForgeClaimWorld(Stamped(5, ClaimBody(Other), StaleOnly), ForgeMarkersWorld.Comment(30, OwnerActionBody(5, Other)));
        Assert.Equal("renewed", (await Renew(world, Other)).Result.Verdict); // ends marker 30
        var ticked = OwnerActionBody(5, Other, ticked: true);
        await ForgeMarkers.EditAsync(world.Forge, Slug, 30, ticked, Token); // the owner ticks the old box afterwards

        var (result, exit) = await Acquire(world);

        Assert.Equal((3, "held_by", Other), (exit, result.Verdict, result.By));
        Assert.Empty(result.Acquire!.ReleasedByOwner);
        Assert.Equal(Patch(30, ticked), world.Mutations()[^1]); // acquire mutated nothing
        Assert.Equal([Other], Holders(world));
        Assert.Empty(world.Live("owner-action"));
    }

    [Fact]
    public async Task AcquireAgainstAnUntickedStaleClaimIsHeldBy()
    {
        var world = new ForgeClaimWorld(Stamped(5, ClaimBody(Other), StaleOnly), ForgeMarkersWorld.Comment(30, OwnerActionBody(5, Other)));

        var (result, exit) = await Acquire(world);

        Assert.Equal((3, "held_by", Other), (exit, result.Verdict, result.By));
        Assert.Empty(world.Mutations());
    }

    [Fact]
    public async Task ATickedBoxReleasesAndAcquireProceeds()
    {
        var world = new ForgeClaimWorld(Stamped(5, ClaimBody(Other), Old), ForgeMarkersWorld.Comment(30, OwnerActionBody(5, Other, ticked: true)));

        var (result, exit) = await Acquire(world);

        Assert.Equal((0, "acquired", (BigInteger?)42), (exit, result.Verdict, result.CommentId));
        Assert.Equal([(BigInteger)5], result.Acquire!.ReleasedByOwner);
        Assert.Equal(
            [
                Post(EndBody(5, "owner-action")),
                Patch(5, ClaimBody(Other, F("released", "owner-action"))),
                Post(EndBody(30, "released")),
                Remove,
                OwnerActionRemove,
                Post(ClaimBody(Me)),
                Ensure,
                Add,
            ],
            world.Mutations());
        Assert.Equal([Me], Holders(world));
    }

    [Fact]
    public async Task ADelayedRenewalCannotReviveAClaimReleasedByTheBox()
    {
        // OTHER's renew reads claim 5; ME's acquire honours the tick and acquires; then the PATCH lands.
        var world = new ForgeClaimWorld(Stamped(5, ClaimBody(Other), Old), ForgeMarkersWorld.Comment(30, OwnerActionBody(5, Other, ticked: true)));
        world.After(
            IsListing,
            1,
            async () =>
            {
                var acquired = await Acquire(world);
                Assert.Equal((0, "acquired"), (acquired.Exit, acquired.Result.Verdict));
                Assert.Equal([(BigInteger)5], acquired.Result.Acquire!.ReleasedByOwner);
            });

        var (result, exit) = await Renew(world, Other);

        Assert.Equal((3, "not_held", (BigInteger?)5), (exit, result.Verdict, result.CommentId));
        Assert.Equal([Me], Holders(world));
    }

    [Fact]
    public async Task AnHonourDoesNotStripTheLabelFromAClaimAcquiredMeanwhile()
    {
        // Status honours the box and lists no live claim; OTHER acquires and labels before the label removal, which must be
        // followed by a restore. Listings: status, the honour's fresh re-check, the honour's closing listing.
        var world = new ForgeClaimWorld(Stamped(5, ClaimBody(Me), Old), ForgeMarkersWorld.Comment(30, OwnerActionBody(5, Me, ticked: true)));
        world.After(IsListing, 3, async () => Assert.Equal("acquired", (await Acquire(world, Other)).Result.Verdict));

        var (result, exit) = await Status(world);

        Assert.Equal((0, "held_by", Other), (exit, result.Verdict, result.By));
        Assert.Equal([(BigInteger)5], result.Status!.ReleasedByOwner);
        Assert.Equal([Remove, Add], world.Mutations().Where(argv => argv.SequenceEqual(Remove) || argv.SequenceEqual(Add)).TakeLast(2)); // the label ends on the issue
        Assert.Equal([Other], Holders(world));
    }

    [Theory]
    [InlineData(ForgeMarkersWorld.T0, "renewed", "1")]
    [InlineData(StaleOnly, "branch", "other")]
    public async Task TheFreshListingIsJudgedWhenTheBoxStaysTicked(string editedAt, string field, string value)
    {
        // The claim moves between the first listing and the fresh one while its box stays ticked: a renewal (updated_at
        // moves) or a branch change (judged a renewal even when the edit leaves updated_at old).
        var world = new ForgeClaimWorld(Stamped(5, ClaimBody(Other, F("branch", "topic")), Old), ForgeMarkersWorld.Comment(30, OwnerActionBody(5, Other, ticked: true)));
        world.Store.EditedAt = editedAt;
        world.Reply(Push, "[]");
        world.Reply(Prs, "[]");
        var moved = field == "branch" ? ClaimBody(Other, F("branch", value)) : ClaimBody(Other, F("branch", "topic"), F(field, value));
        world.After(IsListing, 1, () => ForgeMarkers.EditAsync(world.Forge, Slug, 5, moved, Token));

        var (result, exit) = await Acquire(world);

        Assert.Equal((3, "held_by", Other), (exit, result.Verdict, result.By));
        Assert.Empty(result.Acquire!.ReleasedByOwner);
        Assert.Contains(Post(EndBody(30, "renewed")), world.Mutations(), new ArgvComparer());
        Assert.Equal([Other], Holders(world));
    }

    [Fact]
    public async Task ARetriedHonourFinishesAReleaseWhoseEndLostItsReply()
    {
        // The claim's end for the box landed and its reply was lost: the retry finds the claim ended, finishes the release
        // (the claim's `released` field, the box's end), reports it and takes the in-progress label off.
        var world = new ForgeClaimWorld(
            Stamped(5, ClaimBody(Other), Old),
            ForgeMarkersWorld.Comment(30, OwnerActionBody(5, Other, ticked: true)),
            ForgeMarkersWorld.Comment(31, EndBody(5, "owner-action")));

        var (result, exit) = await Status(world);

        Assert.Equal((0, "free"), (exit, result.Verdict));
        Assert.Equal([(BigInteger)5], result.Status!.ReleasedByOwner);
        Assert.Equal(
            [
                Patch(5, ClaimBody(Other, F("released", "owner-action"))),
                Post(EndBody(30, "released")),
                Remove,
                OwnerActionRemove,
            ],
            world.Mutations());
    }

    [Fact]
    public async Task ATickReadBeforeTheHolderRenewedReleasesNothing()
    {
        // Acquire reads the stale claim and the ticked box, then OTHER renews (ending the box) before acquire writes; the
        // stale snapshot must not end the renewed claim.
        var world = new ForgeClaimWorld(Stamped(5, ClaimBody(Other), Old), ForgeMarkersWorld.Comment(30, OwnerActionBody(5, Other, ticked: true)));
        world.After(IsListing, 1, async () => Assert.Equal("renewed", (await Renew(world, Other)).Result.Verdict));

        var (result, exit) = await Acquire(world);

        Assert.Equal((3, "held_by", Other), (exit, result.Verdict, result.By));
        Assert.Empty(result.Acquire!.ReleasedByOwner);
        Assert.Equal([Other], Holders(world));
        Assert.DoesNotContain(Post(EndBody(5, "owner-action")), world.Mutations(), new ArgvComparer());
    }

    private sealed class ArgvComparer : IEqualityComparer<IReadOnlyList<string>>
    {
        public bool Equals(IReadOnlyList<string>? x, IReadOnlyList<string>? y) => x is not null && y is not null && x.SequenceEqual(y);

        public int GetHashCode(IReadOnlyList<string> obj) => obj.Count;
    }

    private sealed class GoneHost : IClaimHost
    {
        public string ThisHost => "mbp";

        public IReadOnlyDictionary<string, string> Identity() => new Dictionary<string, string> { ["session"] = "s-caller", ["sprint"] = Sprint };

        public IReadOnlyDictionary<string, string> ProcessFields(string? holder) => new Dictionary<string, string>();

        public SessionReading SessionReading(string? session, string caller, long? pid, string? start) => Claims.SessionReading.Gone;

        public WorktreeReport WorktreeReport(string slug, string? branch) => new(null, null);

        public bool WorktreeHeld(string? worktree, string caller) => false;
    }
}
