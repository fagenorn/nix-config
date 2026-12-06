using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using Xunit;
using static AgentTools.Claims.Tests.ForgeLandWorld;

namespace AgentTools.Claims.Tests;

/// <summary>One-shot land <c>acquire</c> for and against a release pull request (issue 875, ADR-claims-009: the pull request
/// headed by the locked branch, based on the default branch, holds the branch's lock) and for a sync pull request whose head
/// is on the default branch (issue 905). Ports the one-shot tests of ReleaseHolderTest and SyncHolderTest of
/// the removed Python test_forge_land_lock; the <c>release</c> action and <c>--wait</c> parts of those tests belong to later slices.</summary>
public sealed class ForgeLandReleaseHolderTests
{
    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private static void DefaultBranch(ForgeLandWorld world) => world.Refs.Scripted.Respond(DefaultRead, stdout: Default + "\n");

    private static string Verdict(JsonObject answer) => answer["verdict"]!.GetValue<string>();

    private static int Pr(JsonObject answer) => answer["pr"]!.GetValue<int>();

    private static IEnumerable<IReadOnlyList<string>> Swaps(ForgeLandWorld world) =>
        world.Calls.Where(call => call.Any(part => part.Contains("updateRefs(", StringComparison.Ordinal)));

    // Sync pull request 30 is open on the locked branch with head A, a commit on the default branch; the commit lookup of A
    // lists only merged release 9, whose head was D.
    private static ForgeLandWorld SyncWorld(string? lockSha, JsonObject? sync = null)
    {
        var world = new ForgeLandWorld(lockSha);
        world.PullsByCommit(A, ReleasePull(9, "closed", true, sha: D));
        world.Pulls(B, LandPull(11, sha: B));
        world.Based(sync ?? SyncPull(30));
        return world;
    }

    [Fact]
    public async Task TheReleasePullRequestAcquiresAFreeLock()
    {
        var world = new ForgeLandWorld();
        DefaultBranch(world);
        world.Pulls(A, ReleasePull(20), LandPull(11, sha: D)); // pull request 11 merged the tip in

        var (exit, answer) = await world.Land("acquire", A, Token, "--release");

        Assert.Equal((0, "acquired", A, 20), (exit, Verdict(answer), answer["lock_sha"]!.GetValue<string>(), Pr(answer)));
        Assert.Null(answer["took_over"]);
        Assert.Equal(new Dictionary<string, string> { [Ref] = A }, world.Refs.Refs());

        var (againExit, again) = await world.Land("acquire", A, Token, "--release");

        Assert.Equal((0, "already_held", 20), (againExit, Verdict(again), Pr(again)));
    }

    [Fact]
    public async Task APullRequestThatIsNotTheReleaseWritesNothing()
    {
        var anotherHeadBranch = ReleasePull(20);
        anotherHeadBranch["head"]!["ref"] = "hotfix";
        Dictionary<string, JsonObject> rows = new()
        {
            ["wrong base"] = ReleasePull(20, baseRef: "other"),
            ["fork head"] = ReleasePull(20, headRepo: "mallory/widgets"),
            ["deleted fork"] = ReleasePull(20, headRepo: null),
            ["head moved"] = ReleasePull(20, sha: D),
            ["closed"] = ReleasePull(20, "closed", true),
            ["a lander"] = LandPull(11, sha: A),
            ["another head branch"] = anotherHeadBranch,
        };
        foreach (var (name, pr) in rows)
        {
            var world = new ForgeLandWorld();
            DefaultBranch(world);
            world.PullsByCommit(A, pr);

            var (exit, answer) = await world.Land("acquire", A, Token, "--release");

            Assert.True((2, "error", "no_open_pr") == (exit, Verdict(answer), answer["error"]!.GetValue<string>()), name);
            Assert.Contains("release pull request", answer["detail"]!.GetValue<string>(), StringComparison.Ordinal);
            Assert.Empty(world.Reads(OpenFrom));
            Assert.Empty(world.Writes());
        }
    }

    [Fact]
    public async Task WithoutTheFlagAReleasePullRequestIsNotEligible()
    {
        var world = new ForgeLandWorld();
        world.Pulls(A, ReleasePull(20));

        var (exit, answer) = await world.Land("acquire", A, Token);

        Assert.Equal((2, "error", "no_open_pr"), (exit, Verdict(answer), answer["error"]!.GetValue<string>()));
        Assert.Equal($"no open pull request on {Branch} has head {A}", answer["detail"]!.GetValue<string>());
        Assert.Empty(world.Reads(DefaultRead));
        Assert.Empty(world.Writes());
    }

    [Fact]
    public async Task TheDefaultBranchIsReadOnceAndOnlyForAReleaseHeadedAtTheSha()
    {
        var world = new ForgeLandWorld();
        DefaultBranch(world);
        world.Pulls(A, ReleasePull(20), ReleasePull(21));

        await world.Land("acquire", A, Token, "--release");

        Assert.Single(world.Reads(DefaultRead));
    }

    [Fact]
    public async Task ALanderIsHeldOffByTheReleaseWhatEverLandersContainTheTip()
    {
        var world = new ForgeLandWorld(A);
        world.Pulls(B, LandPull(11, sha: B));
        world.Pulls(A, ReleasePull(20), LandPull(11, sha: B), LandPull(13, sha: D)); // both landers contain the tip

        var (exit, answer) = await world.Land("acquire", B, Token);

        Assert.Equal((3, "held_by", A, 20), (exit, Verdict(answer), answer["lock_sha"]!.GetValue<string>(), Pr(answer)));
        Assert.Null(answer["by"]);
        Assert.Empty(Swaps(world));
        Assert.Empty(world.Reads(DefaultRead));
        Assert.DoesNotContain(world.Calls, call => call.Any(part => part.Contains("state=closed", StringComparison.Ordinal)));
    }

    [Fact]
    public async Task TheOnlyLanderContainingTheTipIsNotTheHolder()
    {
        var world = new ForgeLandWorld(A);
        world.Pulls(B, LandPull(11, sha: B));
        world.Pulls(A, ReleasePull(20), LandPull(11, sha: B));

        var (exit, answer) = await world.Land("acquire", B, Token);

        Assert.Equal((3, "held_by", 20), (exit, Verdict(answer), Pr(answer)));
        Assert.Equal(new Dictionary<string, string> { [Ref] = A }, world.Refs.Refs());
    }

    [Theory]
    [InlineData(true, true)]
    [InlineData(true, false)]
    [InlineData(false, false)]
    public async Task AMergedOrClosedReleaseIsTakenOver(bool merged, bool byCommit)
    {
        var world = new ForgeLandWorld(A);
        world.Pulls(B, LandPull(11, sha: B));
        JsonObject[] prs = [ReleasePull(20, "closed", merged), LandPull(13, sha: D)];
        if (byCommit)
        {
            world.PullsByCommit(A, prs);
        }
        else
        {
            world.Pulls(A, prs);
        }

        var (exit, answer) = await world.Land("acquire", B, Token);

        Assert.Equal((0, "acquired", "closed", 11), (exit, Verdict(answer), answer["took_over"]!.GetValue<string>(), Pr(answer)));
        Assert.Equal(new Dictionary<string, string> { [Ref] = B }, world.Refs.Refs());
    }

    [Fact]
    public async Task APublishedReleaseLockIsTakenOverNotMoved()
    {
        // D5: pull request 11 is the only open pull request containing the tip, and the lock was never its own.
        var world = new ForgeLandWorld(A);
        world.Pulls(B, LandPull(11, sha: B));
        world.PullsByCommit(A, ReleasePull(20, "closed", true), LandPull(11, sha: B));

        var (exit, answer) = await world.Land("acquire", B, Token);

        Assert.Equal((0, "acquired", "closed"), (exit, Verdict(answer), answer["took_over"]!.GetValue<string>()));
    }

    [Fact]
    public async Task ALiveReleaseTheCommitLookupLeavesOutStillHoldsAgainstALander()
    {
        var world = new ForgeLandWorld(A); // A is the merge commit of merged lander 9, which the lookup lists; it misses release 20
        world.Pulls(B, LandPull(11, sha: B));
        world.PullsByCommit(A, LandPull(9, "closed", true, sha: D));
        world.Pulls(C, ReleasePull(20));
        world.Closing(20);

        var (exit, answer) = await world.Land("acquire", B, Token);

        Assert.Equal((3, "held_by", 20), (exit, Verdict(answer), Pr(answer)));
        Assert.Empty(Swaps(world));
        Assert.Equal(new Dictionary<string, string> { [Ref] = A }, world.Refs.Refs());
    }

    [Fact]
    public async Task ALanderNeverMovesALockTheReleaseMovedPast()
    {
        // Lock A, release 20 now at C, lander 11 the only open lander containing A: never `moved`, which would let 11 merge
        // without a resync although the branch moved.
        var world = new ForgeLandWorld(A);
        world.Pulls(B, LandPull(11, sha: B));
        world.Pulls(A, ReleasePull(20, sha: C), LandPull(11, sha: B));

        var (exit, answer) = await world.Land("acquire", B, Token);

        Assert.Equal((3, "held_by", A), (exit, Verdict(answer), answer["lock_sha"]!.GetValue<string>()));
        Assert.Empty(Swaps(world));

        var closed = new ForgeLandWorld(A);
        closed.Pulls(B, LandPull(11, sha: B));
        closed.PullsByCommit(A, ReleasePull(20, "closed", true, sha: C), LandPull(11, sha: B));

        var (closedExit, taken) = await closed.Land("acquire", B, Token);

        Assert.Equal((0, "acquired", "closed"), (closedExit, Verdict(taken), taken["took_over"]!.GetValue<string>()));
        Assert.Equal(new Dictionary<string, string> { [Ref] = B }, closed.Refs.Refs());
    }

    [Fact]
    public async Task AReleaseAlonePastItsLockTakesItAgainAsAcquired()
    {
        var world = new ForgeLandWorld(A);
        DefaultBranch(world);
        world.Pulls(B, ReleasePull(20, sha: B));
        world.Pulls(A, ReleasePull(20, sha: B));

        var (exit, answer) = await world.Land("acquire", B, Token, "--release");

        Assert.Equal((0, "acquired", "closed", 20), (exit, Verdict(answer), answer["took_over"]!.GetValue<string>(), Pr(answer)));
        Assert.Equal(new Dictionary<string, string> { [Ref] = B }, world.Refs.Refs());
    }

    [Fact]
    public async Task AReleaseWhoseHeadMovedDoesNotMoveALockALanderContains()
    {
        // The branch advanced from A to B under the release: its lock stays at A until it releases.
        var world = new ForgeLandWorld(A);
        DefaultBranch(world);
        world.Pulls(B, ReleasePull(20, sha: B));
        world.Pulls(A, ReleasePull(20, sha: B), LandPull(13, sha: D));

        var (exit, answer) = await world.Land("acquire", B, Token, "--release");

        Assert.Equal((3, "held_by", A), (exit, Verdict(answer), answer["lock_sha"]!.GetValue<string>()));
        Assert.Empty(Swaps(world));

        var (oldExit, old) = await world.Land("acquire", A, Token, "--release");

        Assert.Equal((2, "error", "no_open_pr"), (oldExit, Verdict(old), old["error"]!.GetValue<string>()));
    }

    [Fact]
    public async Task TheReleaseIsHeldOffByALander()
    {
        var world = new ForgeLandWorld(B);
        DefaultBranch(world);
        world.Pulls(A, ReleasePull(20));
        world.Pulls(B, LandPull(12, sha: B));

        var (exit, answer) = await world.Land("acquire", A, Token, "--release");

        Assert.Equal((3, "held_by", 12), (exit, Verdict(answer), Pr(answer)));
        Assert.Equal(new Dictionary<string, string> { [Ref] = B }, world.Refs.Refs());
    }

    [Fact]
    public async Task TheClosedListingIsReadOnlyAfterTheBranchListingFindsNothingForAnAcquire()
    {
        var found = new ForgeLandWorld(B);
        found.Pulls(A, LandPull(11, sha: A));
        found.Pulls(B, LandPull(12, "closed", true, sha: B));
        await found.Land("acquire", A, Token);
        Assert.Empty(found.Reads(FromBranch));

        var none = new ForgeLandWorld(B);
        none.Pulls(A, LandPull(11, sha: A));
        none.Pulls(B);
        await none.Land("acquire", A, Token);
        Assert.Single(none.Reads(FromBranch));
    }

    [Fact]
    public async Task TheSyncPullRequestAcquiresAFreeLockInThreeCalls()
    {
        var world = SyncWorld(null);

        var (exit, answer) = await world.Land("acquire", A, Token);

        Assert.Equal((0, "acquired", A, 30), (exit, Verdict(answer), answer["lock_sha"]!.GetValue<string>(), Pr(answer)));
        Assert.Equal(new Dictionary<string, string> { [Ref] = A }, world.Refs.Refs());
        Assert.Equal((1, 3), (world.Reads(OpenBased).Count, world.Calls.Count)); // the commit lookup, the open listing, the create

        var (againExit, again) = await world.Land("acquire", A, Token);

        Assert.Equal((0, "already_held", 30), (againExit, Verdict(again), Pr(again)));
    }

    [Fact]
    public async Task ALanderPollBehindTheSyncPullRequestMakesFiveForgeCalls()
    {
        var world = SyncWorld(A);
        var mine = await ForgeMarkers.CommitPullsAsync(world.Forge, Slug, B, Token);

        var outcome = await new ForgeLand(world.Forge, new FakeLandClock()).AcquireOnceAsync(Slug, Branch, B, mine, _ => Task.FromResult(ForgeRefsWorld.Node), null, Token);

        Assert.Equal(("held_by", A, 30), (outcome.Verdict, outcome.LockSha, (int)outcome.Pr!.Value));
        // Eligibility, create, ref read, commit lookup of the lock, open listing.
        Assert.Equal((1, 5), (world.Reads(OpenBased).Count, world.Calls.Count));
    }

    [Fact]
    public async Task ALanderSeesTheSyncPullRequestAsTheHolder()
    {
        var world = SyncWorld(A);
        world.Closing(30, 7);
        world.Claimed(7, Other);

        var (exit, answer) = await world.Land("acquire", B, Token);

        Assert.Equal((3, "held_by", A, 30, Other), (exit, Verdict(answer), answer["lock_sha"]!.GetValue<string>(), Pr(answer), answer["by"]!.GetValue<string>()));
        Assert.Empty(Swaps(world));
        Assert.Equal(new Dictionary<string, string> { [Ref] = A }, world.Refs.Refs());
        Assert.Empty(world.Reads(ClosedBased)); // the open listing answered first
    }

    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public async Task AMergedOrClosedSyncLockIsTakenOver(bool merged)
    {
        var world = SyncWorld(A, SyncPull(30, "closed", merged));

        var (exit, answer) = await world.Land("acquire", B, Token);

        Assert.Equal((0, "acquired", "closed", 11), (exit, Verdict(answer), answer["took_over"]!.GetValue<string>(), Pr(answer)));
        Assert.Equal(new Dictionary<string, string> { [Ref] = B }, world.Refs.Refs());
    }

    [Fact]
    public async Task AnOpenSyncHoldsAlthoughAClosedOneHadTheSameHead()
    {
        var world = SyncWorld(A);
        world.Based(SyncPull(29, "closed"));

        var (exit, answer) = await world.Land("acquire", B, Token);

        Assert.Equal((3, "held_by", 30), (exit, Verdict(answer), Pr(answer)));
        Assert.Empty(Swaps(world));
    }

    [Fact]
    public async Task AForkPullRequestWithThatHeadNeverTakesOrHoldsTheLock()
    {
        var free = SyncWorld(null, SyncPull(30, headRepo: "mallory/widgets"));

        var (exit, answer) = await free.Land("acquire", A, Token);

        Assert.Equal((2, "error", "no_open_pr"), (exit, Verdict(answer), answer["error"]!.GetValue<string>()));
        Assert.Empty(free.Writes());

        var held = SyncWorld(A, SyncPull(30, headRepo: "mallory/widgets"));

        var (takenExit, taken) = await held.Land("acquire", B, Token);

        Assert.Equal((0, "acquired", "closed"), (takenExit, Verdict(taken), taken["took_over"]!.GetValue<string>()));
    }

    [Fact]
    public async Task APullRequestOnAnotherBaseOrAtAnotherHeadIsNotEligible()
    {
        var otherBase = SyncPull(30);
        otherBase["base"]!["ref"] = "other";
        Dictionary<string, JsonObject> rows = new()
        {
            ["another base"] = otherBase,
            ["another head"] = SyncPull(30, sha: C),
            ["closed"] = SyncPull(30, "closed", true),
        };
        foreach (var (name, pr) in rows)
        {
            var world = SyncWorld(null, pr);

            var (exit, answer) = await world.Land("acquire", A, Token);

            Assert.True((2, "error", "no_open_pr") == (exit, Verdict(answer), answer["error"]!.GetValue<string>()), name);
            Assert.Empty(world.Writes());
        }
    }

    [Fact]
    public async Task TheClosedListingIsReadOnlyWhenTheLookupListsNoHeadForAnAcquire()
    {
        var listed = new ForgeLandWorld(B);
        listed.Pulls(A, LandPull(11, sha: A));
        listed.PullsByCommit(B, LandPull(12, "closed", true, sha: B));
        await listed.Land("acquire", A, Token);
        Assert.Equal((1, 0), (listed.Reads(OpenBased).Count, listed.Reads(ClosedBased).Count)); // a closed head still leaves the open listing to read

        var squashed = new ForgeLandWorld(B); // squash-merged: the lookup lists nothing
        squashed.Pulls(A, LandPull(11, sha: A));
        squashed.Pulls(B, LandPull(12, "closed", true, sha: B));
        var (exit, answer) = await squashed.Land("acquire", A, Token);
        Assert.Equal((0, "acquired", "closed"), (exit, Verdict(answer), answer["took_over"]!.GetValue<string>()));
        Assert.Equal((1, 1, 0), (squashed.Reads(OpenBased).Count, squashed.Reads(ClosedBased).Count, squashed.Reads(FromBranch).Count));
    }

    [Fact]
    public async Task AReleaseIsUnaffectedByTheSyncFallback()
    {
        // A release head is the integration tip, outside the default branch: the lookup lists it.
        var world = new ForgeLandWorld();
        DefaultBranch(world);
        world.Pulls(A, ReleasePull(20));

        var (exit, answer) = await world.Land("acquire", A, Token, "--release");

        Assert.Equal((0, "acquired", 20), (exit, Verdict(answer), Pr(answer)));
        world.Pulls(B, LandPull(11, sha: B));

        var (landerExit, lander) = await world.Land("acquire", B, Token);

        Assert.Equal((3, "held_by", 20), (landerExit, Verdict(lander), Pr(lander)));
        Assert.Empty(world.Reads(OpenBased));
    }
}
