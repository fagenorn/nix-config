using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using Xunit;
using static AgentTools.Claims.Tests.ForgeClaimTakeoverWorld;
using static AgentTools.Claims.Tests.ForgeClaimWorld;

namespace AgentTools.Claims.Tests;

/// <summary><c>OldShapeTakeoverTest</c>, <c>WorktreeHolderTest</c> and <c>RenewalDuringReadTest</c> of the removed Python test_claim_takeover_old_shape,
/// through the whole command over the production <see cref="ClaimHost"/> (<see cref="ForgeClaimTakeoverWorld"/>): a claim written before
/// processes were recorded (a session, no pid) is read the old way, stale for a day and its worktree held by no other session. Its ports,
/// one per Python test: <c>test_a_stale_claim_with_no_process_and_no_live_holder_is_taken_over_at_once</c>,
/// <c>test_a_claim_with_no_process_keeps_the_day_unless_it_is_stale_and_unheld</c>,
/// <c>test_status_reports_such_a_claim_takeover_eligible_only_when_stale</c>, <c>test_a_claim_from_another_host_is_never_read_gone_by_this_rule</c>,
/// <c>test_a_session_renamed_by_clear_that_runs_in_the_claimed_worktree_keeps_the_claim</c>,
/// <c>test_a_running_session_elsewhere_does_not_hold_the_claimed_worktree</c>, <c>test_a_dead_session_that_ran_in_the_claimed_worktree_does_not_hold_it</c>,
/// <c>test_the_callers_own_session_in_the_claimed_worktree_does_not_hold_it</c>, <c>test_a_registry_that_cannot_be_read_whole_keeps_the_claim</c>
/// and <c>test_a_claim_renewed_during_the_activity_read_is_not_taken_over</c>. The liveness is scripted here, so the registry's side of the worktree
/// rows arrives as the answer it gives: a session running in the worktree or under it holds it (the Python's two rows are
/// SessionRegistryTests.ARunningSessionOfAnotherCallerHoldsItsWorktree, and its sibling directory sharing the worktree's name as a prefix is
/// SessionRegistryTests.ASessionInASiblingDirectorySharingTheWorktreesPrefixDoesNotHoldIt), a dead session does not (AProvablyDeadSessionDoesNotHoldItsWorktree) and an
/// unreadable registry holds every worktree (AnUnreadableRegistryHoldsEveryWorktree). The Python's second activity read is the second listing of the
/// branch's pull requests here, the one that follows its push read.</summary>
public sealed class ForgeClaimOldShapeTakeoverTests
{
    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private static KeyValuePair<string, string> F(string key, string value) => KeyValuePair.Create(key, value);

    private static JsonObject Stamped(int id, string body, string at = ForgeMarkersWorld.T0) => ForgeMarkersWorld.Comment(id, body, at);

    private static string OldShape(string holder) => ClaimBody(holder, F("branch", Branch), F("session", Dead), F("sprint", Sprint));

    private static readonly IReadOnlyList<string> HolderGoneEnd = Post(EndBody(5, "holder-gone", F("successor", TakerSession), F("sprint", Sprint)));

    // A stale claim of the dead session with no process, whose session the registry shows gone.
    private static ForgeClaimTakeoverWorld World(string? body = null, string at = StaleOnly, SessionReading reading = SessionReading.Gone)
    {
        var world = new ForgeClaimTakeoverWorld(Stamped(5, body ?? OldShape(DeadHolder), at));
        world.StatusReady();
        world.Liveness.Read(Dead, reading);
        return world;
    }

    private static bool TakenOver(int exit, JsonObject line) => (exit, (string?)line["verdict"]) == (0, "acquired") && line["takeover"] is not null;

    [Fact]
    public async Task AStaleClaimWithNoProcessAndNoLiveHolderIsTakenOverAtOnce()
    {
        var world = World();

        var (exit, line) = await world.AcquireAsync(Token);

        Assert.True(TakenOver(exit, line), line.ToJsonString());
        Assert.Equal(5, (int?)line["takeover"]!["claim"]);
        Assert.Equal(
            [
                HolderGoneEnd,
                Patch(5, ClaimBody(DeadHolder, F("branch", Branch), F("session", Dead), F("sprint", Sprint), F("released", "holder-gone"))),
            ],
            world.Gh.Mutations().Take(2));
    }

    [Theory]
    [InlineData("not stale")]
    [InlineData("a live session holds it")]
    public async Task AClaimWithNoProcessKeepsTheDayUnlessItIsStaleAndUnheld(string label)
    {
        var world = label == "not stale" ? World(at: ForgeMarkersWorld.T0) : World(reading: SessionReading.Running);

        var (exit, line) = await world.AcquireAsync(Token);

        Assert.False(TakenOver(exit, line), line.ToJsonString());
        Assert.Equal((3, "held_by"), (exit, (string?)line["verdict"]));
        Assert.DoesNotContain(HolderGoneEnd, world.Gh.Mutations());
    }

    [Fact]
    public async Task StatusReportsSuchAClaimTakeoverEligibleOnlyWhenStale()
    {
        var (staleExit, stale) = await World().StatusAsync(Token);
        var (freshExit, fresh) = await World(at: ForgeMarkersWorld.T0).StatusAsync(Token);

        Assert.Equal(((0, "takeover-eligible"), (0, "held_by")), ((staleExit, (string?)stale["verdict"]), (freshExit, (string?)fresh["verdict"])));
    }

    [Theory]
    [InlineData("old shape")]
    [InlineData("batch")]
    [InlineData("session")]
    public async Task AClaimFromAnotherHostIsNeverReadGoneByThisRule(string label)
    {
        var elsewhere = $"not-{ThisHost}";
        var body = label switch
        {
            "old shape" => OldShape($"{elsewhere}/session-dead"),
            "batch" => ClaimBody($"{elsewhere}/batch-7", F("branch", Branch), F("sprint", Sprint), F("pid", "2165"), F("pstart", "976")),
            _ => ClaimBody($"{elsewhere}/session-dead", F("branch", Branch), F("session", Dead), F("sprint", Sprint), F("pid", "2165"), F("pstart", "976")),
        };
        var world = World(body);
        world.Liveness.ReadPid(2165, SessionReading.Gone);

        var (exit, line) = await world.AcquireAsync(Token);

        Assert.False(TakenOver(exit, line), line.ToJsonString());
        Assert.Equal((3, "held_by"), (exit, (string?)line["verdict"]));
        Assert.DoesNotContain(HolderGoneEnd, world.Gh.Mutations());
        Assert.Equal(0, world.Liveness.Reads); // the host is judged before any registry reading
    }

    [Fact]
    public async Task ASessionRenamedByClearThatRunsInTheClaimedWorktreeKeepsTheClaim()
    {
        var world = World();
        world.Liveness.Hold(Worktree); // the session runs in the worktree, or in a directory under it, under a new id

        var (exit, line) = await world.AcquireAsync(Token);

        Assert.False(TakenOver(exit, line), line.ToJsonString());
        Assert.Equal((3, "held_by"), (exit, (string?)line["verdict"]));
        Assert.Empty(world.Gh.Mutations());
    }

    [Fact]
    public async Task ARunningSessionElsewhereDoesNotHoldTheClaimedWorktree()
    {
        var world = World();
        world.Liveness.Hold(Worktree + "-other");

        var (exit, line) = await world.AcquireAsync(Token);

        Assert.True(TakenOver(exit, line), line.ToJsonString());
    }

    [Fact]
    public async Task ADeadSessionThatRanInTheClaimedWorktreeDoesNotHoldIt()
    {
        var world = World(); // the registry names no running session there

        var (exit, line) = await world.AcquireAsync(Token);

        Assert.True(TakenOver(exit, line), line.ToJsonString());
    }

    [Fact]
    public async Task TheCallersOwnSessionInTheClaimedWorktreeDoesNotHoldIt()
    {
        var world = World();
        world.Liveness.Hold(Worktree, TakerSession);

        var (exit, line) = await world.AcquireAsync(Token);

        Assert.True(TakenOver(exit, line), line.ToJsonString());
    }

    [Fact]
    public async Task ARegistryThatCannotBeReadWholeKeepsTheClaim()
    {
        var world = World(reading: SessionReading.Unreadable);
        world.Liveness.Hold(Worktree); // an unreadable registry holds every worktree

        var (exit, line) = await world.AcquireAsync(Token);

        Assert.False(TakenOver(exit, line), line.ToJsonString());
        Assert.Empty(world.Gh.Mutations());
    }

    [Theory]
    [InlineData("another holder")]
    [InlineData("the same holder")]
    public async Task AClaimRenewedDuringTheActivityReadIsNotTakenOver(string label)
    {
        var sameHolder = label == "the same holder";
        var body = sameHolder ? ClaimBody(Taker, F("branch", Branch), F("session", Dead), F("sprint", Sprint)) : OldShape(DeadHolder);
        var world = World(body);
        // The claim is renewed as the second read of the branch's activity ends: its edit stamps the server's now.
        world.Gh.After(argv => argv.SequenceEqual(Prs), 2, () => world.RewriteAsync(5, body, Token));

        var (exit, line) = await world.AcquireAsync(Token, holder: sameHolder ? Taker : $"{ThisHost}/batch-8");

        Assert.False(TakenOver(exit, line), line.ToJsonString());
        Assert.DoesNotContain(world.Gh.Mutations(), argv => argv is ["api", "-X", _, var path, ..] && path.Contains("/comments", StringComparison.Ordinal)); // no post, edit or delete of a comment
        Assert.Equal(2, world.Gh.Calls.Count(argv => argv.SequenceEqual(Prs))); // the renewal landed during the read, not after the takeover
    }
}
