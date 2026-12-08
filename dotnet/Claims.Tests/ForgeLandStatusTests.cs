using global::System.Text.Json.Nodes;
using Xunit;
using static AgentTools.Claims.Tests.ForgeLandWorld;

namespace AgentTools.Claims.Tests;

/// <summary>forge-claim <c>land status</c>: free, held_by or stale, with the holder derived from the pull request's claim, and
/// never a write. Ports ReleaseStatusTest.test_status_verdicts_and_no_writes, StaleDecisionTest.test_status_is_held_by_not_stale
/// and the status and lander-view tests of SyncHolderTest of the removed Python test_forge_land_lock.</summary>
public sealed class ForgeLandStatusTests
{
    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private static readonly string[] EventReads = ["check-runs", "/reviews", "/activity", "rate_limit", $"/commits/{B}/status"];

    [Fact]
    public async Task AFreeLockAnswersFreeAndWritesNothing()
    {
        var world = new ForgeLandWorld();

        var (exit, answer) = await world.Land("status", A, Token);

        Assert.Equal((0, "free"), (exit, answer["verdict"]!.GetValue<string>()));
        Assert.Null(answer["lock_sha"]);
        Assert.Null(answer["pr"]);
        Assert.Empty(world.Writes());
    }

    [Theory]
    [InlineData("held_by", 12, false, false, null)]
    [InlineData("stale", 12, true, true, null)]
    [InlineData("stale", 14, true, false, 14)]
    public async Task StatusVerdictsWriteNothing(string verdict, int pr, bool closed, bool merged, int? second)
    {
        var world = new ForgeLandWorld(B);
        JsonObject[] prs = second is { } other
            ? [LandPull(12, "closed", sha: B), LandPull(other, "closed", sha: B)]
            : [LandPull(12, closed ? "closed" : "open", merged, sha: B)];
        world.Pulls(B, prs);

        var (exit, answer) = await world.Land("status", A, Token);

        Assert.Equal((0, verdict, B, pr), (exit, answer["verdict"]!.GetValue<string>(), answer["lock_sha"]!.GetValue<string>(), answer["pr"]!.GetValue<int>()));
        Assert.Empty(world.Writes());
    }

    [Fact]
    public async Task AnOpenLockIsHeldByNotStaleHoweverOldItsEvents()
    {
        var world = new ForgeLandWorld(B);
        world.Pulls(A, LandPull(11, sha: A));
        world.Pulls(B, LandPull(12, sha: B));

        var (exit, answer) = await world.Land("status", A, Token);

        Assert.Equal((0, "held_by", 12), (exit, answer["verdict"]!.GetValue<string>(), answer["pr"]!.GetValue<int>()));
        Assert.DoesNotContain(world.Calls, call => call.Any(part => EventReads.Any(word => part.Contains(word, StringComparison.Ordinal))));
    }

    [Fact]
    public async Task TheHolderIsTheClaimWinnerOfTheFirstClosingIssue()
    {
        var world = new ForgeLandWorld(B);
        world.Pulls(B, LandPull(12, sha: B));
        world.Closing(12, 7);
        world.Claimed(7, Other);

        var (exit, answer) = await world.Land("status", A, Token);

        Assert.Equal((0, "held_by", B, 12, Other), (exit, answer["verdict"]!.GetValue<string>(), answer["lock_sha"]!.GetValue<string>(), answer["pr"]!.GetValue<int>(), answer["by"]!.GetValue<string>()));
    }

    [Fact]
    public async Task AnOpenSyncPullRequestIsSeenAsTheHolderFromTheOpenListing()
    {
        var world = SyncWorld(A);
        world.Closing(30, 7);
        world.Claimed(7, Other);

        var (exit, answer) = await world.Land("status", B, Token);

        Assert.Equal((0, "held_by", A, 30, Other), (exit, answer["verdict"]!.GetValue<string>(), answer["lock_sha"]!.GetValue<string>(), answer["pr"]!.GetValue<int>(), answer["by"]!.GetValue<string>()));
        Assert.Empty(world.Reads(ClosedBased)); // the open listing answered first
    }

    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public async Task AMergedOrClosedSyncLockIsStale(bool merged)
    {
        var world = SyncWorld(A, SyncPull(30, "closed", merged));

        var (exit, answer) = await world.Land("status", B, Token);

        Assert.Equal((0, "stale", 30), (exit, answer["verdict"]!.GetValue<string>(), answer["pr"]!.GetValue<int>()));
    }

    [Fact]
    public async Task AnOpenSyncHoldsAlthoughAClosedOneHadTheSameHead()
    {
        var world = SyncWorld(A);
        world.Based(SyncPull(29, "closed"));

        var (exit, answer) = await world.Land("status", B, Token);

        Assert.Equal((0, "held_by", 30), (exit, answer["verdict"]!.GetValue<string>(), answer["pr"]!.GetValue<int>()));
    }

    [Fact]
    public async Task AnOpenSyncHoldsAlthoughAMergedReleaseTheCommitLookupListsHadTheSameHead()
    {
        // The commit lookup of A lists merged release 9, whose head is A itself; open sync 30 has that head too and the lookup omits it.
        var world = SyncWorld(A, releaseHead: A);

        var (exit, answer) = await world.Land("status", B, Token);

        Assert.Equal((0, "held_by", 30), (exit, answer["verdict"]!.GetValue<string>(), answer["pr"]!.GetValue<int>()));
    }

    [Fact]
    public async Task AForkPullRequestWithThatHeadNeverHoldsTheLock()
    {
        var world = SyncWorld(A, SyncPull(30, headRepo: "mallory/widgets"));

        var (exit, answer) = await world.Land("status", B, Token);

        Assert.Equal((0, "stale", 9), (exit, answer["verdict"]!.GetValue<string>(), answer["pr"]!.GetValue<int>()));
    }

    // Sync pull request 30 is open on the locked branch with head A, a commit on the default branch; the commit lookup of A
    // lists only merged release 9, whose head was D.
    private static ForgeLandWorld SyncWorld(string lockSha, JsonObject? sync = null, string? releaseHead = null)
    {
        var world = new ForgeLandWorld(lockSha);
        world.PullsByCommit(A, ReleasePull(9, "closed", true, sha: releaseHead ?? D));
        world.Pulls(B, LandPull(11, sha: B));
        world.Based(sync ?? SyncPull(30));
        return world;
    }
}
