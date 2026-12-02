using global::System.Numerics;
using AgentTools.Claims;
using AgentTools.System;
using Xunit;
using static AgentTools.Claims.Tests.ForgeClaimWorld;

namespace AgentTools.Claims.Tests;

/// <summary>StatusTest of tests/test_forge_claim.py, for the verbs that run without acquire, against the forge-claim world:
/// the server's clock is the only clock, 24 hours unrenewed make a claim stale, and the stale prompt is posted once.</summary>
public sealed class ForgeClaimStatusTests
{
    private const string Old = "2026-11-01T00:00:00Z"; // the world's server now is 2026-11-06T10:00:00Z
    private const string Sprint = "0123456789abcdef";
    private static readonly IReadOnlyList<string> Push = ["api", $"repos/{Slug}/activity?ref=refs/heads/topic&activity_type=push&per_page=1"];
    private static readonly IReadOnlyList<string> Prs = ["api", $"repos/{Slug}/pulls?state=all&head=octo:topic&per_page=100"];

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private static KeyValuePair<string, string> F(string key, string value) => KeyValuePair.Create(key, value);

    private static Task<ForgeClaimOutcome> Status(ForgeClaimWorld world, IClaimHost? host = null) =>
        new ForgeClaim(world.Forge, host ?? new ClaimHost(_ => null)).RunAsync(new StatusRequest(Slug, Issue, Me), Token);

    private static global::System.Text.Json.Nodes.JsonObject Stamped(int id, string body, string at) => ForgeMarkersWorld.Comment(id, body, at);

    private static readonly string VerifyPrompt = ForgeMarkers.Render(
        "owner-action",
        [F("reason", "verify-ask"), F("block", "10.0123456789abcdef"), F("check", "0"), F("host", "mbp")],
        "AC1: the owner's answer is needed.",
        "Is the dock icon bright?\n\n- [ ] Accept\n- [ ] Reject");

    [Fact]
    public async Task StalePostsOneOwnerActionAcrossRepeatCalls()
    {
        var world = new ForgeClaimWorld(Stamped(5, ClaimBody(Other), "2026-11-05T10:00:00Z"));

        var results = new[] { await Status(world), await Status(world) };

        Assert.Equal(
            [(0, "stale", Other, (BigInteger?)40, true), (0, "stale", Other, 40, false)],
            results.Select(r => (r.Exit, r.Result.Verdict, r.Result.By, r.Result.Status!.OwnerActionCommentId, r.Result.Status.OwnerActionPosted)));
        Assert.Equal([Post(OwnerActionBody(5, Other))], world.Store.CommentPosts());
        Assert.Equal(2, world.Mutations().Count(argv => argv.SequenceEqual(OwnerActionAdd))); // reconciled on every stale call
        Assert.DoesNotContain(world.Mutations(), argv => argv.Contains("PATCH") || argv.Contains("DELETE"));
        Assert.Equal([Other], world.Live().Select(marker => marker.Fields.Single(pair => pair.Key == "holder").Value));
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
        var world = new ForgeClaimWorld(Stamped(5, ClaimBody(Other), Old), ForgeMarkersWorld.Comment(31, VerifyPrompt));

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
