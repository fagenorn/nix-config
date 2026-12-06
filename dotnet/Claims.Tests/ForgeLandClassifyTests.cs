using global::System.Numerics;
using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using Xunit;
using static AgentTools.Claims.Tests.ForgeLandWorld;

namespace AgentTools.Claims.Tests;

/// <summary>The classification of a lock against its pull requests: <c>classify</c>, <c>_kind</c> and <c>_on_branch</c> of
/// the removed Python forge_land_lock, as the HeadClassificationTest and ReleaseHolderTest tests of
/// the removed Python test_forge_land_lock pin them (the rows of the tables are theirs). A lander's <c>acquire</c> is a later slice:
/// the answers here are read through <c>status</c>, which classifies with no pull request of its own.</summary>
public sealed class ForgeLandClassifyTests
{
    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private static Pull Open(int number, string sha = "") => new(number, "open", false, Branch, $"issue-{number}-x", sha.Length == 0 ? A : sha);

    private static Pull Closed(int number, string sha) => new(number, "closed", true, Branch, $"issue-{number}-x", sha);

    private static Pull Release(string state = "open", string? sha = null, bool same = true) =>
        new(20, state, state == "closed", Default, Branch, sha ?? A, same);

    private static (string, BigInteger?) Row(string kind, int? pr) => (kind, pr is { } number ? number : null);

    [Fact]
    public void TheClassifyTableMatchesThePython()
    {
        (string Lock, Pull[] Theirs, int[] Mine, string Kind, int? Pr)[] rows =
        [
            (B, [Open(11, B)], [13], "held", 11),
            (B, [Open(11, B), Open(13)], [13], "held", 11),
            (B, [Open(11)], [11], "move", 11),
            (B, [Open(11), Open(13, D)], [11], "held", 11),
            (B, [Open(11, B)], [11], "move", 11),
            (B, [Closed(12, B), Open(14, D)], [], "closed", 12),
            (B, [Closed(12, D), Closed(14, D)], [], "closed", 14),
            (B, [Open(12, D)], [], "held", 12),
            (B, [], [], "held", null),
        ];
        foreach (var (lockSha, theirs, mine, kind, pr) in rows)
        {
            Assert.Equal(Row(kind, pr), ForgeLand.Classify(lockSha, theirs, [.. mine.Select(number => (BigInteger)number)]));
        }
    }

    [Fact]
    public void ALockContainedInAPullRequestHeadedByTheBranchNeverMoves()
    {
        (Pull[] Theirs, int[] Mine, string Kind, int Pr)[] rows =
        [
            ([Release(), Open(11, B)], [11], "held", 20),
            ([Release("closed"), Open(11, B)], [11], "closed", 20),
            ([Release("closed"), Open(11, B)], [], "closed", 20),
            ([Release("closed", same: false), Open(11, B)], [11], "move", 11),
            ([Open(11, B)], [11], "move", 11),
            ([Release(sha: C), Open(11, B)], [11], "held", 11),
            ([Release("closed", C), Open(11, B)], [11], "closed", 20),
            ([Release(sha: C)], [20], "closed", 20),
        ];
        foreach (var (theirs, mine, kind, pr) in rows)
        {
            Assert.Equal(Row(kind, pr), ForgeLand.Kind(A, theirs, [.. mine.Select(number => (BigInteger)number)], Branch));
        }
    }

    [Fact]
    public async Task AStackedBranchCannotMoveTheHoldersLockAndIsStillHeld()
    {
        var world = new ForgeLandWorld(B); // the head of host 1's open pull request 11
        world.Pulls(A, LandPull(13, sha: A)); // host 2's pull request 13 is branched from 11, so it contains B
        world.Pulls(B, LandPull(11, sha: B), LandPull(13, sha: A));

        var (exit, answer) = await world.Land("status", A, Token);

        Assert.Equal((0, "held_by", B, 11), (exit, answer["verdict"]!.GetValue<string>(), answer["lock_sha"]!.GetValue<string>(), answer["pr"]!.GetValue<int>()));
        Assert.Empty(world.Writes());
    }

    [Fact]
    public async Task AMergedHeadSyncedIntoOpenPullRequestsIsStale()
    {
        var world = new ForgeLandWorld(B);
        world.Pulls(B, LandPull(12, "closed", true, sha: B), LandPull(14, sha: D));

        var (exit, answer) = await world.Land("status", A, Token);

        Assert.Equal((0, "stale", 12), (exit, answer["verdict"]!.GetValue<string>(), answer["pr"]!.GetValue<int>()));
    }

    [Fact]
    public async Task AHolderPastItsLockIsStillHeld()
    {
        var world = new ForgeLandWorld(B); // pull request 12's head moved to D; its lock has not moved yet
        world.Pulls(B, LandPull(12, sha: D));

        var (exit, answer) = await world.Land("status", A, Token);

        Assert.Equal((0, "held_by", 12), (exit, answer["verdict"]!.GetValue<string>(), answer["pr"]!.GetValue<int>()));
    }

    [Fact]
    public async Task ALiveReleaseTheCommitLookupLeavesOutStillHolds()
    {
        var world = new ForgeLandWorld(A); // A is the merge commit of merged lander 9, which the lookup lists; it misses release 20
        world.PullsByCommit(A, LandPull(9, "closed", true, sha: D));
        world.Pulls(B, LandPull(11, sha: B));
        world.Pulls(C, ReleasePull(20));
        world.Closing(20);

        var (exit, answer) = await world.Land("status", B, Token);

        Assert.Equal((0, "held_by", 20), (exit, answer["verdict"]!.GetValue<string>(), answer["pr"]!.GetValue<int>()));
    }

    [Fact]
    public async Task ALanderSeesTheReleaseAsTheHolderWhatEverLandersContainTheTip()
    {
        var world = new ForgeLandWorld(A);
        world.Pulls(B, LandPull(11, sha: B));
        world.Pulls(A, ReleasePull(20), LandPull(11, sha: B), LandPull(13, sha: D)); // both landers contain the tip

        var (exit, answer) = await world.Land("status", B, Token);

        Assert.Equal((0, "held_by", 20), (exit, answer["verdict"]!.GetValue<string>(), answer["pr"]!.GetValue<int>()));
        Assert.Empty(world.Reads(DefaultRead));
        Assert.DoesNotContain(world.Calls, call => call.Any(part => part.Contains("state=closed", StringComparison.Ordinal)));
    }

    [Fact]
    public async Task TheOnlyLanderContainingTheTipIsNotTheHolder()
    {
        var world = new ForgeLandWorld(A);
        world.Pulls(B, LandPull(11, sha: B));
        world.Pulls(A, ReleasePull(20), LandPull(11, sha: B));

        var (_, answer) = await world.Land("status", B, Token);

        Assert.Equal(20, answer["pr"]!.GetValue<int>());
    }

    [Fact]
    public async Task AForkBranchOfTheSameNameNeverHolds()
    {
        var world = new ForgeLandWorld(A);
        world.Pulls(B, LandPull(11, sha: B));
        world.Pulls(A, ReleasePull(20, headRepo: "mallory/widgets"));

        var (exit, answer) = await world.Land("status", B, Token);

        Assert.Equal((0, "held_by"), (exit, answer["verdict"]!.GetValue<string>()));
        Assert.Null(answer["pr"]);
    }

    [Theory]
    [InlineData(true, true)]
    [InlineData(true, false)]
    [InlineData(false, false)]
    public async Task AMergedOrClosedReleaseIsStale(bool merged, bool byCommit)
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

        var (exit, answer) = await world.Land("status", B, Token);

        Assert.Equal((0, "stale", 20), (exit, answer["verdict"]!.GetValue<string>(), answer["pr"]!.GetValue<int>()));
    }

    [Fact]
    public async Task TheClosedListingIsReadOnlyAfterTheBranchListingFindsNothing()
    {
        var found = new ForgeLandWorld(B);
        found.Pulls(B, LandPull(12, "closed", true, sha: B));
        await found.Land("status", A, Token);
        Assert.Empty(found.Reads(FromBranch));

        var none = new ForgeLandWorld(B);
        none.Pulls(B);
        await none.Land("status", A, Token);
        Assert.Single(none.Reads(FromBranch));
    }

    [Fact]
    public async Task TheListingsAreReadOnlyWhenTheLookupListsNoOpenHead()
    {
        var listed = new ForgeLandWorld(B);
        listed.PullsByCommit(B, LandPull(12, "closed", true, sha: B));
        await listed.Land("status", A, Token);
        Assert.Equal((1, 0, 0), (listed.Reads(OpenBased).Count, listed.Reads(ClosedBased).Count, listed.Reads(FromBranch).Count)); // a closed head still leaves the open listing to read

        var squashed = new ForgeLandWorld(B); // squash-merged: the lookup lists nothing
        squashed.Pulls(B, LandPull(12, "closed", true, sha: B));
        var (_, answer) = await squashed.Land("status", A, Token);
        Assert.Equal("stale", answer["verdict"]!.GetValue<string>());
        Assert.Equal((1, 1, 0), (squashed.Reads(OpenBased).Count, squashed.Reads(ClosedBased).Count, squashed.Reads(FromBranch).Count));
    }
}
