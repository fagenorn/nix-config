using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;
using Xunit;
using static AgentTools.Claims.Tests.ForgeLandWorld;

namespace AgentTools.Claims.Tests;

/// <summary>forge-claim <c>land acquire</c>, one shot: the free lock created, the held one reported, the moved or closed one
/// swapped by compare-and-swap, and the swap's read-back. Ports AcquireTest, StaleDecisionTest.test_one_shot_acquire_never_takes_an_open_lock,
/// the acquire tests of CasTransportTest, ConcurrencyTest and ClockTest of the removed Python test_forge_land_lock. A wrong host clock
/// cannot be set here: the lock reads none, which <see cref="VerdictsReadNoClock"/> pins instead.</summary>
public sealed class ForgeLandAcquireTests
{
    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private static readonly TimeSpan Delay = TimeSpan.FromSeconds(1);

    // The forge's clock, in seconds, when the test begins: 2026-11-06T10:00:00Z.
    private const long Epoch = 1793959200;

    /// <summary>Runs <c>land &lt;action&gt;</c> over <paramref name="gh"/>, every sleep recorded by <paramref name="clock"/> and none taken.</summary>
    private static async Task<(int Exit, JsonObject Out)> Run(IGh gh, FakeLandClock clock, string action, string sha, CancellationToken cancellationToken)
    {
        var forge = new Forge(gh, NullLogger<Forge>.Instance);
        var command = new ForgeClaimCommand(
            new ForgeClaim(forge, new ClaimHost(_ => null, new StubLiveness())),
            NullLogger<ForgeClaimCommand>.Instance,
            (_, _) => Task.CompletedTask, // the command's transient-retry backoff, none taken
            land: new ForgeLand(forge, clock));
        var output = new StringWriter();
        var exit = await command.RunAsync(["land", action, "--repo", Slug, "--branch", Branch, "--sha", sha], output, cancellationToken);
        var lines = output.ToString().Split('\n', StringSplitOptions.RemoveEmptyEntries);
        return lines.Length == 1 ? (exit, (JsonObject)JsonNode.Parse(lines[0])!) : throw new InvalidOperationException(output.ToString());
    }

    private static Task<(int Exit, JsonObject Out)> Run(ForgeLandWorld world, string sha, CancellationToken cancellationToken) =>
        Run(world.Refs, new FakeLandClock(), "acquire", sha, cancellationToken);

    private static string Verdict(JsonObject answer) => answer["verdict"]!.GetValue<string>();

    private static bool IsSwap(IReadOnlyList<string> argv) =>
        argv.Count > 1 && argv[1] == "graphql" && argv.Any(part => part.Contains("updateRefs(", StringComparison.Ordinal));

    private static IReadOnlyList<IReadOnlyList<string>> Swaps(ForgeLandWorld world) => [.. world.Calls.Where(IsSwap)];

    private static JsonObject ClosedHolder(int number, string sha, bool merged = true) => LandPull(number, "closed", merged, sha: sha);

    /// <summary>The gh of a test that interposes on a call: <paramref name="around"/> gets the argv and the call that forwards
    /// it to <paramref name="inner"/>. Forwarded calls run one at a time, as the one real forge answers them.</summary>
    private sealed class Tap(IGh inner, Func<IReadOnlyList<string>, Func<Task<ProcessResult>>, Task<ProcessResult>>? around = null) : IGh
    {
        private readonly SemaphoreSlim gate = new(1);

        public async Task<ProcessResult> RunAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken)
        {
            async Task<ProcessResult> Next()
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
            }

            return around is null ? await Next() : await around(argv, Next);
        }
    }

    private static ProcessResult Failed(string stderr) => new(1, "", stderr, false);

    private static ProcessResult Lied() =>
        new(1, new JsonObject { ["data"] = new JsonObject { ["updateRefs"] = null }, ["errors"] = new JsonArray(new JsonObject { ["message"] = ForgeRefsWorld.Lie }) }.ToJsonString(), $"gh: {ForgeRefsWorld.Lie}\n", false);

    [Fact]
    public async Task AFreeLockIsAcquiredByCreate()
    {
        var world = new ForgeLandWorld();
        world.Pulls(A, LandPull(11, sha: A));

        var (exit, answer) = await Run(world, A, Token);

        Assert.Equal((0, "acquired", A, 11), (exit, Verdict(answer), answer["lock_sha"]!.GetValue<string>(), answer["pr"]!.GetValue<int>()));
        Assert.Null(answer["took_over"]);
        Assert.Equal(new Dictionary<string, string> { [Ref] = A }, world.Refs.Refs());
        Assert.Empty(Swaps(world));
    }

    [Fact]
    public async Task AOneShotAcquireOfAFreeLockIsNotQueuedBehindAWaiter()
    {
        // The registration of a waiting pull request 13 is alive; a one-shot acquire is a create on a free lock and keeps it.
        var world = new ForgeLandWorld();
        world.Pulls(A, LandPull(11, sha: A));
        var waiter = $"refs/agent-locks/land-wait/main/{Epoch - 100}-13-{Epoch}";
        await world.Forge.PostAllowingAsync($"repos/{Slug}/git/refs", [KeyValuePair.Create("ref", waiter), KeyValuePair.Create("sha", D)], [], Token);
        world.Refs.Scripted.Respond(ForgeClaimWorld.Now, stdout: "HTTP/2.0 200 OK\r\nDate: Fri, 06 Nov 2026 10:00:00 GMT\r\n\r\n{}");
        var before = world.Calls.Count;

        var (exit, answer) = await Run(world, A, Token);

        Assert.Equal((0, "acquired", A), (exit, Verdict(answer), answer["lock_sha"]!.GetValue<string>()));
        Assert.False(answer.ContainsKey("position"));
        Assert.False(answer.ContainsKey("ahead"));
        Assert.Equal(2, world.Calls.Count - before); // eligibility and the create
        Assert.Empty(world.Reads(ForgeClaimWorld.Now));
        Assert.Equal(new Dictionary<string, string> { [Ref] = A, [waiter] = D }, world.Refs.Refs());
    }

    [Fact]
    public async Task AnOwnShaIsAlreadyHeld()
    {
        var world = new ForgeLandWorld(A);
        world.Pulls(A, LandPull(11, sha: A));

        var (exit, answer) = await Run(world, A, Token);

        Assert.Equal((0, "already_held"), (exit, Verdict(answer)));
        Assert.Empty(Swaps(world));
    }

    [Fact]
    public async Task AnOpenLockIsHeldByWithTheDerivedHolder()
    {
        var world = new ForgeLandWorld(B);
        world.Pulls(A, LandPull(11, sha: A));
        world.Pulls(B, LandPull(12, sha: B));
        world.Closing(12, 7);
        world.Claimed(7, Other);

        var (exit, answer) = await Run(world, A, Token);

        Assert.Equal((3, "held_by", B, 12, Other), (exit, Verdict(answer), answer["lock_sha"]!.GetValue<string>(), answer["pr"]!.GetValue<int>(), answer["by"]!.GetValue<string>()));
        Assert.Equal(new Dictionary<string, string> { [Ref] = B }, world.Refs.Refs());
        Assert.Empty(Swaps(world));
    }

    [Fact]
    public async Task ALockWithoutAPullRequestIsHeldBy()
    {
        var world = new ForgeLandWorld(B);
        world.Pulls(A, LandPull(11, sha: A));
        world.Pulls(B);

        var (exit, answer) = await Run(world, A, Token);

        Assert.Equal((3, "held_by"), (exit, Verdict(answer)));
        Assert.Null(answer["pr"]);
        Assert.Null(answer["by"]);
        Assert.Empty(Swaps(world));
    }

    [Fact]
    public async Task NoOpenPullRequestWritesNothing()
    {
        JsonObject[][] rows = [[], [LandPull(11, baseRef: "dev")], [LandPull(11, "closed", true)], [LandPull(11, sha: B)]];
        foreach (var prs in rows)
        {
            var world = new ForgeLandWorld();
            world.Pulls(A, prs);

            var (exit, answer) = await Run(world, A, Token);

            Assert.Equal((2, "error", "no_open_pr"), (exit, Verdict(answer), answer["error"]!.GetValue<string>()));
            Assert.Equal($"no open pull request on {Branch} has head {A}", answer["detail"]!.GetValue<string>());
            Assert.Empty(world.Writes());
        }
    }

    [Fact]
    public async Task TheSamePullRequestWithANewHeadMovesTheLock()
    {
        var world = new ForgeLandWorld(B);
        world.Pulls(A, LandPull(11, sha: A));
        world.Pulls(B, LandPull(11, sha: A));

        var (exit, answer) = await Run(world, A, Token);

        Assert.Equal((0, "moved", A), (exit, Verdict(answer), answer["lock_sha"]!.GetValue<string>()));
        Assert.Equal(new Dictionary<string, string> { [Ref] = A }, world.Refs.Refs());
        var swap = Assert.Single(Swaps(world));
        Assert.Equal([$"before={B}", $"after={A}"], [swap[^3], swap[^1]]);
    }

    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public async Task AMergedOrClosedLockIsTakenOver(bool merged)
    {
        var world = new ForgeLandWorld(B);
        world.Pulls(A, LandPull(11, sha: A));
        world.Pulls(B, ClosedHolder(12, B, merged));

        var (exit, answer) = await Run(world, A, Token);

        Assert.Equal((0, "acquired", "closed"), (exit, Verdict(answer), answer["took_over"]!.GetValue<string>()));
        Assert.Equal(new Dictionary<string, string> { [Ref] = A }, world.Refs.Refs());
    }

    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public async Task AClosedHolderTheCommitLookupDoesNotListIsTakenOver(bool merged)
    {
        // Squash or rebase merges and closed pull requests leave the head outside the default branch.
        var world = new ForgeLandWorld(B);
        world.Pulls(A, LandPull(11, sha: A));
        world.Pulls(B, ClosedHolder(12, B, merged));

        var (statusExit, status) = await world.Land("status", A, Token);
        Assert.Equal((0, "stale", 12), (statusExit, Verdict(status), status["pr"]!.GetValue<int>()));

        var (exit, answer) = await Run(world, A, Token);

        Assert.Equal((0, "acquired", "closed"), (exit, Verdict(answer), answer["took_over"]!.GetValue<string>()));
        Assert.Equal(new Dictionary<string, string> { [Ref] = A }, world.Refs.Refs());
    }

    [Fact]
    public async Task AHolderListedByTheCommitLookupNeedsNoClosedListing()
    {
        var world = new ForgeLandWorld(B);
        world.Pulls(A, LandPull(11, sha: A));
        world.PullsByCommit(B, ClosedHolder(12, B));

        var (exit, answer) = await Run(world, A, Token);

        Assert.Equal((0, "acquired", "closed"), (exit, Verdict(answer), answer["took_over"]!.GetValue<string>()));
        Assert.DoesNotContain(world.Calls, call => call.Any(part => part.Contains("state=closed", StringComparison.Ordinal)));
    }

    [Fact]
    public async Task ALyingCasIsClassifiedByTheReRead()
    {
        // The swap applies and still reports the forge's generic failure.
        var applied = new ForgeLandWorld(B);
        applied.Pulls(A, LandPull(11, sha: A));
        applied.Pulls(B, ClosedHolder(12, B));
        var lyingToTheCaller = new Tap(applied.Refs, async (argv, next) =>
        {
            var answer = await next();
            return IsSwap(argv) ? Lied() : answer;
        });

        var (exit, answer) = await Run(lyingToTheCaller, new FakeLandClock(), "acquire", A, Token);

        Assert.Equal((0, "acquired", "closed", A), (exit, Verdict(answer), answer["took_over"]!.GetValue<string>(), answer["lock_sha"]!.GetValue<string>()));
        Assert.Equal(new Dictionary<string, string> { [Ref] = A }, applied.Refs.Refs());

        // Another host took the lock right after the swap: the re-read shows a third sha.
        var raced = new ForgeLandWorld(B);
        raced.Pulls(A, LandPull(11, sha: A));
        raced.Pulls(B, ClosedHolder(12, B));
        raced.Pulls(C, LandPull(13, sha: C));
        var lyingThenTaken = new Tap(raced.Refs, async (argv, next) =>
        {
            var reply = await next();
            if (!IsSwap(argv))
            {
                return reply;
            }

            await Steal(raced, argv, A, C);
            return Lied();
        });
        var clock = new FakeLandClock();

        var (lostExit, lost) = await Run(lyingThenTaken, clock, "acquire", A, Token);

        Assert.Equal((3, "lost_to", C, 13), (lostExit, Verdict(lost), lost["lock_sha"]!.GetValue<string>(), lost["pr"]!.GetValue<int>()));
        Assert.Empty(clock.Slept);
        Assert.Equal(new Dictionary<string, string> { [Ref] = C }, raced.Refs.Refs());
    }

    [Fact]
    public async Task ASuccessfulCasWithAStaleReadBackAnswersMoved()
    {
        var world = new ForgeLandWorld(B);
        world.Pulls(A, LandPull(11, sha: A));
        world.Pulls(B, LandPull(11, sha: A));
        var clock = new FakeLandClock();

        var (exit, answer) = await Run(StaleAfterSwap(world, B, 2), clock, "acquire", A, Token);

        Assert.Equal((0, "moved", A), (exit, Verdict(answer), answer["lock_sha"]!.GetValue<string>()));
        Assert.Equal(new Dictionary<string, string> { [Ref] = A }, world.Refs.Refs());
        Assert.Single(Swaps(world));
        Assert.Equal(new[] { Delay, Delay }, clock.Slept);
    }

    [Fact]
    public async Task AReadBackThatStaysStalePastTheRetriesIsLostTo()
    {
        var world = new ForgeLandWorld(B);
        world.Pulls(A, LandPull(11, sha: A));
        world.Pulls(B, LandPull(11, sha: A));
        var clock = new FakeLandClock();

        var (exit, answer) = await Run(StaleAfterSwap(world, B, 20), clock, "acquire", A, Token);

        Assert.Equal((3, "lost_to", B), (exit, Verdict(answer), answer["lock_sha"]!.GetValue<string>()));
        Assert.Equal(ForgeLand.ReadbackRetries, clock.Slept.Count);
    }

    [Fact]
    public async Task AReadBackNamingAThirdShaIsLostToWithoutARetry()
    {
        var world = new ForgeLandWorld(B);
        world.Pulls(A, LandPull(11, sha: A));
        world.Pulls(B, LandPull(11, sha: A));
        world.Pulls(C, LandPull(12, sha: C));
        var racing = new Tap(world.Refs, async (argv, next) =>
        {
            var reply = await next();
            if (IsSwap(argv))
            {
                await Steal(world, argv, A, C); // another host took the lock after our swap
            }

            return reply;
        });
        var clock = new FakeLandClock();

        var (exit, answer) = await Run(racing, clock, "acquire", A, Token);

        Assert.Equal((3, "lost_to", C), (exit, Verdict(answer), answer["lock_sha"]!.GetValue<string>()));
        Assert.Empty(clock.Slept);
    }

    [Fact]
    public async Task AFailedCasOnAnUnchangedLockIsAForgeError()
    {
        foreach (var (failure, code) in new (ProcessResult, string)[] { (Failed("gh: Server Error"), "gh_failed"), (new ProcessResult(-1, "", "", true), "gh_timeout") })
        {
            var world = new ForgeLandWorld(B);
            world.Pulls(A, LandPull(11, sha: A));
            world.Pulls(B, ClosedHolder(12, B));

            var (exit, answer) = await Run(new Tap(world.Refs, (argv, next) => IsSwap(argv) ? Task.FromResult(failure) : next()), new FakeLandClock(), "acquire", A, Token);

            Assert.Equal((1, "error", code), (exit, Verdict(answer), answer["error"]!.GetValue<string>()));
            Assert.Equal(new Dictionary<string, string> { [Ref] = B }, world.Refs.Refs());
        }
    }

    [Fact]
    public async Task AnUnappliedCasKeepsItsTransportClass()
    {
        (ProcessResult Failure, string Code, bool Transient)[] rows =
        [
            (Failed("gh: Bad Gateway (HTTP 502)"), "gh_failed", true),
            (new ProcessResult(-1, "", "", true), "gh_timeout", true),
            (Failed("gh: Forbidden (HTTP 403)"), "gh_failed", false),
        ];
        foreach (var (failure, code, transient) in rows)
        {
            var world = new ForgeLandWorld(B);
            world.Pulls(A, LandPull(11, sha: A));
            world.Pulls(B, ClosedHolder(12, B));

            var (exit, answer) = await Run(new Tap(world.Refs, (argv, next) => IsSwap(argv) ? Task.FromResult(failure) : next()), new FakeLandClock(), "acquire", A, Token);

            Assert.Equal((1, code, transient), (exit, answer["error"]!.GetValue<string>(), answer["transient"]!.GetValue<bool>()));
            Assert.Equal(new Dictionary<string, string> { [Ref] = B }, world.Refs.Refs());
        }
    }

    [Fact]
    public async Task AOneShotAcquireNeverTakesAnOpenLock()
    {
        var world = new ForgeLandWorld(B);
        world.Pulls(A, LandPull(11, sha: A));
        world.Pulls(B, LandPull(12, sha: B));

        var (exit, answer) = await Run(world, A, Token);

        Assert.Equal((3, "held_by"), (exit, Verdict(answer)));
        Assert.Empty(Swaps(world));
        Assert.DoesNotContain(world.Calls, call => call.Any(part => new[] { "check-runs", "/reviews", "/activity", "rate_limit" }.Any(word => part.Contains(word, StringComparison.Ordinal))));
    }

    [Fact]
    public async Task RacingAcquiresLeaveOneHolder()
    {
        var world = new ForgeLandWorld();
        world.Pulls(A, LandPull(11, sha: A));
        world.Pulls(B, LandPull(12, sha: B));
        var arrived = 0;
        var both = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var gh = new Tap(world.Refs, async (argv, next) =>
        {
            if (!(argv.Count > 3 && argv[1] == "-X" && argv[2] == "POST" && argv[3] == $"repos/{Slug}/git/refs"))
            {
                return await next();
            }

            if (Interlocked.Increment(ref arrived) == 2)
            {
                both.SetResult(); // both callers are at the create of the free lock before either is answered
            }

            await both.Task.WaitAsync(TimeSpan.FromSeconds(30), Token);
            return await next();
        });

        var results = await Task.WhenAll(Run(gh, new FakeLandClock(), "acquire", A, Token), Run(gh, new FakeLandClock(), "acquire", B, Token));

        Assert.Equal(2, arrived);
        Assert.Equal(new[] { (0, "acquired"), (3, "held_by") }, results.Select(result => (result.Exit, Verdict(result.Out))).Order());
        var winner = results.First(result => result.Exit == 0).Out["sha"]!.GetValue<string>();
        Assert.Equal(new Dictionary<string, string> { [Ref] = winner }, world.Refs.Refs());
    }

    [Fact]
    public async Task TwoStealersOfAMergedLockOneWins()
    {
        var world = new ForgeLandWorld(C);
        world.Pulls(A, LandPull(11, sha: A));
        world.Pulls(B, LandPull(12, sha: B));
        world.Pulls(C, ClosedHolder(10, C));
        var arrived = 0;
        var both = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var gh = new Tap(world.Refs, async (argv, next) =>
        {
            if (!IsSwap(argv))
            {
                return await next();
            }

            if (Interlocked.Increment(ref arrived) == 2)
            {
                both.SetResult(); // both read the merged lock before either swaps it
            }

            await both.Task.WaitAsync(TimeSpan.FromSeconds(30), Token);
            return await next();
        });

        var results = await Task.WhenAll(Run(gh, new FakeLandClock(), "acquire", A, Token), Run(gh, new FakeLandClock(), "acquire", B, Token));

        Assert.Equal(new[] { (0, "acquired"), (3, "lost_to") }, results.Select(result => (result.Exit, Verdict(result.Out))).Order());
        var winner = results.First(result => result.Exit == 0).Out;
        var loser = results.First(result => result.Exit == 3).Out;
        Assert.Equal(new Dictionary<string, string> { [Ref] = winner["sha"]!.GetValue<string>() }, world.Refs.Refs());
        Assert.Equal(winner["sha"]!.GetValue<string>(), loser["lock_sha"]!.GetValue<string>());
        Assert.Equal(2, Swaps(world).Count);
    }

    [Theory]
    [InlineData("acquire", null, 0, "acquired")]
    [InlineData("acquire", "b", 3, "held_by")]
    [InlineData("acquire", "bc", 0, "acquired")]
    [InlineData("status", "b", 0, "held_by")]
    [InlineData("status", "bc", 0, "stale")]
    public async Task VerdictsReadNoClock(string action, string? lockKind, int expectedExit, string verdict)
    {
        // `b` is an open holder at B, `bc` a merged one: the verdicts are the Python's under a wrong host clock because no clock is read.
        var world = new ForgeLandWorld(lockKind is null ? null : B);
        world.Pulls(A, LandPull(11, sha: A));
        if (lockKind is not null)
        {
            world.Pulls(B, lockKind == "b" ? LandPull(12, sha: B) : ClosedHolder(12, B));
        }

        var (exit, answer) = await Run(world.Refs, new FakeLandClock(), action, A, Token);

        Assert.Equal((expectedExit, verdict), (exit, Verdict(answer)));
        Assert.DoesNotContain(world.Calls, call => call.Any(part => part.Contains("rate_limit", StringComparison.Ordinal)));
    }

    /// <summary>Another host swaps the lock from <paramref name="before"/> to <paramref name="after"/>: the same <c>updateRefs</c>
    /// as <paramref name="swap"/> (its query, repository and ref), sent straight to the world.</summary>
    private static async Task Steal(ForgeLandWorld world, IReadOnlyList<string> swap, string before, string after)
    {
        string[] taken = ["api", "graphql", "-f", swap[3], "-f", swap[5], "-f", swap[7], "-f", $"before={before}", "-f", $"after={after}"];
        var reply = await world.Refs.RunAsync(taken, CancellationToken.None);
        Assert.Equal(0, reply.ExitCode);
    }

    /// <summary>The gh of read-after-write lag: once the swap applied, the next <paramref name="reads"/> reads of the lock show <paramref name="stale"/>.</summary>
    private static Tap StaleAfterSwap(ForgeLandWorld world, string stale, int reads)
    {
        var swapped = false;
        var left = reads;
        return new Tap(world.Refs, async (argv, next) =>
        {
            var reply = await next();
            if (IsSwap(argv))
            {
                swapped = true;
            }
            else if (swapped && left > 0 && argv is ["api", var path] && path == $"repos/{Slug}/git/ref/agent-locks/land/main")
            {
                left--;
                return new ProcessResult(0, new JsonObject { ["ref"] = Ref, ["object"] = new JsonObject { ["sha"] = stale, ["type"] = "commit" } }.ToJsonString(), "", false);
            }

            return reply;
        });
    }
}
