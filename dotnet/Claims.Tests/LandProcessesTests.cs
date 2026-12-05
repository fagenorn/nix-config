using AgentTools.System;
using Xunit;

namespace AgentTools.Claims.Tests;

/// <summary>The production land processes outside replay: the beater and the keeper start <c>forge-claim</c> through the one
/// detached start, owned by the session ps finds. Ports <c>_spawn</c> and <c>_start_keeper</c> of
/// <c>python/agent_tools/claims/forge_land_lock.py</c>: the keeper swallows a failed start, the beater does not.</summary>
public sealed class LandProcessesTests
{
    private const string Started = "Thu Nov 26 07:28:26 2026";

    // This process's own line (its parent is 300, a zsh) and the recorded chain above it: zsh -> -bash -> claude -> launchd.
    private static readonly Dictionary<int, (int Parent, string Command)> Chain = new()
    {
        [Environment.ProcessId] = (300, "dotnet"),
        [300] = (200, "/bin/zsh"),
        [200] = (100, "-bash"),
        [100] = (50, "/usr/bin/claude"),
        [50] = (1, "/sbin/launchd"),
    };

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private static readonly string[] Hold = ["land", "hold", "--repo", "octo/widgets", "--branch", "main", "--sha", "abc", "--seconds", "3000"];

    private static Task<ProcessResult> Ps(IReadOnlyList<string> arguments, TimeSpan timeout, CancellationToken cancellationToken) =>
        Task.FromResult(Chain.TryGetValue(int.Parse(arguments[3]), out var line)
            ? new ProcessResult(0, $"{line.Parent,6} {Started} {line.Command}\n", "", false)
            : new ProcessResult(1, "", "", false));

    private sealed class Starts(Func<int>? answer = null)
    {
        public List<IReadOnlyList<string>> Argvs { get; } = [];

        public int Start(IReadOnlyList<string> argv)
        {
            Argvs.Add(argv);
            return answer?.Invoke() ?? 9001;
        }
    }

    [Fact]
    public async Task OutsideReplayABeaterStartsOnceThroughTheDetachedStartWithTheOwnerPsFound()
    {
        var starts = new Starts();
        var processes = new LandProcesses(_ => null, Ps, starts.Start);

        var pid = await processes.StartBeaterAsync(Hold, Token);

        Assert.Equal(9001, pid);
        Assert.Equal(["forge-claim", .. Hold, "--owner", "100", "--owner-start", Started], Assert.Single(starts.Argvs));
    }

    [Fact]
    public async Task AKeeperStartedFromAStepIsOwnedByTheSessionAboveTheStep()
    {
        Dictionary<int, (int, string)> table = new(Chain) { [300] = (250, "python3"), [250] = (200, "/bin/zsh") };
        var starts = new Starts();
        var processes = new LandProcesses(
            _ => null,
            (arguments, _, _) => Task.FromResult(table.TryGetValue(int.Parse(arguments[3]), out var line)
                ? new ProcessResult(0, $"{line.Item1,6} {Started} {line.Item2}\n", "", false)
                : new ProcessResult(1, "", "", false)),
            starts.Start);
        string[] keep = ["land", "keep", "--repo", "octo/widgets", "--branch", "main", "--sha", "abc", "--pr", "11", "--since", "5", "--seconds", "600"];

        Assert.Equal(9001, await processes.StartKeeperAsync(keep, fromStep: true, Token));

        Assert.Equal(["forge-claim", .. keep, "--owner", "100", "--owner-start", Started], Assert.Single(starts.Argvs));
    }

    [Fact]
    public async Task ABeaterWithNoOwnerFoundStartsWithNoOwnerOptions()
    {
        var starts = new Starts();
        var processes = new LandProcesses(_ => null, (_, _, _) => throw new ProcessNotStarted("no ps"), starts.Start);

        await processes.StartBeaterAsync(Hold, Token);

        Assert.Equal(["forge-claim", .. Hold], Assert.Single(starts.Argvs));
    }

    [Fact]
    public async Task AFailedStartIsThrownByTheBeaterAndAnsweredNullByTheKeeper()
    {
        var processes = new LandProcesses(_ => null, Ps, _ => throw new ProcessNotStarted("forge-claim: not found or not executable"));
        var io = new LandProcesses(_ => null, Ps, _ => throw new IOException("log"));

        await Assert.ThrowsAsync<ProcessNotStarted>(() => processes.StartBeaterAsync(Hold, Token));
        await Assert.ThrowsAsync<IOException>(() => io.StartBeaterAsync(Hold, Token));
        Assert.Null(await processes.StartKeeperAsync(["land", "keep"], fromStep: false, Token));
        Assert.Null(await io.StartKeeperAsync(["land", "keep"], fromStep: false, Token));
    }

    [Fact]
    public async Task ACancellationDuringTheOwnerSearchStartsNothing()
    {
        using var cancel = new CancellationTokenSource();
        var starts = new Starts();
        var processes = new LandProcesses(
            _ => null,
            (arguments, timeout, token) =>
            {
                cancel.Cancel(); // the command is cancelled while a ps runs, and that ps still answers
                return Ps(arguments, timeout, token);
            },
            starts.Start);

        await Assert.ThrowsAnyAsync<OperationCanceledException>(() => processes.StartBeaterAsync(Hold, cancel.Token));
        await Assert.ThrowsAnyAsync<OperationCanceledException>(() => processes.StartKeeperAsync(["land", "keep"], fromStep: false, cancel.Token));

        Assert.Empty(starts.Argvs);
    }

    [Fact]
    public async Task AnOwnerTheProbeFindsMissingIsGoneEvenWhenPsCannotBeRun()
    {
        var processes = new LandProcesses(_ => null, (_, _, _) => throw new ProcessNotStarted("no ps"), null, _ => ProcessState.Missing);

        Assert.False(await processes.OwnerAliveAsync(100, Started, Token));
    }
}
