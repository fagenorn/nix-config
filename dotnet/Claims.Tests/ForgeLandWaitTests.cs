using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;
using Xunit;
using static AgentTools.Claims.Tests.ForgeLandWorld;

namespace AgentTools.Claims.Tests;

/// <summary>forge-claim <c>land acquire --wait</c> without the queue (D4, D8, D11, issues 740 and 1018): the polls, the bound, the
/// idle takeover and its watch, the failed polls. Ports WaitTest, WaitFirstReadTest, the idle-watch cases of RefreshTest, IdleRaceTest
/// and the wait case of TransientRetryTest of the removed Python test_forge_land_lock, on a <see cref="FakeLandClock"/>. The lock holds no
/// queue here, so every answer's <c>position</c> is null and its <c>ahead</c> empty.</summary>
public sealed class ForgeLandWaitTests
{
    private const string NetworkDown = "Post \"https://api.github.com/graphql\": dial tcp 20.250.119.72:443: connect: network is unreachable";

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    /// <summary>The Python <c>WaitTest.prepare</c>: the lock at <paramref name="lockSha"/>, pull request 11 at A and 12 holding B and C.</summary>
    internal static ForgeLandWorld Prepare(string? lockSha)
    {
        var world = new ForgeLandWorld(lockSha);
        world.Pulls(A, LandPull(11, sha: A));
        world.Pulls(B, LandPull(12, sha: B));
        world.Pulls(C, LandPull(12, sha: C));
        return world;
    }

    /// <summary>The Python <c>move_once</c>: the first time <paramref name="at"/> seconds have passed, another host sets the lock to <paramref name="sha"/>.</summary>
    internal static Action<double> MoveOnce(ForgeLandWorld world, double at, string? sha)
    {
        var done = false;
        return elapsed =>
        {
            if (elapsed >= at && !done)
            {
                done = true;
                world.Refs.Set(Ref, sha);
            }
        };
    }

    /// <summary>Runs <c>land acquire --wait</c> for A over <paramref name="gh"/> on <paramref name="clock"/>; the command's own
    /// transient-retry backoffs are recorded in <paramref name="backoff"/> and none is taken.</summary>
    internal static async Task<(int Exit, JsonObject Out)> Wait(IGh gh, FakeLandClock clock, List<TimeSpan>? backoff = null, params string[] extra)
    {
        var forge = new Forge(gh, NullLogger<Forge>.Instance);
        var command = new ForgeClaimCommand(
            new ForgeClaim(forge, new ClaimHost(_ => null, new StubLiveness())),
            NullLogger<ForgeClaimCommand>.Instance,
            (span, _) =>
            {
                backoff?.Add(span);
                return Task.CompletedTask;
            },
            land: new ForgeLand(forge, clock));
        var output = new StringWriter();
        var exit = await command.RunAsync(["land", "acquire", "--repo", Slug, "--branch", Branch, "--sha", A, "--wait", .. extra], output, Token);
        var lines = output.ToString().Split('\n', StringSplitOptions.RemoveEmptyEntries);
        return lines.Length == 1 ? (exit, (JsonObject)JsonNode.Parse(lines[0])!) : throw new InvalidOperationException(output.ToString());
    }

    internal static bool IsSwap(IReadOnlyList<string> argv) =>
        argv.Count > 1 && argv[1] == "graphql" && argv.Any(part => part.Contains("updateRefs(", StringComparison.Ordinal));

    internal static bool IsCreate(IReadOnlyList<string> argv) => argv is ["api", "-X", "POST", var path, ..] && path == $"repos/{Slug}/git/refs";

    internal static IReadOnlyList<IReadOnlyList<string>> Swaps(ForgeLandWorld world) => [.. world.Calls.Where(IsSwap)];

    private static string Verdict(JsonObject answer) => answer["verdict"]!.GetValue<string>();

    private static int[] WaitedOn(JsonObject answer) => [.. answer["waited_on"]!.AsArray().Select(number => number!.GetValue<int>())];

    /// <summary>A gh that lets <paramref name="around"/> answer a call itself or forward it with <c>next</c>.</summary>
    internal sealed class Around(IGh inner, Func<IReadOnlyList<string>, Func<Task<ProcessResult>>, Task<ProcessResult>> around) : IGh
    {
        private readonly SemaphoreSlim gate = new(1);

        public Task<ProcessResult> RunAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken) =>
            around(
                argv,
                async () =>
                {
                    await gate.WaitAsync(cancellationToken);
                    try
                    {
                        return await inner.RunAsync(argv, cancellationToken);
                    }
                    finally
                    {
                        gate.Release();
                    }
                });
    }

    /// <summary>A gh whose first <paramref name="calls"/> calls (all when negative) fail with a network error: the Python <c>world.outage</c>.</summary>
    private static Around Outage(IGh inner, int calls)
    {
        var left = calls;
        return new Around(inner, async (_, next) =>
        {
            if (left == 0)
            {
                return await next();
            }

            left = left > 0 ? left - 1 : left;
            return new ProcessResult(1, "", NetworkDown, false);
        });
    }

    [Fact]
    public async Task ANeverReleasedLockGivesUpLandContended()
    {
        var world = Prepare(B);
        var clock = new FakeLandClock(MoveOnce(world, 2400, C)); // the holder moves its lock: the watch restarts at 2400

        var (exit, answer) = await Wait(world.Refs, clock);

        Assert.Equal((3, "land-contended", 3000, C, 12), (exit, Verdict(answer), answer["waited_s"]!.GetValue<int>(), answer["lock_sha"]!.GetValue<string>(), answer["pr"]!.GetValue<int>()));
        Assert.Equal(Enumerable.Repeat(TimeSpan.FromSeconds(120), 25), clock.Slept);
        Assert.Empty(Swaps(world));
        Assert.Equal(new Dictionary<string, string> { [Ref] = C }, world.Refs.Refs());
        Assert.Equal([12], WaitedOn(answer));
        Assert.Equal((null, 0), (answer["position"], answer["ahead"]!.AsArray().Count));
    }

    [Fact]
    public async Task AWaitReportsThePullRequestsItWaitedOn()
    {
        // Issue 913: the holders seen while polling, in order, whether the wait succeeds or gives up.
        var world = Prepare(B);
        var clock = new FakeLandClock(elapsed =>
        {
            if (elapsed == 240)
            {
                world.Refs.Set(Ref, C); // pull request 12 moves its lock to its new head
                world.Pulls(D, LandPull(13, sha: D));
            }

            if (elapsed == 480)
            {
                world.Refs.Set(Ref, D); // 13 takes it next
            }

            if (elapsed == 720)
            {
                world.Refs.Set(Ref, null);
            }
        });

        var (exit, answer) = await Wait(world.Refs, clock);

        Assert.Equal((0, "acquired", 720), (exit, Verdict(answer), answer["waited_s"]!.GetValue<int>()));
        Assert.Equal([12, 13], WaitedOn(answer));

        var later = Prepare(B);
        var (lateExit, late) = await Wait(later.Refs, new FakeLandClock(MoveOnce(later, 2400, C)));

        Assert.Equal((3, "land-contended"), (lateExit, Verdict(late)));
        Assert.Equal([12], WaitedOn(late));
    }

    [Fact]
    public async Task AWaitThatWasNeverHeldOffWaitedOnNobodyAndAOneShotCarriesNoSuchKey()
    {
        var world = Prepare(null);

        var (exit, answer) = await Wait(world.Refs, new FakeLandClock());

        Assert.Equal((0, "acquired", 0), (exit, Verdict(answer), answer["waited_s"]!.GetValue<int>()));
        Assert.Empty(WaitedOn(answer));
        var held = new ForgeLandWorld(A);
        held.Pulls(A, LandPull(11, sha: A));
        var once = await held.Land("acquire", A, Token);
        Assert.Equal("already_held", Verdict(once.Out));
        Assert.False(once.Out.ContainsKey("waited_on"));
    }

    [Fact]
    public async Task AWaiterTakesOverOnlyAfterItsOwnFortyFiveMinuteWatch()
    {
        var world = Prepare(B);

        var (exit, answer) = await Wait(world.Refs, new FakeLandClock());

        // 0 .. 2640 held_by (< 2700), 2760 takes over: the swap and its read-back.
        Assert.Equal((0, "acquired", "idle", 2760), (exit, Verdict(answer), answer["took_over"]!.GetValue<string>(), answer["waited_s"]!.GetValue<int>()));
        Assert.Single(Swaps(world));
        Assert.Equal(new Dictionary<string, string> { [Ref] = A }, world.Refs.Refs());
        Assert.Null(answer["since"]);
    }

    [Fact]
    public async Task AMovedOidRestartsTheWatch()
    {
        var world = Prepare(B);

        var (exit, answer) = await Wait(world.Refs, new FakeLandClock(MoveOnce(world, 120, C)));

        Assert.Equal((0, "acquired", "idle", 2880), (exit, Verdict(answer), answer["took_over"]!.GetValue<string>(), answer["waited_s"]!.GetValue<int>()));
        Assert.Equal([[$"before={C}", $"after={A}"]], Swaps(world).Select(swap => new[] { swap[^3], swap[^1] }));
    }

    [Fact]
    public async Task AReleaseWhileWaitingIsAcquiredByCreate()
    {
        var world = Prepare(B);

        var (exit, answer) = await Wait(world.Refs, new FakeLandClock(MoveOnce(world, 360, null)));

        Assert.Equal((0, "acquired", 360), (exit, Verdict(answer), answer["waited_s"]!.GetValue<int>()));
        Assert.Null(answer["took_over"]);
        Assert.Empty(Swaps(world));
    }

    [Theory]
    [InlineData(2, 0, "acquired")]
    [InlineData(3, 1, "error")]
    public async Task TransientPollFailuresAreSkippedThenFatal(int limit, int expectedExit, string verdict)
    {
        var world = Prepare(null);
        var creates = 0;
        var flaky = new Around(world.Refs, async (argv, next) =>
            IsCreate(argv) && ++creates <= limit ? new ProcessResult(1, "", "gh: boom", false) : await next());
        var clock = new FakeLandClock();

        var (exit, answer) = await Wait(flaky, clock);

        Assert.Equal((expectedExit, verdict), (exit, Verdict(answer)));
        Assert.Equal([TimeSpan.FromSeconds(120), TimeSpan.FromSeconds(120)], clock.Slept);
    }

    [Fact]
    public async Task OnlyConsecutiveFailedPollsAreFatal()
    {
        // Two failed polls, then one that answers, over and over: the wait never ends in an error, it runs to its bound.
        var world = Prepare(B);
        var polls = 0;
        var flaky = new Around(world.Refs, async (argv, next) =>
            argv is ["api", var path] && path.StartsWith($"repos/{Slug}/commits/{A}/pulls", StringComparison.Ordinal) && ++polls % 3 != 0
                ? new ProcessResult(1, "", "gh: boom", false)
                : await next());
        var clock = new FakeLandClock();

        var (exit, answer) = await Wait(flaky, clock);

        Assert.Equal((3, "land-contended", 25), (exit, Verdict(answer), clock.Slept.Count));
    }

    [Fact]
    public async Task AnInterruptedWatchRestarts()
    {
        // Plan D4: watch B, lose the swap and see C, then see B again: B's 45 minutes start afresh.
        var world = Prepare(B);
        var raced = false;
        var racing = new Around(world.Refs, async (argv, next) =>
        {
            if (IsSwap(argv) && !raced)
            {
                raced = true;
                world.Refs.Set(Ref, C); // another taker wins B first
            }

            return await next();
        });
        var clock = new FakeLandClock(MoveOnce(world, 2880, B)); // ... and B comes back

        var (exit, answer) = await Wait(racing, clock);

        Assert.Equal((3, "land-contended", B, 3000), (exit, Verdict(answer), answer["lock_sha"]!.GetValue<string>(), answer["waited_s"]!.GetValue<int>()));
        Assert.Single(Swaps(world)); // 2760 lost to C; B seen anew at 2880 needs until 5580
        Assert.Equal(new Dictionary<string, string> { [Ref] = B }, world.Refs.Refs());
    }

    [Fact]
    public async Task AnObservedAbsenceRestartsTheWatch()
    {
        var world = Prepare(B);
        var clock = new FakeLandClock();
        var gone = false;
        var reading = new Around(world.Refs, async (argv, next) =>
        {
            if (argv is ["api", var path] && path == $"repos/{Slug}/git/ref/agent-locks/land/main" && clock.Now - FakeLandClock.Start >= 1200 && !gone)
            {
                gone = true;
                return new ProcessResult(1, "", "gh: Not Found (HTTP 404)", false); // released and re-taken at B between two reads
            }

            return await next();
        });

        var (exit, answer) = await Wait(reading, clock);

        Assert.Equal((3, "land-contended", B), (exit, Verdict(answer), answer["lock_sha"]!.GetValue<string>()));
        Assert.Empty(Swaps(world)); // B's watch restarted at 1200: 3900 > 3000
    }

    [Theory]
    [InlineData("gh: boom", "gh_failed")]
    [InlineData(null, "gh_timeout")]
    public async Task UnchangedSwapFailuresExitOnTheThirdPoll(string? stderr, string code)
    {
        var world = Prepare(B);
        world.Pulls(B, LandPull(12, "closed", true, sha: B));
        var failing = new Around(world.Refs, async (argv, next) =>
            IsSwap(argv) ? new ProcessResult(stderr is null ? -1 : 1, "", stderr ?? "", stderr is null) : await next());
        var clock = new FakeLandClock();

        var (exit, answer) = await Wait(failing, clock);

        Assert.Equal((1, "error", code), (exit, Verdict(answer), answer["error"]!.GetValue<string>()));
        Assert.Equal([TimeSpan.FromSeconds(120), TimeSpan.FromSeconds(120)], clock.Slept);
        Assert.Equal(new Dictionary<string, string> { [Ref] = B }, world.Refs.Refs());
    }

    [Fact]
    public async Task AWaiterWhoseHeadMovedStopsWithoutTouchingTheLock()
    {
        // Pull request 11 advances from A to C while the A-waiter sleeps and another process takes C.
        var world = Prepare(B);
        var moved = false;
        var clock = new FakeLandClock(elapsed =>
        {
            if (elapsed >= 120 && !moved)
            {
                moved = true;
                world.Pulls(A, LandPull(11, sha: C)); // A is still contained in pull request 11, whose head is now C
                world.Pulls(C, LandPull(11, sha: C));
                world.Refs.Set(Ref, C);
            }
        });

        var (exit, answer) = await Wait(world.Refs, clock);

        Assert.Equal((2, "error", "no_open_pr"), (exit, Verdict(answer), answer["error"]!.GetValue<string>()));
        Assert.Empty(Swaps(world));
        Assert.Equal(new Dictionary<string, string> { [Ref] = C }, world.Refs.Refs());
        Assert.Equal([TimeSpan.FromSeconds(120)], clock.Slept);
    }

    [Fact]
    public async Task AOneShotAcquireNeverSleeps()
    {
        var world = Prepare(B);
        var clock = new FakeLandClock();

        var (exit, answer) = await RunOneShot(world.Refs, clock);

        Assert.Equal((3, "held_by"), (exit, Verdict(answer)));
        Assert.Null(answer["waited_s"]);
        Assert.Empty(clock.Slept);
    }

    private static async Task<(int Exit, JsonObject Out)> RunOneShot(IGh gh, FakeLandClock clock)
    {
        var forge = new Forge(gh, NullLogger<Forge>.Instance);
        var command = new ForgeClaimCommand(new ForgeClaim(forge, new ClaimHost(_ => null, new StubLiveness())), NullLogger<ForgeClaimCommand>.Instance, land: new ForgeLand(forge, clock));
        var output = new StringWriter();
        var exit = await command.RunAsync(["land", "acquire", "--repo", Slug, "--branch", Branch, "--sha", A], output, Token);
        return (exit, (JsonObject)JsonNode.Parse(output.ToString())!);
    }

    [Fact]
    public async Task AFailedFirstReadIsAFailedPollThenAcquires()
    {
        var world = Prepare(null);
        var clock = new FakeLandClock();
        var backoff = new List<TimeSpan>();

        var (exit, answer) = await Wait(Outage(world.Refs, 1), clock, backoff);

        Assert.Equal((0, "acquired", A), (exit, Verdict(answer), answer["lock_sha"]!.GetValue<string>()));
        Assert.Equal([ForgeLand.Poll], clock.Slept);
        Assert.Empty(backoff); // the whole-verb retry never wraps --wait
    }

    [Fact]
    public async Task FirstReadsFailingEveryPollAreFatalOnTheThirdAndWriteNothing()
    {
        var world = Prepare(null);
        var clock = new FakeLandClock();
        var backoff = new List<TimeSpan>();

        var (exit, answer) = await Wait(Outage(world.Refs, -1), clock, backoff);

        Assert.Equal((1, "error", "gh_failed", true), (exit, Verdict(answer), answer["error"]!.GetValue<string>(), answer["transient"]!.GetValue<bool>()));
        Assert.Equal([ForgeLand.Poll, ForgeLand.Poll], clock.Slept);
        Assert.Empty(world.Refs.Refs());
        Assert.Empty(backoff);
    }

    [Fact]
    public async Task ATotalOutageOverALockedWaitRunsOnceNotWholeAgain()
    {
        var world = Prepare(B);
        var backoff = new List<TimeSpan>();

        var (exit, answer) = await Wait(Outage(world.Refs, -1), new FakeLandClock(), backoff);

        Assert.Equal((1, "error", true), (exit, Verdict(answer), answer["transient"]!.GetValue<bool>()));
        Assert.Empty(backoff);
    }

    [Fact]
    public async Task NoOpenPullRequestOnTheFirstReadStopsAtOnce()
    {
        var world = Prepare(null);
        world.Pulls(A);
        var clock = new FakeLandClock();

        var (exit, answer) = await Wait(world.Refs, clock);

        Assert.Equal((2, "error", "no_open_pr"), (exit, Verdict(answer), answer["error"]!.GetValue<string>()));
        Assert.Empty(clock.Slept);
    }

    [Fact]
    public async Task ALockRefreshedAtTheLargestGapOfATrainWaitIsNeverTakenOverAsIdle()
    {
        // Issue 971, D11: the holder refreshes its beat every 1320 s, for a whole wait of 50 minutes, and each beat it moves restarts the watch.
        var world = Prepare(B);
        var beats = 0;
        var clock = new FakeLandClock(elapsed =>
        {
            if (elapsed % 1320 == 0)
            {
                world.Refs.Set(ForgeLand.BeatRef(Branch), beats++ == 0 ? C : D);
            }
        });

        var (exit, answer) = await Wait(world.Refs, clock);

        Assert.Equal((3, "land-contended", 3000, B, 12), (exit, Verdict(answer), answer["waited_s"]!.GetValue<int>(), answer["lock_sha"]!.GetValue<string>(), answer["pr"]!.GetValue<int>()));
        Assert.Equal(2, beats);
        Assert.Empty(Swaps(world));
    }

    [Fact]
    public async Task TheIdleWatchCountsFromTheLastRefreshSeen()
    {
        // Unrefreshed the takeover is the poll at 2760; the refresh the poll at 120 saw moves the watch to 120, and the takeover to the poll at 2880.
        var world = Prepare(B);
        var clock = new FakeLandClock(elapsed =>
        {
            if (elapsed == 120)
            {
                world.Refs.Set(ForgeLand.BeatRef(Branch), C);
            }
        });

        var (exit, answer) = await Wait(world.Refs, clock);

        Assert.Equal((0, "acquired", "idle", 2880), (exit, Verdict(answer), answer["took_over"]!.GetValue<string>(), answer["waited_s"]!.GetValue<int>()));
    }

    [Fact]
    public async Task ConcurrentIdleStealersOneWins()
    {
        var world = Prepare(C);
        world.Pulls(B, LandPull(13, sha: B));
        var arrived = 0;
        var both = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var gh = new Around(world.Refs, async (argv, next) =>
        {
            if (!IsSwap(argv))
            {
                return await next();
            }

            if (Interlocked.Increment(ref arrived) == 2)
            {
                both.SetResult(); // both read the lock and judged it idle before either swaps it
            }

            await both.Task.WaitAsync(TimeSpan.FromSeconds(30), Token);
            return await next();
        });

        async Task<AcquireOutcome> Steal(string sha)
        {
            var forge = new Forge(gh, NullLogger<Forge>.Instance);
            var mine = await ForgeMarkers.CommitPullsAsync(forge, Slug, sha, Token);
            return await new ForgeLand(forge, new FakeLandClock()).AcquireOnceAsync(Slug, Branch, sha, mine, _ => Task.FromResult(ForgeRefsWorld.Node), null, Token, idle: (_, _) => Task.FromResult(true));
        }

        var outcomes = await Task.WhenAll(Steal(A), Steal(B));

        Assert.Equal(["acquired", "lost_to"], outcomes.Select(outcome => outcome.Verdict).Order());
        var winner = outcomes.Single(outcome => outcome.Verdict == "acquired");
        Assert.Equal("idle", winner.TookOver);
        Assert.Equal(new Dictionary<string, string> { [Ref] = winner.LockSha! }, world.Refs.Refs());
    }
}
