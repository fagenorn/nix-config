using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;
using Xunit;

namespace AgentTools.Claims.Tests;

/// <summary>The owner walk of the land lock's beater and keeper, ported from the owner tests of
/// <c>test_forge_land_lease</c> (removed Python): the answers of a fake <c>ps -o ppid=,lstart=,comm= -p &lt;pid&gt;</c>. One test sets the process's PATH,
/// as the owner-actions refresh tests do, so the class joins their collection and no two PATH changes run together.</summary>
[Collection(OwnerActionsWorld.Name)]
public sealed class LandOwnerTests
{
    private const string Started = "Thu Nov 26 07:28:26 2026";

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    /// <summary>A ps answering from <paramref name="table"/> {pid: (parent, command)}; this process's own line is added,
    /// its parent <paramref name="firstParent"/>. A pid the table lacks is exit 1 with no line, as ps answers.</summary>
    private sealed class FakePs(Dictionary<int, (int Parent, string Command)> table, int firstParent = 300, string lstart = Started)
    {
        public List<TimeSpan> Timeouts { get; } = [];

        public Task<ProcessResult> Run(IReadOnlyList<string> arguments, TimeSpan timeout, CancellationToken cancellationToken)
        {
            Assert.Equal(["-o", "ppid=,lstart=,comm=", "-p"], arguments.Take(3));
            Timeouts.Add(timeout);
            var pid = int.Parse(arguments[3]);
            if (pid == Environment.ProcessId)
            {
                return Task.FromResult(new ProcessResult(0, $"{firstParent,6} {lstart} dotnet\n", "", false));
            }

            return Task.FromResult(table.TryGetValue(pid, out var line)
                ? new ProcessResult(0, $"{line.Parent,6} {lstart} {line.Command}\n", "", false)
                : new ProcessResult(1, "", "", false));
        }
    }

    private static readonly Dictionary<int, (int, string)> Chain = new()
    {
        [300] = (200, "/bin/zsh"),
        [200] = (100, "-bash"),
        [100] = (50, "/usr/bin/claude"),
        [50] = (1, "/sbin/launchd"),
    };

    [Fact]
    public async Task TheOwnerIsTheNearestAncestorThatIsNotAShell()
    {
        var owner = await new LandOwner(new FakePs(Chain).Run).FindOwnerAsync(0, Token);

        Assert.Equal((100, Started), owner);
    }

    [Fact]
    public async Task TheOwnerAboveAStepProcessIsTheSessionThatRunsTheStep()
    {
        Dictionary<int, (int, string)> table = new()
        {
            [300] = (250, "python3"),
            [250] = (200, "/bin/zsh"),
            [200] = (100, "-bash"),
            [100] = (50, "/usr/bin/claude"),
            [50] = (1, "/sbin/launchd"),
        };
        var owner = new LandOwner(new FakePs(table).Run);

        Assert.Equal((100, Started), await owner.FindOwnerAsync(1, Token));
        Assert.Equal((300, Started), await owner.FindOwnerAsync(0, Token));
        Assert.Null(await new LandOwner(new FakePs(new() { [300] = (1, "python3") }).Run).FindOwnerAsync(1, Token));
    }

    [Fact]
    public async Task ThereIsNoOwnerWhenTheChainEndsAtInitOrPsKnowsNothing()
    {
        Assert.Null(await new LandOwner(new FakePs(new() { [300] = (1, "zsh") }).Run).FindOwnerAsync(0, Token));
        Assert.Null(await new LandOwner(new FakePs([]).Run).FindOwnerAsync(0, Token));
    }

    [Fact]
    public async Task ThereIsNoOwnerWhenPsDoesNotStartOrTimesOut()
    {
        Assert.Null(await new LandOwner((_, _, _) => throw new ProcessNotStarted("no ps")).FindOwnerAsync(0, Token));
        Assert.Null(await new LandOwner((_, _, _) => Task.FromResult(new ProcessResult(-1, "", "", true))).FindOwnerAsync(0, Token));
    }

    [Fact]
    public async Task TheWalkLooksThroughAtMostSixteenAncestors()
    {
        // 300..315 are the sixteen parents looked at; the first non-shell is at 315 or, one further, at 316
        Dictionary<int, (int, string)> near = Enumerable.Range(300, 15).ToDictionary(pid => pid, pid => (pid + 1, "zsh"));
        near[315] = (1, "claude");
        Dictionary<int, (int, string)> far = Enumerable.Range(300, 16).ToDictionary(pid => pid, pid => (pid + 1, "zsh"));
        far[316] = (1, "claude");

        Assert.Equal((315, Started), await new LandOwner(new FakePs(near).Run).FindOwnerAsync(0, Token));
        Assert.Null(await new LandOwner(new FakePs(far).Run).FindOwnerAsync(0, Token));
    }

    [Fact]
    public async Task PsIsAskedWithATenSecondTimeout()
    {
        var ps = new FakePs(Chain);

        await new LandOwner(ps.Run).FindOwnerAsync(0, Token);

        Assert.NotEmpty(ps.Timeouts);
        Assert.All(ps.Timeouts, timeout => Assert.Equal(TimeSpan.FromSeconds(10), timeout));
    }

    [Fact]
    public async Task AnOwnerIsAliveOnlyWhileItsPidRunsWithTheSameStart()
    {
        var owner = new LandOwner(new FakePs(new() { [100] = (50, "claude") }).Run);

        Assert.True(await owner.AliveAsync(100, Started, Token));
        Assert.False(await owner.AliveAsync(100, "Wed Nov 25 01:00:00 2026", Token));
        Assert.False(await owner.AliveAsync(101, Started, Token));
    }

    [Fact]
    public async Task ADoubleSpacedStartCompareEqualAfterTheWordsAreJoined()
    {
        var ps = new FakePs(new() { [100] = (50, "claude") }, lstart: "Mon Nov  2 07:28:26 2026");
        var owner = new LandOwner(ps.Run);
        Dictionary<int, (int, string)> chain = new() { [300] = (100, "zsh"), [100] = (50, "claude") };

        Assert.True(await owner.AliveAsync(100, "Mon Nov 2 07:28:26 2026", Token));
        Assert.Equal((100, "Mon Nov 2 07:28:26 2026"), await new LandOwner(new FakePs(chain, lstart: "Mon Nov  2 07:28:26 2026").Run).FindOwnerAsync(0, Token));
    }

    [Fact]
    public async Task AnOwnerWhosePsDidNotAnswerIsAliveAndOneWithNoStartIsNotChecked()
    {
        Assert.True(await new LandOwner((_, _, _) => throw new ProcessNotStarted("no ps")).AliveAsync(100, Started, Token));
        Assert.True(await new LandOwner((_, _, _) => Task.FromResult(new ProcessResult(-1, "", "", true))).AliveAsync(100, Started, Token));
        Assert.True(await new LandOwner((_, _, _) => Task.FromResult(new ProcessResult(2, "", "usage", false))).AliveAsync(100, Started, Token));
        Assert.True(await new LandOwner(new FakePs(new() { [100] = (50, "claude") }).Run).AliveAsync(100, null, Token));
    }

    [Fact]
    public async Task AnOwnerTheProbeFindsMissingIsGoneWhateverPsAnswers()
    {
        // AC2: ps that did not start, timed out or failed says nothing, but a pid that does not exist is gone (python's kill(pid, 0)).
        Assert.False(await new LandOwner((_, _, _) => throw new ProcessNotStarted("no ps"), _ => ProcessState.Missing).AliveAsync(100, Started, Token));
        Assert.False(await new LandOwner((_, _, _) => Task.FromResult(new ProcessResult(-1, "", "", true)), _ => ProcessState.Missing).AliveAsync(100, Started, Token));
        Assert.False(await new LandOwner((_, _, _) => Task.FromResult(new ProcessResult(2, "", "usage", false)), _ => ProcessState.Missing).AliveAsync(100, null, Token));
    }

    [Fact]
    public async Task AnOwnerTheProbeFindsAliveStillCountsAsAliveWhenPsSaysNothing()
    {
        Assert.True(await new LandOwner((_, _, _) => throw new ProcessNotStarted("no ps"), _ => ProcessState.Alive).AliveAsync(100, Started, Token));
        Assert.False(await new LandOwner(new FakePs(new() { [100] = (50, "claude") }, lstart: "Fri Nov 27 07:28:26 2026").Run, _ => ProcessState.Alive).AliveAsync(100, Started, Token));
    }

    [Fact]
    [global::System.Runtime.Versioning.UnsupportedOSPlatform("windows")]
    public async Task TheProductionPsIsRunFromPathAndNotFromAFixedDirectory()
    {
        var directory = Directory.CreateTempSubdirectory("ps-on-path-");
        var path = Environment.GetEnvironmentVariable("PATH");
        try
        {
            var fake = Path.Combine(directory.FullName, "ps");
            await File.WriteAllTextAsync(fake, "#!/bin/sh\necho \"found on path: $*\"\n", Token);
            File.SetUnixFileMode(fake, UnixFileMode.UserRead | UnixFileMode.UserWrite | UnixFileMode.UserExecute);
            Environment.SetEnvironmentVariable("PATH", $"{directory.FullName}{Path.PathSeparator}{path}");

            var done = await LandOwner.PsOnPath(new ProcessRunner(NullLogger<ProcessRunner>.Instance))(["-o", "ppid=", "-p", "1"], TimeSpan.FromSeconds(10), Token);

            Assert.Equal((0, "found on path: -o ppid= -p 1\n"), (done.ExitCode, done.Stdout));
        }
        finally
        {
            Environment.SetEnvironmentVariable("PATH", path);
            directory.Delete(recursive: true);
        }
    }
}
