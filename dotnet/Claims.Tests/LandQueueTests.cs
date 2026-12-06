using global::System.Numerics;
using global::System.Text.Json.Nodes;
using Xunit;
using static AgentTools.Claims.Tests.ForgeLandWorld;

namespace AgentTools.Claims.Tests;

/// <summary>The waiters' queue of the land lock (ADR-claims-012, ADR-claims-013), on the forge's clock. Ports the ordering cases of
/// QueueTest of the removed Python test_forge_land_lock: equal since, a beat from the future, two waits of one pull request, a closed or
/// unknown waiter, and the return registrations of a landing that freed the lock to sync. The caller is pull request 11 at A; the
/// other waiters hold D.</summary>
public sealed class LandQueueTests
{
    private const string Waiting = "refs/agent-locks/land-wait/main/";
    private const string Returning = "refs/agent-locks/land-return/main/";

    // The forge's clock, in seconds, when the test begins: 2026-11-06T10:00:00Z.
    private const long Epoch = 1793959200;

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    /// <summary>One queue's world: the forge, its clock set by <see cref="ForgeTime"/> (it stands still until set again), and the
    /// land clock that the queue's refresh counts on.</summary>
    private sealed class Rig
    {
        public Rig()
        {
            World = new ForgeLandWorld();
            Clock = new FakeLandClock();
            Land = new ForgeLand(World.Forge, Clock);
            ForgeTime(0);
        }

        public ForgeLandWorld World { get; }

        public FakeLandClock Clock { get; }

        public ForgeLand Land { get; }

        public void ForgeTime(long seconds) =>
            World.Refs.Scripted.Respond(ForgeClaimWorld.Now, stdout: $"HTTP/2.0 200 OK\r\nDate: {DateTimeOffset.FromUnixTimeSeconds(Epoch + seconds):R}\r\n\r\n{{}}");

        public LandQueue Queue() => new(Land, World.Forge, Clock, Slug, Branch, _ => Task.FromResult(ForgeRefsWorld.Node));

        /// <summary>Another waiter's registration, seconds after the epoch; the name it is written under.</summary>
        public string Register(int pr, long since, long beat, string sha = "") => Write(Waiting, $"{Epoch + since}-{pr}-{Epoch + beat}", sha);

        /// <summary>A return registration (ADR-claims-013) of <paramref name="pr"/>.</summary>
        public string Return(int pr, long since, long beat) => Write(Returning, $"{Epoch + since}-{pr}-{Epoch + beat}", "");

        /// <summary>The free time written beside a return registration.</summary>
        public string Freed(int pr, long time) => Write(Returning, $"freed-{pr}-{Epoch + time}", "");

        public void Open(int pr, string state = "open") =>
            World.Refs.Scripted.Respond(["api", $"repos/{Slug}/pulls/{pr}"], stdout: new JsonObject { ["number"] = pr, ["state"] = state }.ToJsonString());

        public IReadOnlyList<string> Names(string prefix) => [.. World.Refs.Refs().Keys.Where(name => name.StartsWith(prefix, StringComparison.Ordinal)).Order(StringComparer.Ordinal)];

        /// <summary>The creates and deletes of waiters' registrations, in order, as (op, ref).</summary>
        public IReadOnlyList<(string Op, string Ref)> QueueCalls() =>
        [
            .. World.Calls.Select(call =>
            {
                if (call is ["api", "-X", "POST", _, ..] && call.FirstOrDefault(part => part.StartsWith("ref=" + Waiting, StringComparison.Ordinal)) is { } created)
                {
                    return ("create", created[4..]);
                }

                return call is ["api", "graphql", ..] && call.FirstOrDefault(part => part.StartsWith("name=" + Waiting, StringComparison.Ordinal)) is { } deleted
                    ? ("delete", deleted[5..])
                    : ("", "");
            }).Where(call => call.Item1.Length > 0),
        ];

        private string Write(string prefix, string name, string sha)
        {
            var reference = prefix + name;
            World.Refs.Set(reference, sha.Length == 0 ? D : sha);
            return reference;
        }
    }

    private static string Named(long since, int pr, long beat) => $"{Waiting}{Epoch + since}-{pr}-{Epoch + beat}";

    [Fact]
    public async Task EqualSinceGoesToTheSmallerPullRequest()
    {
        var rig = new Rig();
        var mine = rig.Register(11, 0, -30, A); // an earlier wait of pull request 11 left its place at since 0
        var nine = rig.Register(9, 0, 0);
        var thirteen = rig.Register(13, 0, 0);
        var future = rig.Register(15, 0, 61); // its beat is more than QUEUE_SKEW ahead of the forge's clock
        var stale = rig.Register(16, -100, -391); // its beat is more than QUEUE_LIVE behind it
        rig.Open(9);
        var queue = rig.Queue();

        await queue.LookAsync(11, A, Token);

        Assert.Equal((Epoch, 11), (queue.Key!.Value.Since, queue.Key!.Value.Pr));
        Assert.Equal(2, queue.Position);
        Assert.Equal<BigInteger>([9], queue.Ahead);
        Assert.Equal(new[] { mine, nine, thirteen }.Order(StringComparer.Ordinal), rig.Names(Waiting));
        Assert.Equal(new[] { future, stale }.Order(StringComparer.Ordinal), rig.QueueCalls().Select(call => call.Ref).Order(StringComparer.Ordinal)); // the dead are deleted, in the listing's order
        Assert.All(rig.QueueCalls(), call => Assert.Equal("delete", call.Op));
    }

    [Theory]
    [InlineData(60, true)]
    [InlineData(61, false)]
    [InlineData(-390, true)]
    [InlineData(-391, false)]
    public async Task ARegistrationIsLiveFromSixtySecondsAheadToThreeHundredNinetyBehindTheForgeClock(long beat, bool live)
    {
        var rig = new Rig();
        var other = rig.Register(13, -500, beat);
        rig.Open(13);
        var queue = rig.Queue();

        await queue.LookAsync(11, A, Token);

        Assert.Equal(live ? new[] { 13 } : [], queue.Ahead.Select(number => (int)number));
        Assert.Equal(live ? [] : new[] { ("delete", other) }, rig.QueueCalls());
        Assert.Equal(live ? new[] { other } : [], rig.Names(Waiting));
    }

    [Fact]
    public async Task AClosedOrUnknownWaiterIsSkippedAndDeletedAndANameThatIsNoRegistrationIsLeftAlone()
    {
        var rig = new Rig();
        var unknown = rig.Register(99, -200, 0);
        var closed = rig.Register(13, -100, 0);
        rig.World.Refs.Set(Waiting + "not-a-registration", B);
        rig.World.Refs.Scripted.NotFound(["api", $"repos/{Slug}/pulls/99"]);
        rig.Open(13, "closed");
        var queue = rig.Queue();

        await queue.LookAsync(11, A, Token);

        Assert.Equal((1, 0), (queue.Position, queue.Ahead.Count));
        Assert.Equal([("delete", unknown), ("delete", closed)], rig.QueueCalls());
        Assert.Equal([Waiting + "not-a-registration"], rig.Names(Waiting));
    }

    [Fact]
    public async Task ALostQueueReadLeavesThePollUnordered()
    {
        var rig = new Rig();
        rig.Register(9, -100, 0);
        rig.Open(9);
        var queue = rig.Queue();
        await queue.LookAsync(11, A, Token);
        Assert.Equal(2, queue.Position);

        queue.Lost();

        Assert.Equal((null, 0), (queue.Position, queue.Ahead.Count));
    }

    [Fact]
    public async Task TwoWaitsOfOnePullRequestLeaveEachOthersRegistration()
    {
        var rig = new Rig();
        var one = rig.Queue();
        var two = rig.Queue();
        for (var step = 0; step < 4; step++)
        {
            foreach (var (queue, late) in new[] { (one, 0), (two, 5) })
            {
                rig.ForgeTime((step * 120) + late);
                await queue.LookAsync(11, A, Token);
                await queue.StayAsync(Token);
                Assert.Equal(1, queue.Position);
            }

            Assert.Equal([Named(0, 11, step * 120), Named(0, 11, (step * 120) + 5)], rig.Names(Waiting)); // both, one place
            await rig.Clock.SleepAsync(ForgeLand.Poll, Token);
        }

        var calls = rig.QueueCalls();
        var created = calls.Where(call => call.Op == "create").Select(call => call.Ref).ToList();
        Assert.Equal(created[..^2], calls.Where(call => call.Op == "delete").Select(call => call.Ref)); // each refresh deleted what that process created before
        await two.LeaveAsync(Token);
        Assert.Equal([Named(0, 11, 360)], rig.Names(Waiting));
    }

    [Fact]
    public async Task AWaitRegistersRefreshesAtMostEverySixtySecondsAndLeaveDeletesItsRegistrationAndTheOneItAdopted()
    {
        var rig = new Rig();
        var adopted = rig.Register(11, -40, -20); // what an earlier wait of this pull request left
        var queue = rig.Queue();

        await queue.LookAsync(11, A, Token);
        await queue.StayAsync(Token);
        Assert.Equal(new[] { adopted, Named(-40, 11, 0) }.Order(StringComparer.Ordinal), rig.Names(Waiting)); // the place of the earlier wait is the one registered again
        Assert.Equal(Epoch - 40, (long)queue.Key!.Value.Since);

        rig.ForgeTime(30);
        await rig.Clock.SleepAsync(TimeSpan.FromSeconds(30), Token);
        await queue.LookAsync(11, A, Token);
        await queue.StayAsync(Token);
        Assert.Single(rig.QueueCalls(), call => call.Op == "create"); // within 60 seconds of the last write: nothing written

        rig.ForgeTime(60);
        await rig.Clock.SleepAsync(TimeSpan.FromSeconds(30), Token);
        await queue.LookAsync(11, A, Token);
        await queue.StayAsync(Token);
        Assert.Equal(2, rig.QueueCalls().Count(call => call.Op == "create"));

        await queue.LeaveAsync(Token);

        Assert.Empty(rig.Names(Waiting));
    }

    [Fact]
    public async Task ARefusedRegistrationKeepsThePreviousOneAndIsTriedAgainAtTheNextStay()
    {
        // Two waits of one pull request refresh in the same forge second: the name the caller means to write is taken by the other,
        // so the create is refused, and the caller's earlier registration must not be deleted behind it.
        var rig = new Rig();
        var queue = rig.Queue();
        await queue.LookAsync(11, A, Token);
        await queue.StayAsync(Token);
        rig.ForgeTime(60);
        await rig.Clock.SleepAsync(TimeSpan.FromSeconds(60), Token);
        var taken = rig.Register(11, 0, 60, A);
        await queue.LookAsync(11, A, Token);

        await queue.StayAsync(Token);

        Assert.Equal(new[] { Named(0, 11, 0), taken }.Order(StringComparer.Ordinal), rig.Names(Waiting));
        Assert.DoesNotContain(rig.QueueCalls(), call => call.Op == "delete");

        rig.ForgeTime(61);
        await queue.LookAsync(11, A, Token);
        await queue.StayAsync(Token); // not counted as written: this stay writes again, under the new second's name

        Assert.Equal(new[] { Named(0, 11, 61), taken }.Order(StringComparer.Ordinal), rig.Names(Waiting));
    }

    [Fact]
    public async Task ALiveReturnRegistrationAheadCountsAtItsSinceFirstOnEqualSinceAndWakesWhenItLapses()
    {
        var rig = new Rig();
        rig.ForgeTime(50);
        rig.Return(13, 0, 0);
        rig.Freed(13, 0);
        rig.Register(9, 0, 40); // the same since: the return registration asked first
        rig.Open(9);
        rig.Open(13);
        var dead = rig.Return(20, 0, -200); // its beat lapsed: it is deleted, and its free time with it
        var deadFreed = rig.Freed(20, -200);
        var queue = rig.Queue();

        await queue.LookAsync(11, A, Token);

        Assert.Equal<BigInteger>([13, 9], queue.Ahead);
        Assert.Equal(3, queue.Position);
        Assert.Equal(131, (long)queue.Returns[13]); // beat 0 + LEASE_LAPSE 180 + 1 - now 50
        Assert.DoesNotContain(dead, rig.Names(Returning));
        Assert.DoesNotContain(deadFreed, rig.Names(Returning));
    }

    [Theory]
    [InlineData(-200, true)] // its beat lapsed
    [InlineData(0, false)] // its free time is not written
    public async Task AReturnRegistrationThatIsNotLiveGivesNoPriorityOnEqualSince(long beat, bool withFreeTime)
    {
        var rig = new Rig();
        rig.Register(9, 0, 0);
        rig.Open(9);
        rig.Return(11, 0, beat);
        if (withFreeTime)
        {
            rig.Freed(11, 0);
        }

        var queue = rig.Queue();

        await queue.LookAsync(11, A, Token);

        Assert.Equal(Epoch, (long)queue.Key!.Value.Since);
        Assert.Equal<BigInteger>([9], queue.Ahead); // the smaller number goes first: the caller's return counts for nothing
        Assert.Equal(2, queue.Position);
    }

    [Fact]
    public async Task GivingUpTheReturnDeletesTheCallersReturnRegistrationAndFreeTimeAndNothingElse()
    {
        var rig = new Rig();
        rig.ForgeTime(10);
        rig.Return(11, 0, 0);
        rig.Freed(11, 0);
        var other = rig.Return(13, 5, 5);
        var otherFreed = rig.Freed(13, 5);
        rig.Open(13);
        var queue = rig.Queue();
        await queue.LookAsync(11, A, Token);
        Assert.Equal(Epoch, (long)queue.Key!.Value.Since); // the place the landing kept

        await queue.GiveUpReturnAsync(Token);

        Assert.Equal(new[] { other, otherFreed }.Order(StringComparer.Ordinal), rig.Names(Returning));
    }
}
