using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using Xunit;
using static AgentTools.Claims.Tests.ForgeClaimTakeoverWorld;
using static AgentTools.Claims.Tests.ForgeClaimWorld;

namespace AgentTools.Claims.Tests;

/// <summary><c>BatchClaimTest</c> and <c>ClaimShapeTest</c> of the removed Python test_claim_takeover_old_shape, through the whole command over the
/// production <see cref="ClaimHost"/> (<see cref="ForgeClaimTakeoverWorld"/>): a batch's holder is its runner process, and only a
/// batch may lack a session. Its ports, one per Python test: <c>test_a_batch_claim_whose_runner_process_is_gone_is_taken_over_at_once</c>,
/// <c>test_a_batch_claim_whose_runner_lives_is_not_taken_over</c>, <c>test_a_batch_claim_records_the_runner_process_at_acquire</c>,
/// <c>test_a_batch_claim_records_the_runner_process_at_renew</c>, <c>test_the_runner_alone_decides_whatever_the_callers_session_does</c>,
/// <c>test_a_caller_with_no_identifiable_runner_records_no_process_of_its_own</c>, <c>test_a_session_claim_never_records_a_runner_process</c>
/// and <c>test_a_marker_outside_the_two_shapes_is_never_taken_over</c>. The liveness is scripted here, so which process is a batch's runner
/// (the nearest ancestor a record shows running, the Python's patched <c>_ancestors</c>) arrives as the process fields it answers for the
/// holder; SessionRegistryTests.ABatchsClaimRecordsTheNearestAncestorARecordShowsRunning ports that walk. The no-runner port checks that the
/// claim asks for the process of the holder it records, a batch's answering none and a session's its own.</summary>
public sealed class ForgeClaimBatchTakeoverTests
{
    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private static string Batch => $"{ThisHost}/batch-7";

    private static string BatchTaker => $"{ThisHost}/batch-8";

    private static KeyValuePair<string, string> F(string key, string value) => KeyValuePair.Create(key, value);

    private static JsonObject Stamped(int id, string body, string at = ForgeMarkersWorld.T0) => ForgeMarkersWorld.Comment(id, body, at);

    private static KeyValuePair<string, string>[] GoneRunner => [F("pid", "2165"), F("pstart", "976")]; // absent from the process table

    private static KeyValuePair<string, string>[] LiveRunner => [F("pid", "2166"), F("pstart", "976")]; // running in it

    private static string BatchClaim(string holder, params KeyValuePair<string, string>[] runner) => ClaimBody(holder, [F("branch", Branch), F("sprint", Sprint), .. runner]);

    private static IReadOnlyList<string> HolderGoneEnd => Post(EndBody(5, "holder-gone", F("successor", TakerSession), F("sprint", Sprint)));

    private static bool TakenOver(int exit, JsonObject line) => (exit, (string?)line["verdict"]) == (0, "acquired") && line["takeover"] is not null;

    private static ForgeClaimTakeoverWorld World(string body, string at)
    {
        var world = new ForgeClaimTakeoverWorld(Stamped(5, body, at));
        world.StatusReady();
        world.Liveness.ReadPid(2165, SessionReading.Gone);
        world.Liveness.ReadPid(2166, SessionReading.Running);
        return world;
    }

    // A caller whose own session is unregistered and whose parent is a running, registered runner: only a batch holder names a process.
    private static ForgeClaimTakeoverWorld RunnerWorld(params JsonObject[] comments)
    {
        var world = new ForgeClaimTakeoverWorld(comments);
        world.Environment.Remove("CLAUDE_CODE_SESSION_ID");
        world.Liveness.ProcessOf(Taker);
        world.Liveness.ProcessOf(BatchTaker, [.. LiveRunner]);
        return world;
    }

    [Fact]
    public async Task ABatchClaimWhoseRunnerProcessIsGoneIsTakenOverAtOnce()
    {
        var world = World(BatchClaim(Batch, GoneRunner), ForgeMarkersWorld.T0);

        var (exit, line) = await world.AcquireAsync(Token, holder: BatchTaker);

        Assert.True(TakenOver(exit, line), line.ToJsonString());
        Assert.Equal(HolderGoneEnd, world.Gh.Mutations()[0]);
        Assert.Equal(ForgeMarkersWorld.List, world.Gh.Calls[0]);
    }

    [Fact]
    public async Task ABatchClaimWhoseRunnerLivesIsNotTakenOver()
    {
        var world = World(BatchClaim(Batch, LiveRunner), StaleOnly);

        var (exit, line) = await world.AcquireAsync(Token, holder: BatchTaker);

        Assert.False(TakenOver(exit, line), line.ToJsonString());
        Assert.Equal("held_by", (string?)line["verdict"]);
        Assert.DoesNotContain(HolderGoneEnd, world.Gh.Mutations());
    }

    [Fact]
    public async Task ABatchClaimRecordsTheRunnerProcessAtAcquire()
    {
        var world = RunnerWorld();

        var (exit, line) = await world.AcquireAsync(Token, holder: BatchTaker);

        Assert.Equal((0, "acquired"), (exit, (string?)line["verdict"]));
        Assert.Equal(Post(BatchClaim(BatchTaker, LiveRunner)), world.Gh.Mutations()[0]);
    }

    [Fact]
    public async Task ABatchClaimRecordsTheRunnerProcessAtRenew()
    {
        var world = RunnerWorld(Stamped(5, BatchClaim(BatchTaker, GoneRunner)));

        var (exit, line) = await world.RenewAsync(Token, BatchTaker);

        Assert.Equal((0, "renewed"), (exit, (string?)line["verdict"]));
        Assert.Equal(Patch(5, ClaimBody(BatchTaker, [F("branch", Branch), F("renewed", "1"), F("sprint", Sprint), .. LiveRunner])), world.Gh.Mutations()[0]);
    }

    [Theory]
    [InlineData(true)] // runner gone, the claim's session still running
    [InlineData(false)] // runner lives, the claim's session gone
    public async Task TheRunnerAloneDecidesWhateverTheCallersSessionDoes(bool taken)
    {
        var runner = taken ? GoneRunner : LiveRunner;
        var world = new ForgeClaimTakeoverWorld(Stamped(5, ClaimBody(Batch, [F("branch", Branch), F("session", Dead), F("sprint", Sprint), .. runner])));
        world.StatusReady();
        world.Liveness.ReadPid(2165, SessionReading.Gone);
        world.Liveness.ReadPid(2166, SessionReading.Running);
        world.Liveness.Read(Dead, taken ? SessionReading.Running : SessionReading.Gone);

        var (exit, line) = await world.AcquireAsync(Token, holder: BatchTaker);

        Assert.Equal(taken, TakenOver(exit, line));
        // The session is not what is read: the recorded process is asked about alone.
        Assert.NotEmpty(world.Liveness.Asked);
        Assert.All(world.Liveness.Asked, asked => Assert.Equal(((string?)null, (long?)long.Parse(runner[0].Value)), asked));
    }

    [Fact]
    public async Task ACallerWithNoIdentifiableRunnerRecordsNoProcessOfItsOwn()
    {
        // A registered caller whose ancestors show no running record must not stand in for the runner.
        var batch = new ForgeClaimTakeoverWorld();
        batch.Liveness.ProcessOf(BatchTaker);
        var session = new ForgeClaimTakeoverWorld();

        await batch.AcquireAsync(Token, holder: BatchTaker, branch: null);
        await session.AcquireAsync(Token, holder: Taker, branch: null);

        Assert.Equal(Post(ClaimBody(BatchTaker, F("session", TakerSession), F("sprint", Sprint))), batch.Gh.Mutations()[0]);
        Assert.Equal(Post(ClaimBody(Taker, F("session", TakerSession), F("sprint", Sprint), F("pid", "2164"), F("pstart", "976"))), session.Gh.Mutations()[0]);
    }

    [Fact]
    public async Task ASessionClaimNeverRecordsARunnerProcess()
    {
        var world = RunnerWorld();

        var (_, line) = await world.AcquireAsync(Token, holder: Taker);

        Assert.Equal("acquired", (string?)line["verdict"]);
        Assert.Equal(Post(ClaimBody(Taker, F("branch", Branch), F("sprint", Sprint))), world.Gh.Mutations()[0]);
    }

    [Theory]
    [InlineData("a session holder with no session and a dead process")]
    [InlineData("a start time with no pid")]
    [InlineData("a batch with a start time and no pid")]
    public async Task AMarkerOutsideTheTwoShapesIsNeverTakenOver(string label)
    {
        var body = label switch
        {
            "a session holder with no session and a dead process" => ClaimBody(DeadHolder, [F("branch", Branch), F("sprint", Sprint), .. GoneRunner]),
            "a start time with no pid" => ClaimBody(DeadHolder, F("branch", Branch), F("session", Dead), F("sprint", Sprint), F("pstart", "976")),
            _ => ClaimBody(Batch, F("branch", Branch), F("session", Dead), F("sprint", Sprint), F("pstart", "976")),
        };
        var world = World(body, StaleOnly);
        world.Liveness.Read(Dead, SessionReading.Gone);

        var (exit, line) = await world.AcquireAsync(Token);

        Assert.False(TakenOver(exit, line), line.ToJsonString());
        Assert.Empty(world.Gh.Mutations());
    }
}
