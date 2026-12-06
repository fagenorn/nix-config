using global::System.Text.Json.Nodes;
using AgentTools.System;
using Xunit;
using static AgentTools.Claims.Tests.ForgeLandWaitTests;
using static AgentTools.Claims.Tests.ForgeLandWorld;

namespace AgentTools.Claims.Tests;

/// <summary>forge-claim <c>land acquire --wait</c> with the waiters' queue (D12, issues 1018 and 1204): the attempt asks the queue
/// before it writes, the first in line reads the lock between two polls, and the registration is kept or left by how the wait ends.
/// Ports the wait-loop cases of QueueTest of the removed Python test_forge_land_lock, on a <see cref="FakeLandClock"/> and a forge clock that
/// follows it. The caller is pull request 11 at A; pull request 12 holds the lock at B; the other waiters are 13 at D and 14 at C.</summary>
public sealed class ForgeLandQueueTests
{
    private const string Waiting = "refs/agent-locks/land-wait/main/";

    // The forge's clock, in seconds, when the test begins: 2026-11-06T10:00:00Z.
    private const long Epoch = 1793959200;

    /// <summary>One queue world: the lock held by 12 at B, the other waiters' registrations that a hook of the fake clock keeps beating.</summary>
    private sealed class Rig
    {
        private readonly Dictionary<int, string> others = [];

        public Rig(string? lockSha = null)
        {
            World = Prepare(lockSha ?? B);
            World.Pulls(D, LandPull(13, sha: D));
            World.Pulls(C, LandPull(14, sha: C));
            Open(12);
            Open(13);
            Open(14);
            ForgeTime(0);
        }

        public ForgeLandWorld World { get; }

        public void ForgeTime(double seconds) =>
            World.Refs.Scripted.Respond(ForgeClaimWorld.Now, stdout: $"HTTP/2.0 200 OK\r\nDate: {DateTimeOffset.FromUnixTimeSeconds(Epoch + (long)seconds):R}\r\n\r\n{{}}");

        public void Open(int pr, string state = "open") =>
            World.Refs.Scripted.Respond(["api", $"repos/{Slug}/pulls/{pr}"], stdout: new JsonObject { ["number"] = pr, ["state"] = state }.ToJsonString());

        /// <summary>Writes the registration of <paramref name="pr"/> in place of the one written before; a null beat only removes that one.</summary>
        public void Register(int pr, long since, long? beat, string? sha = null)
        {
            if (others.Remove(pr, out var old))
            {
                World.Refs.Set(old, null);
            }

            if (beat is { } at)
            {
                others[pr] = $"{Waiting}{Epoch + since}-{pr}-{Epoch + at}";
                World.Refs.Set(others[pr], sha ?? D);
            }
        }

        /// <summary>A clock whose forge follows it, the waiters in <paramref name="alive"/> (pull request to since) beating at every step.</summary>
        public FakeLandClock Clock(Action<double> forge, IReadOnlyDictionary<int, long> alive)
        {
            foreach (var (pr, since) in alive)
            {
                Register(pr, since, 0, pr == 13 ? D : C);
            }

            return new FakeLandClock(elapsed =>
            {
                ForgeTime(elapsed);
                foreach (var (pr, since) in alive.Where(waiter => others.ContainsKey(waiter.Key)))
                {
                    Register(pr, since, (long)elapsed, pr == 13 ? D : C);
                }

                forge(elapsed);
            });
        }

        /// <summary>The waiter <paramref name="pr"/> takes the lock at <paramref name="sha"/> and leaves the queue; the holder before it merged.</summary>
        public void Takes(int pr, string sha, string before)
        {
            World.Refs.Set(Ref, sha);
            Register(pr, 0, null);
            World.Pulls(before, LandPull(pr == 13 ? 12 : 13, "closed", true, sha: before));
        }

        public int LockCreates() => World.Calls.Count(call => IsCreate(call) && call.Contains("ref=" + Ref));
    }

    [Fact]
    public async Task AnAbsenceSeenByTheFirstInLinesShortReadRestartsTheWatchBeforeThePollThatFollows()
    {
        // The first in line reads the lock ref every 20 s. At 2700 s its short read finds the lock gone, and the holder takes it
        // again at B before the poll the read calls: the poll must not find B idle from the watch that started at 0.
        var rig = new Rig();
        var clock = new FakeLandClock();
        var gone = false;
        var reading = new Around(rig.World.Refs, async (argv, next) =>
        {
            if (argv is ["api", var path] && path == $"repos/{Slug}/git/ref/agent-locks/land/main" && clock.Now - FakeLandClock.Start >= 2700 && !gone)
            {
                gone = true;
                return new ProcessResult(1, "", "gh: Not Found (HTTP 404)", false); // the short read sees it released; B is back for the poll
            }

            return await next();
        });

        var (exit, answer) = await Wait(reading, clock);

        Assert.Equal((3, "land-contended", B, 3000, 1), (exit, answer["verdict"]!.GetValue<string>(), answer["lock_sha"]!.GetValue<string>(), answer["waited_s"]!.GetValue<int>(), answer["position"]!.GetValue<int>()));
        Assert.Empty(Swaps(rig.World)); // B's watch restarted at 2700, so it is not idle before the bound
    }

    [Fact]
    public async Task AQueueOfThreeWaitersIsServedOldestFirstOnAFakeClock()
    {
        // 13 (since -200), 14 (since -100) and the caller 11 (since 0) wait behind 12. Each release leaves a window that the
        // caller, the youngest, passes to the older waiter; it gets the lock only when both have had theirs.
        var rig = new Rig();
        var clock = rig.Clock(
            elapsed =>
            {
                if (elapsed == 240)
                {
                    rig.World.Refs.Set(Ref, null); // 12 releases: the window of 13
                }

                if (elapsed == 300)
                {
                    rig.Takes(13, D, B);
                }

                if (elapsed == 540)
                {
                    rig.World.Refs.Set(Ref, null); // 13 releases: the window of 14
                }

                if (elapsed == 600)
                {
                    rig.Takes(14, C, D);
                }

                if (elapsed == 1000)
                {
                    rig.World.Refs.Set(Ref, null); // 14 releases: the caller is first in line, and the only one left
                    rig.World.Pulls(C, LandPull(14, "closed", true, sha: C));
                }
            },
            new Dictionary<int, long> { [13] = -200, [14] = -100 });

        var (exit, answer) = await Wait(rig.World.Refs, clock);

        Assert.Equal((0, "acquired", 1000, 1), (exit, answer["verdict"]!.GetValue<string>(), answer["waited_s"]!.GetValue<int>(), answer["position"]!.GetValue<int>()));
        Assert.Equal([12, 13, 14], [.. answer["waited_on"]!.AsArray().Select(number => number!.GetValue<int>())]);
        Assert.Equal(Epoch, answer["since"]!.GetValue<long>());
        Assert.Empty(answer["ahead"]!.AsArray());
        Assert.Equal(1, rig.LockCreates()); // the free windows at 240 and 540 were left alone: only the last one was written
        Assert.DoesNotContain(Swaps(rig.World), swap => swap.Contains("name=" + Ref)); // the lock is never swapped; the swaps are the registrations' deletions
        var grace = TimeSpan.FromSeconds(60);
        // Behind 13 and then 14 it polls every 120 s and 60 s after it saw the lock free; first in line from 600 it reads the lock every 20 s.
        Assert.Equal([ForgeLand.Poll, ForgeLand.Poll, grace, ForgeLand.Poll, ForgeLand.Poll, grace, .. Enumerable.Repeat(ForgeLand.FastPoll, 20)], clock.Slept);
        Assert.Equal(A, rig.World.Refs.Refs()[Ref]);
        Assert.DoesNotContain(rig.World.Refs.Refs().Keys, name => name.StartsWith(Waiting, StringComparison.Ordinal)); // its registration is gone, the others' left by the hook
    }

    private static readonly IReadOnlyDictionary<int, long> NoOne = new Dictionary<int, long>();

    private static string Verdict(JsonObject answer) => answer["verdict"]!.GetValue<string>();

    private static int[] Ahead(JsonObject answer) => [.. answer["ahead"]!.AsArray().Select(number => number!.GetValue<int>())];

    private static IEnumerable<string> Registrations(Rig rig) => rig.World.Refs.Refs().Keys.Where(name => name.StartsWith(Waiting, StringComparison.Ordinal));

    [Fact]
    public async Task TheFirstInLineSeesAReleaseWithinTwentySeconds()
    {
        var rig = new Rig();
        var clock = rig.Clock(
            elapsed =>
            {
                if (elapsed == 20)
                {
                    rig.Register(13, 10, 20); // a younger waiter arrives
                }

                if (elapsed == 140)
                {
                    rig.World.Refs.Set(Ref, null);
                }
            },
            NoOne);

        var (exit, answer) = await Wait(rig.World.Refs, clock);

        Assert.Equal((0, "acquired", 140, 1), (exit, Verdict(answer), answer["waited_s"]!.GetValue<int>(), answer["position"]!.GetValue<int>()));
        Assert.Empty(Ahead(answer));
        Assert.Equal([ForgeLand.FastPoll], clock.Slept.Distinct());
        Assert.Equal([$"{Waiting}{Epoch + 10}-13-{Epoch + 20}"], Registrations(rig)); // its own is deleted on the win, the younger's is left
    }

    [Fact]
    public async Task TheFirstInLineSeesTheHoldersMergeWithinOneShortRead()
    {
        // Issue 1204: a merge leaves the lock ref's value as it was, so only the read of the holder's pull request shows it.
        var rig = new Rig();
        var clock = rig.Clock(elapsed =>
        {
            if (elapsed == 40)
            {
                rig.World.Pulls(B, LandPull(12, "closed", true, sha: B));
                rig.Open(12, "closed");
            }
        }, NoOne);

        var (exit, answer) = await Wait(rig.World.Refs, clock);

        Assert.Equal((0, "acquired", "closed", 40, 1), (exit, Verdict(answer), answer["took_over"]!.GetValue<string>(), answer["waited_s"]!.GetValue<int>(), answer["position"]!.GetValue<int>()));
        Assert.Equal(A, rig.World.Refs.Refs()[Ref]);
    }

    [Fact]
    public async Task ADeadFirstWaiterIsSkippedOnceItsRegistrationIsThreeHundredNinetySecondsBehind()
    {
        var rig = new Rig();
        rig.Register(13, -100, 0); // never refreshed
        var clock = rig.Clock(
            elapsed =>
            {
                if (elapsed == 480)
                {
                    rig.World.Refs.Set(Ref, null);
                }
            },
            NoOne);

        var (exit, answer) = await Wait(rig.World.Refs, clock);

        // Live through the poll at 360 (360 <= 390), dead at 480: deleted, and the lock taken.
        Assert.Equal((0, "acquired", 480, 1), (exit, Verdict(answer), answer["waited_s"]!.GetValue<int>(), answer["position"]!.GetValue<int>()));
        Assert.Equal(Enumerable.Repeat(ForgeLand.Poll, 4), clock.Slept);
        Assert.Empty(Registrations(rig));
    }

    [Fact]
    public async Task AClosedLockIsLeftToTheFirstInLineForOneHundredFiftySecondsAndAFreeOneForSixty()
    {
        var closed = new Rig();
        var closedClock = closed.Clock(elapsed =>
        {
            if (elapsed == 240)
            {
                closed.World.Pulls(B, LandPull(12, "closed", true, sha: B)); // 12 merged, its lock stays
            }
        }, new Dictionary<int, long> { [13] = -100 });

        var (exit, answer) = await Wait(closed.World.Refs, closedClock);

        // The polls at 240 and 360 see the closed lock and write nothing; the next comes when the grace ends.
        Assert.Equal((0, "acquired", "closed", 390, 2), (exit, Verdict(answer), answer["took_over"]!.GetValue<string>(), answer["waited_s"]!.GetValue<int>(), answer["position"]!.GetValue<int>()));
        Assert.Equal([13], Ahead(answer));
        Assert.Equal([120, 120, 120, 30], closedClock.Slept.Select(span => span.TotalSeconds));
        Assert.Single(Swaps(closed.World), swap => swap.Contains("name=" + Ref));

        var free = new Rig();
        var freeClock = free.Clock(elapsed =>
        {
            if (elapsed == 480)
            {
                free.World.Refs.Set(Ref, null);
            }
        }, new Dictionary<int, long> { [13] = -100 });

        (exit, answer) = await Wait(free.World.Refs, freeClock);

        Assert.Equal((0, "acquired", 540), (exit, Verdict(answer), answer["waited_s"]!.GetValue<int>()));
        Assert.Equal([120, 120, 120, 120, 60], freeClock.Slept.Select(span => span.TotalSeconds)); // nothing was sent by the poll at 480, which read the lock free
        Assert.Equal(1, free.LockCreates());
    }

    [Fact]
    public async Task AContendedWaitKeepsItsRegistrationAndAnyOtherEndLeavesNone()
    {
        var contended = new Rig();
        var (exit, answer) = await Wait(contended.World.Refs, contended.Clock(elapsed =>
        {
            if (elapsed == 2400)
            {
                contended.World.Refs.Set(Ref, C); // the holder moves its lock: no idle takeover before the bound
            }
        }, new Dictionary<int, long> { [13] = -100 }));

        Assert.Equal((3, "land-contended", 2, 3000), (exit, Verdict(answer), answer["position"]!.GetValue<int>(), answer["waited_s"]!.GetValue<int>()));
        Assert.Equal([13], Ahead(answer));
        Assert.Single(Registrations(contended), name => name.Contains($"{Epoch}-11-", StringComparison.Ordinal)); // for the next wait of pull request 11

        var moved = new Rig();
        (exit, answer) = await Wait(moved.World.Refs, moved.Clock(elapsed =>
        {
            if (elapsed == 120)
            {
                moved.World.Pulls(A, LandPull(11, sha: C)); // the caller's pull request moved on
            }
        }, NoOne));

        Assert.Equal((2, "no_open_pr"), (exit, answer["error"]!.GetValue<string>()));
        Assert.Empty(Registrations(moved));
        Assert.Equal(new Dictionary<string, string> { [Ref] = B }, moved.World.Refs.Refs());
    }
}
