using global::System.Numerics;
using AgentTools.Claims;
using AgentTools.System;
using Xunit;
using static AgentTools.Claims.Tests.ForgeClaimWorld;

namespace AgentTools.Claims.Tests;

/// <summary>The handover (D12), the early takeover and the in-place own takeover (D6) of <c>acquire</c>, driven by a fake
/// <see cref="IClaimHost"/> that reads what each test needs; ClaimHostTests drives the production host through a takeover.
/// <see cref="AClaimOfTheCallersHolderRecordingAnotherGoneSessionIsTakenOverInPlace"/> is also the port of
/// <c>test_a_new_session_of_the_same_holder_takes_over_a_gone_session</c> of <c>TakeoverRecoveryTest</c> in
/// the removed Python test_forge_claims_takeover, with its second call the "after the handoff" row of
/// <c>test_the_same_session_of_the_same_holder_stays_already_held</c>; ForgeClaimTakeoverRecoveryTests ports the rest of that class.</summary>
public sealed class ForgeClaimTakeoverTests
{
    private const string Sprint = "0123456789abcdef";
    private const string Caller = "s-caller";
    private const string Parked = "mbp/batch-x";

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private static KeyValuePair<string, string> F(string key, string value) => KeyValuePair.Create(key, value);

    private static ForgeClaim ClaimOf(ForgeClaimWorld world, Host host) => new(world.Forge, host);

    private static global::System.Text.Json.Nodes.JsonObject Stamped(int id, string body) => ForgeMarkersWorld.Comment(id, body);

    private static AcquireRequest Request(string? branch = null) => new(Slug, Issue, Me, branch);

    // A takeover report as a value that compares: its uncommitted paths are a list, which a record compares by reference.
    private static (BigInteger, string?, string?, string?, string?, string?) Report(int claim, string holder, string? branch, string? worktree, string[]? uncommitted, string? reason = null) =>
        (claim, holder, branch, worktree, uncommitted is null ? null : string.Join("|", uncommitted), reason);

    private static (BigInteger, string?, string?, string?, string?, string?) Shape(TakeoverReport? report) =>
        (report!.Claim, report.Holder, report.Branch, report.Worktree, report.Uncommitted is null ? null : string.Join("|", report.Uncommitted), report.Reason);

    [Fact]
    public async Task AParkedClaimIsHandedOverToTheSameSprintOnThisHost()
    {
        var world = new ForgeClaimWorld(Claim(5, Parked, F("branch", "topic"), F("sprint", Sprint), F("stopped", "plan-blocked")));
        var host = new Host(readings: SessionReading.Unreadable, report: new WorktreeReport("/w/topic", ["a.txt"]));

        var (result, exit) = await ClaimOf(world, host).RunAsync(Request(), Token);

        Assert.Equal((0, "acquired", (BigInteger?)41), (exit, result.Verdict, result.CommentId));
        Assert.Equal(
            [
                Post(EndBody(5, "handover", F("successor", Me), F("sprint", Sprint))),
                Patch(5, ClaimBody(Parked, F("branch", "topic"), F("sprint", Sprint), F("stopped", "plan-blocked"), F("released", "handover"))),
                Post(ClaimBody(Me, F("branch", "topic"), F("session", Caller), F("sprint", Sprint), F("took", "5"))),
                Ensure,
                Add,
            ],
            world.Mutations());
        Assert.Equal(Report(5, Parked, "topic", "/w/topic", ["a.txt"], "handover"), Shape(result.Acquire!.Takeover));
        Assert.Equal([Me], world.Live().Select(marker => marker.Fields.Single(pair => pair.Key == "holder").Value));
    }

    [Fact]
    public async Task AParkedClaimOfAnotherSprintIsHeldBy()
    {
        var world = new ForgeClaimWorld(Claim(5, Parked, F("sprint", "fedcba9876543210"), F("stopped", "plan-blocked")));

        var (result, exit) = await ClaimOf(world, new Host()).RunAsync(Request(), Token);

        Assert.Equal((3, "held_by", Parked), (exit, result.Verdict, result.By));
        Assert.Null(result.Acquire!.Takeover);
        Assert.Empty(world.Mutations());
    }

    [Fact]
    public async Task AClaimTheHostReadsGoneIsTakenOverWithTheFormerBranch()
    {
        var world = new ForgeClaimWorld(
            Claim(5, "mbp/session-other", F("branch", "topic"), F("session", "s-other"), F("sprint", Sprint), F("pid", "4242"), F("pstart", "99")));
        var host = new Host(readings: SessionReading.Gone, report: new WorktreeReport(null, null));

        var (result, exit) = await ClaimOf(world, host).RunAsync(Request(), Token);

        Assert.Equal((0, "acquired"), (exit, result.Verdict));
        Assert.Equal(
            [
                Post(EndBody(5, "holder-gone", F("successor", Caller), F("sprint", Sprint))),
                Patch(
                    5,
                    ClaimBody("mbp/session-other", F("branch", "topic"), F("session", "s-other"), F("sprint", Sprint), F("pid", "4242"), F("pstart", "99"), F("released", "holder-gone"))),
                Post(ClaimBody(Me, F("branch", "topic"), F("session", Caller), F("sprint", Sprint), F("took", "5"))),
                Ensure,
                Add,
            ],
            world.Mutations());
        Assert.Equal(Report(5, "mbp/session-other", "topic", null, null), Shape(result.Acquire!.Takeover));
    }

    [Fact]
    public async Task ARetryAfterTheReleaseEditFailedFinishesTheHandoverAndReadsNoGitAgain()
    {
        var world = new ForgeClaimWorld(Claim(5, Parked, F("branch", "topic"), F("sprint", Sprint), F("stopped", "plan-blocked")));
        var host = new Host(report: new WorktreeReport("/w/topic", []));
        var request = Request(); // the tries of one invocation share it
        world.FailNext(argv => argv is ["api", "-X", "PATCH", ..], "gh: Bad Request (HTTP 400)");

        await Assert.ThrowsAsync<ForgeError>(() => ClaimOf(world, host).RunAsync(request, Token));
        var (result, exit) = await ClaimOf(world, host).RunAsync(request, Token);

        Assert.Equal((0, "acquired"), (exit, result.Verdict));
        Assert.Equal(Report(5, Parked, "topic", "/w/topic", [], "handover"), Shape(result.Acquire!.Takeover));
        Assert.Equal(1, host.WorktreeReads);
        Assert.Equal(1, world.Mutations().Count(argv => argv.SequenceEqual(Post(EndBody(5, "handover", F("successor", Me), F("sprint", Sprint))))));
        Assert.Contains("took=5", world.Live().Single().Body);
    }

    [Fact]
    public async Task ARetryAfterTheHandoversReplacementLostItsReplyStillReportsTheHandover()
    {
        // The handover's end and release edit landed, and so did the replacement claim; only its reply was lost.
        var world = new ForgeClaimWorld(
            Stamped(5, ClaimBody(Parked, F("branch", "topic"), F("sprint", Sprint), F("stopped", "plan-blocked"), F("released", "handover"))),
            ForgeMarkersWorld.Comment(41, EndBody(5, "handover", F("successor", Me), F("sprint", Sprint))),
            ForgeMarkersWorld.Comment(42, ClaimBody(Me, F("branch", "topic"), F("session", Caller), F("sprint", Sprint), F("took", "5"))));
        var host = new Host(readings: SessionReading.Unreadable, report: new WorktreeReport("/w/topic", []));

        var (result, exit) = await ClaimOf(world, host).RunAsync(Request(), Token);

        Assert.Equal((0, "already_held", (BigInteger?)42), (exit, result.Verdict, result.CommentId));
        Assert.Equal(Report(5, Parked, "topic", "/w/topic", [], "handover"), Shape(result.Acquire!.Takeover));
    }

    [Fact]
    public async Task AClaimOfTheCallersHolderRecordingAnotherGoneSessionIsTakenOverInPlace()
    {
        var world = new ForgeClaimWorld(Claim(5, Me, F("session", "s-old"), F("sprint", Sprint), F("pid", "4242"), F("pstart", "99")));
        var host = new Host(readings: SessionReading.Gone, report: new WorktreeReport("/w/x", []));

        var (result, exit) = await ClaimOf(world, host).RunAsync(Request(), Token);

        Assert.Equal((0, "already_held", (BigInteger?)5), (exit, result.Verdict, result.CommentId));
        Assert.Equal(
            [Patch(5, ClaimBody(Me, F("session", Caller), F("sprint", Sprint), F("took", "5"), F("tookbranch", "-"))), Ensure, Add],
            world.Mutations());
        Assert.Equal(Report(5, Me, null, "/w/x", []), Shape(result.Acquire!.Takeover));

        // A later call finds the claim recording the caller's session, sprint and took, and reports the takeover again.
        var again = await ClaimOf(world, host).RunAsync(Request(), Token);
        Assert.Equal((0, "already_held"), (again.Exit, again.Result.Verdict));
        Assert.Equal(Report(5, Me, null, "/w/x", []), Shape(again.Result.Acquire!.Takeover));
    }

    private sealed class Host(SessionReading readings = SessionReading.Unreadable, WorktreeReport? report = null) : IClaimHost
    {
        public int WorktreeReads { get; private set; }

        public string ThisHost => "mbp";

        public IReadOnlyDictionary<string, string> Identity() => new Dictionary<string, string> { ["session"] = Caller, ["sprint"] = Sprint };

        public IReadOnlyDictionary<string, string> ProcessFields(string? holder) => new Dictionary<string, string>();

        public SessionReading SessionReading(string? session, string caller, long? pid, string? start) => readings;

        public WorktreeReport WorktreeReport(string slug, string? branch)
        {
            WorktreeReads++;
            return report ?? new WorktreeReport(null, null);
        }

        public bool WorktreeHeld(string? worktree, string caller) => false;
    }
}
