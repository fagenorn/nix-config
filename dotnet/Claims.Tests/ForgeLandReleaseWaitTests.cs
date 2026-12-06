using global::System.Text.Json.Nodes;
using Xunit;
using static AgentTools.Claims.Tests.ForgeLandWaitTests;
using static AgentTools.Claims.Tests.ForgeLandWorld;

namespace AgentTools.Claims.Tests;

/// <summary>forge-claim <c>land acquire --release --wait</c> (ADR-claims-009, D5, D6, issue 901): a release pull request waits for
/// the lock of its head branch, follows its own head with <c>--follow-head</c> and releases its own lock when its head moved. Ports
/// the ReleaseWaitTest cases and the wait cases of SyncHolderTest of the removed Python test_forge_land_lock, on a <see cref="FakeLandClock"/>.
/// Release pull request 20 is at A; lander 12 holds the lock at B.</summary>
public sealed class ForgeLandReleaseWaitTests
{
    private static readonly string E = new('e', 40);

    private static string Verdict(JsonObject answer) => answer["verdict"]!.GetValue<string>();

    private static int CasCalls(ForgeLandWorld world) => Swaps(world).Count;

    /// <summary>The Python <c>release_wait</c>: release 20 at A waits with <c>--sha A --release --follow-head</c>; the clock's hook changes the forge.</summary>
    private static async Task<(ForgeLandWorld World, FakeLandClock Clock, int Exit, JsonObject Out)> ReleaseWait(string? lockSha, Action<ForgeLandWorld, double>? forge = null)
    {
        var world = new ForgeLandWorld(lockSha);
        world.Refs.Scripted.Respond(DefaultRead, stdout: Default + "\n");
        world.Pulls(A, ReleasePull(20));
        world.Pulls(B, LandPull(12, sha: B));
        var clock = new FakeLandClock(elapsed => forge?.Invoke(world, elapsed));
        var (exit, answer) = await Wait(world.Refs, clock, null, "--release", "--follow-head");
        return (world, clock, exit, answer);
    }

    [Fact]
    public async Task AWaitingReleaseFollowsItsHeadPastTwoLanders()
    {
        // Issue 901: lander 12 holds the lock and merges (head A to C), lander 13 takes the lock and merges (head C to E); the
        // release acquires at E, the head it never named.
        var (world, _, exit, answer) = await ReleaseWait(B, (world, elapsed) =>
        {
            if (elapsed == 120)
            {
                world.Pulls(B, LandPull(12, "closed", true, sha: B));
                world.Pulls(C, ReleasePull(20, sha: C));
                world.Pulls(D, LandPull(13, sha: D));
                world.Refs.Set(Ref, D);
            }

            if (elapsed == 240)
            {
                world.Pulls(D, LandPull(13, "closed", true, sha: D));
                world.Pulls(E, ReleasePull(20, sha: E));
                world.Refs.Set(Ref, null);
            }
        });

        Assert.Equal((0, "acquired", A, E, true), (exit, Verdict(answer), answer["sha"]!.GetValue<string>(), answer["lock_sha"]!.GetValue<string>(), answer["head_moved"]!.GetValue<bool>()));
        Assert.Equal((20, null, 240), (answer["pr"]!.GetValue<int>(), answer["took_over"]?.GetValue<string>(), answer["waited_s"]!.GetValue<int>()));
        Assert.Equal(new Dictionary<string, string> { [Ref] = E }, world.Refs.Refs());
        Assert.Empty(Swaps(world));
        // The open listing replaces the commit lookup of --sha, and the default branch is read once.
        Assert.Equal((3, 1), (world.Reads(OpenFrom).Count, world.Reads(DefaultRead).Count));
        Assert.DoesNotContain(world.Calls, call => call.Count > 1 && call[1].Contains($"commits/{A}/pulls", StringComparison.Ordinal));
    }

    [Fact]
    public async Task AWaitingReleaseWhoseHeadStayedAnswersHeadMovedFalse()
    {
        var (world, _, exit, answer) = await ReleaseWait(B, (world, elapsed) =>
        {
            if (elapsed == 240)
            {
                world.Refs.Set(Ref, null);
            }
        });

        Assert.Equal((0, "acquired", 20, 240), (exit, Verdict(answer), answer["pr"]!.GetValue<int>(), answer["waited_s"]!.GetValue<int>()));
        Assert.Equal((A, A, false), (answer["sha"]!.GetValue<string>(), answer["lock_sha"]!.GetValue<string>(), answer["head_moved"]!.GetValue<bool>()));
        Assert.Single(world.Reads(DefaultRead));
    }

    [Fact]
    public async Task AWaitingReleaseWithoutFollowHeadStopsWhenItsHeadMoved()
    {
        // A resumed release is bound to its commit: its wait must not take the lock at another head (issue 901 review).
        var world = new ForgeLandWorld(B);
        world.Refs.Scripted.Respond(DefaultRead, stdout: Default + "\n");
        world.Pulls(A, ReleasePull(20));
        world.Pulls(B, LandPull(12, sha: B));
        var clock = new FakeLandClock(_ =>
        {
            world.Pulls(A);
            world.Pulls(C, ReleasePull(20, sha: C));
            world.Refs.Set(Ref, null);
        });

        var (exit, answer) = await Wait(world.Refs, clock, null, "--release");

        Assert.Equal((2, "error", "no_open_pr"), (exit, Verdict(answer), answer["error"]!.GetValue<string>()));
        Assert.Equal($"no open release pull request from {Branch} has head {A}", answer["detail"]!.GetValue<string>());
        Assert.False(answer.ContainsKey("head_moved"));
        Assert.Empty(world.Writes()); // nothing is written behind lander 12, and nothing after the move
        Assert.Empty(world.Reads(OpenFrom));
        Assert.Empty(world.Refs.Refs());
        Assert.Equal([ForgeLand.Poll], clock.Slept);
    }

    [Fact]
    public async Task AWaitingReleaseBehindALanderReadsTheDefaultBranchOnceAndHasNoHeadMoved()
    {
        var world = new ForgeLandWorld(B);
        world.Refs.Scripted.Respond(DefaultRead, stdout: Default + "\n");
        world.Pulls(A, ReleasePull(20));
        world.Pulls(B, LandPull(12, sha: B));

        var (exit, answer) = await Wait(world.Refs, new FakeLandClock(elapsed =>
        {
            if (elapsed == 240)
            {
                world.Refs.Set(Ref, null);
            }
        }), null, "--release");

        Assert.Equal((0, "acquired", 20, 240), (exit, Verdict(answer), answer["pr"]!.GetValue<int>(), answer["waited_s"]!.GetValue<int>()));
        Assert.False(answer.ContainsKey("head_moved"));
        Assert.Single(world.Reads(DefaultRead));
        Assert.Empty(world.Reads(OpenFrom));
    }

    [Fact]
    public async Task AReleasePullRequestClosedWhileWaitingStopsWithNoOpenPr()
    {
        foreach (var closed in new[] { ReleasePull(20, "closed"), ReleasePull(20, "closed", true, sha: C) })
        {
            var (world, clock, exit, answer) = await ReleaseWait(B, (world, _) => world.Pulls(closed["head"]!["sha"]!.GetValue<string>(), closed));

            Assert.Equal((2, "error", "no_open_pr"), (exit, Verdict(answer), answer["error"]!.GetValue<string>()));
            Assert.Equal($"no open release pull request from {Branch} into the default branch", answer["detail"]!.GetValue<string>());
            Assert.False(answer.ContainsKey("head_moved"));
            Assert.Empty(Swaps(world));
            Assert.Equal(new Dictionary<string, string> { [Ref] = B }, world.Refs.Refs());
            Assert.Equal([ForgeLand.Poll], clock.Slept);
        }
    }

    [Fact]
    public async Task AWaitingReleaseReleasesItsOwnLockAtTheHeadItStartedFromAndAcquiresAtTheHead()
    {
        // D5: the lock is the release's own, at A, and lander 13 contains A, so the lock reads held. The wait deletes it as
        // `release --sha A` would and acquires at the head, C: `acquired`, never `moved`.
        var world = new ForgeLandWorld(A);
        world.Refs.Scripted.Respond(DefaultRead, stdout: Default + "\n");
        world.Pulls(C, ReleasePull(20, sha: C));
        world.Pulls(A, ReleasePull(20, sha: C), LandPull(13, sha: D));
        var clock = new FakeLandClock();

        var (exit, answer) = await Wait(world.Refs, clock, null, "--release", "--follow-head");

        Assert.Equal((0, "acquired", C, true, null), (exit, Verdict(answer), answer["lock_sha"]!.GetValue<string>(), answer["head_moved"]!.GetValue<bool>(), answer["took_over"]?.GetValue<string>()));
        Assert.Equal((1, 0), (CasCalls(world), clock.Slept.Count));
        Assert.Equal(new Dictionary<string, string> { [Ref] = C }, world.Refs.Refs());
    }

    [Fact]
    public async Task ALockAtTheStartingShaThatAnotherOpenPullRequestHeadsIsLeftAlone()
    {
        // Lander 14 has its head at --sha, so the lock is its own: the following release never deletes it and waits, here until
        // its own idle watch passes. Sync 30 is headed at --sha too, and only the open listing shows it (issue 905).
        foreach (var other in new[] { LandPull(14, sha: A), null })
        {
            var world = new ForgeLandWorld(A);
            world.Refs.Scripted.Respond(DefaultRead, stdout: Default + "\n");
            world.Pulls(C, ReleasePull(20, sha: C));
            world.Pulls(A, other is null ? [ReleasePull(20, sha: C)] : [ReleasePull(20, sha: C), other]);
            if (other is null)
            {
                world.Based(SyncPull(30));
            }

            var (exit, answer) = await Wait(world.Refs, new FakeLandClock(), null, "--release", "--follow-head");

            Assert.Equal((0, "acquired", "idle", 2760), (exit, Verdict(answer), answer["took_over"]!.GetValue<string>(), answer["waited_s"]!.GetValue<int>()));
            Assert.Equal(1, CasCalls(world)); // the idle takeover only, never a delete
        }
    }

    [Fact]
    public async Task AReleaseThatGivesUpItsOwnLockRetakesItAheadOfAnyWaiter()
    {
        // Issue 1001, ADR-claims-009: the attempt after the D5 delete is not queued, so the lock is never left free for the
        // lander registered ahead of the release.
        var world = new ForgeLandWorld(A);
        world.Refs.Scripted.Respond(DefaultRead, stdout: Default + "\n");
        world.Pulls(C, ReleasePull(20, sha: C));
        world.Pulls(A, ReleasePull(20, sha: C), LandPull(13, sha: D));
        world.Pulls(D, LandPull(13, sha: D));
        var waiter = $"refs/agent-locks/land-wait/main/{1793959200 - 100}-13-1793959200";
        world.Refs.Set(waiter, D); // lander 13 waits, ahead of the release
        world.Refs.Scripted.Respond(ForgeClaimWorld.Now, stdout: $"HTTP/2.0 200 OK\r\nDate: {DateTimeOffset.FromUnixTimeSeconds(1793959200):R}\r\n\r\n{{}}");
        world.Refs.Scripted.Respond(["api", $"repos/{Slug}/pulls/13"], stdout: new JsonObject { ["number"] = 13, ["state"] = "open" }.ToJsonString()); // the queue reads: 13 is live and ahead

        var (exit, answer) = await Wait(world.Refs, new FakeLandClock(), null, "--release", "--follow-head");

        Assert.Equal((0, "acquired", C, 0), (exit, Verdict(answer), answer["lock_sha"]!.GetValue<string>(), answer["waited_s"]!.GetValue<int>()));
        Assert.Equal(new Dictionary<string, string> { [Ref] = C, [waiter] = D }, world.Refs.Refs());
    }

    [Fact]
    public async Task AWaitingReleaseNeverDeletesALockAtAnotherSha()
    {
        // The lock of live lander 12 is not at --sha: the moved release only waits behind it.
        var (world, _, exit, answer) = await ReleaseWait(B, (world, elapsed) =>
        {
            if (elapsed == 120)
            {
                world.Pulls(C, ReleasePull(20, sha: C));
            }
        });

        Assert.Equal((0, "acquired", "idle", C, true), (exit, Verdict(answer), answer["took_over"]!.GetValue<string>(), answer["lock_sha"]!.GetValue<string>(), answer["head_moved"]!.GetValue<bool>()));
        Assert.Equal((2760, 1), (answer["waited_s"]!.GetValue<int>(), CasCalls(world)));
        Assert.Equal(new Dictionary<string, string> { [Ref] = C }, world.Refs.Refs());
    }

    [Fact]
    public async Task ADeleteThatWasNotAppliedWithTheLockUnchangedRaisesItsFailure()
    {
        var world = new ForgeLandWorld(A);
        world.Refs.Scripted.Respond(DefaultRead, stdout: Default + "\n");
        world.Pulls(C, ReleasePull(20, sha: C));
        world.Pulls(A, ReleasePull(20, sha: C), LandPull(13, sha: D));
        var failing = new Around(world.Refs, async (argv, next) =>
            IsSwap(argv) ? new AgentTools.System.ProcessResult(1, "", "gh: boom", false) : await next());

        var clock = new FakeLandClock();

        var (exit, answer) = await Wait(failing, clock, null, "--release", "--follow-head");

        // A failed poll is skipped (D8): the lock is still at A each time, so the third poll raises, after two sleeps; a failed
        // poll never counts as a good one that resets the count.
        Assert.Equal((1, "error", "gh_failed"), (exit, Verdict(answer), answer["error"]!.GetValue<string>()));
        Assert.Equal(2, clock.Slept.Count);
        Assert.Equal(new Dictionary<string, string> { [Ref] = A }, world.Refs.Refs());
    }

    [Fact]
    public async Task ALostRaceAfterTheOwnLockDeleteWaitsBehindTheWinner()
    {
        // Release-then-acquire is not atomic: lander 13 takes the freed lock and the release waits behind it like any waiter.
        var world = new ForgeLandWorld(A);
        world.Refs.Scripted.Respond(DefaultRead, stdout: Default + "\n");
        world.Pulls(C, ReleasePull(20, sha: C));
        world.Pulls(A, ReleasePull(20, sha: C), LandPull(13, sha: D));
        world.Pulls(D, LandPull(13, sha: D));
        var racing = new Around(world.Refs, async (argv, next) =>
        {
            var reply = await next();
            if (IsSwap(argv))
            {
                world.Refs.Set(Ref, D);
            }

            return reply;
        });
        var clock = new FakeLandClock(elapsed =>
        {
            if (elapsed == 120)
            {
                world.Refs.Set(Ref, null);
            }
        });

        var (exit, answer) = await Wait(racing, clock, null, "--release", "--follow-head");

        Assert.Equal((0, "acquired", C, 120), (exit, Verdict(answer), answer["lock_sha"]!.GetValue<string>(), answer["waited_s"]!.GetValue<int>()));
        Assert.Equal(1, CasCalls(world));
    }

    [Fact]
    public async Task ALanderWaitHasNoHeadMovedMemberAndReadsNoOpenListing()
    {
        var world = Prepare(null);

        var (exit, answer) = await Wait(world.Refs, new FakeLandClock());

        Assert.Equal((0, "acquired"), (exit, Verdict(answer)));
        Assert.False(answer.ContainsKey("head_moved"));
        Assert.Empty(world.Reads(OpenFrom));
    }

    [Fact]
    public async Task TheSyncPullRequestWaitsAsALanderDoes()
    {
        var sync = new ForgeLandWorld(B);
        sync.PullsByCommit(A, ReleasePull(9, "closed", true, sha: D));
        sync.Pulls(B, LandPull(11, sha: B));
        sync.Based(SyncPull(30));

        var (exit, answer) = await Wait(sync.Refs, new FakeLandClock(elapsed =>
        {
            if (elapsed == 240)
            {
                sync.Refs.Set(Ref, null);
            }
        }));

        Assert.Equal((0, "acquired", 30, 240), (exit, Verdict(answer), answer["pr"]!.GetValue<int>(), answer["waited_s"]!.GetValue<int>()));
        Assert.False(answer.ContainsKey("head_moved"));
    }
}
