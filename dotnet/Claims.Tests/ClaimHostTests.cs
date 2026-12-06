using AgentTools.Claims;
using Xunit;
using static AgentTools.Claims.Tests.ForgeClaimWorld;

namespace AgentTools.Claims.Tests;

/// <summary>The production <see cref="ClaimHost"/> over a fake machine: a directory tree for home, registry, <c>/proc</c> and the
/// machine id, and a script for the programs it runs. A session reads gone only on the proof <c>claim_takeover</c> demands.</summary>
public sealed class ClaimHostTests : IDisposable
{
    private const string Sprint = "0123456789abcdef";
    private const string Caller = "caller-1";
    private const string Domain = "linux:abc123:pid:[4026531836]";
    private const int CallerPid = 500;

    private readonly string root = Directory.CreateTempSubdirectory("claim-host-").FullName;
    private readonly Dictionary<string, string?> environment = new()
    {
        ["CLAUDE_CODE_SESSION_ID"] = Caller,
        ["CONSOLE_SPRINT_ID"] = Sprint,
    };

    public ClaimHostTests()
    {
        Directory.CreateDirectory(Path.Combine(Proc, "self", "ns"));
        File.WriteAllText(Path.Combine(Proc, "self", "stat"), "1 (self) S");
        File.CreateSymbolicLink(Path.Combine(Proc, "self", "ns", "pid"), "pid:[4026531836]");
        File.WriteAllText(MachineId, "abc123\n");
        Register("caller", Caller, "/w/caller", CallerPid, "1000");
        Process(CallerPid, 1, 1000);
    }

    private string Proc => Path.Combine(root, "proc");

    private string MachineId => Path.Combine(root, "machine-id");

    private string Home => Path.Combine(root, "home");

    public void Dispose() => Directory.Delete(root, recursive: true);

    private ClaimHost Host(Func<string, IReadOnlyList<string>, string?>? run = null, int ownPid = 600, Func<int, ProcessState>? probe = null) =>
        new(
            name => environment.GetValueOrDefault(name),
            new SessionRegistry(
                new HostSystem { Home = Home, Proc = Proc, MachineId = MachineId, OwnPid = ownPid, Probe = probe ?? (_ => ProcessState.Missing) },
                name => environment.GetValueOrDefault(name)),
            run ?? ((_, _) => null));

    private void Register(string file, string session, string cwd, int pid, string? start, string? domain = Domain, string directory = ".claude/sessions")
    {
        var folder = Path.Combine(Home, directory);
        Directory.CreateDirectory(folder);
        var fields = new List<string> { $"\"sessionId\":\"{session}\"", $"\"cwd\":\"{cwd}\"", $"\"pid\":{pid}" };
        if (start is not null)
        {
            fields.Add($"\"procStart\":\"{start}\"");
        }

        if (domain is not null)
        {
            fields.Add($"\"pidDomain\":\"{domain}\"");
        }

        File.WriteAllText(Path.Combine(folder, file + ".json"), "{" + string.Join(",", fields) + "}");
    }

    // /proc/<pid>/stat: the fields after the name are the state, the parent, then fifteen zeros and the start time at index 19.
    private void Process(int pid, int parent, long start)
    {
        Directory.CreateDirectory(Path.Combine(Proc, pid.ToString()));
        File.WriteAllText(Path.Combine(Proc, pid.ToString(), "stat"), $"{pid} (a b) c) S {parent} {string.Join(" ", Enumerable.Repeat("0", 17))} {start} 0 0");
    }

    private static Marker Claim(string host, params KeyValuePair<string, string>[] fields) =>
        new(
            12,
            "claim",
            [KeyValuePair.Create("issue", "7"), KeyValuePair.Create("holder", $"{host}/session-other"), KeyValuePair.Create("sprint", Sprint), KeyValuePair.Create("session", "other-1"), .. fields],
            "",
            DateTimeOffset.UnixEpoch);

    private static Marker Recording(string host, string pid = "4242", string start = "99") =>
        Claim(host, KeyValuePair.Create("pid", pid), KeyValuePair.Create("pstart", start));

    [Fact]
    public void TheHostAnswersHolderLivenessFromTheLivenessItWasGiven()
    {
        var liveness = new StubLiveness
        {
            Session = SessionReading.Gone,
            Fields = new Dictionary<string, string> { ["pid"] = "7" },
            Held = true,
        };
        Directory.Delete(Path.Combine(Home, ".claude"), recursive: true); // no registry tree under any home
        var host = new ClaimHost(name => environment.GetValueOrDefault(name), liveness);

        Assert.Equal(SessionReading.Gone, host.SessionReading("other-1", Caller, 4242, "99"));
        Assert.Equal(new Dictionary<string, string> { ["pid"] = "7" }, host.ProcessFields("mbp/session-caller"));
        Assert.True(host.WorktreeHeld("/w/topic", Caller));
    }

    [Fact]
    public void AHolderWhoseRecordedProcessIsGoneIsTakenOverThroughTheProductionHost()
    {
        var host = Host();

        Assert.Equal(SessionReading.Gone, host.SessionReading("other-1", Caller, 4242, "99"));
        Assert.True(ClaimTakeover.Qualifies(Recording(host.ThisHost), host));
    }

    [Fact]
    public async Task AcquireTakesOverAGoneHoldersClaimThroughTheProductionHost()
    {
        var host = Host();
        var holder = $"{host.ThisHost}/session-other";
        var world = new ForgeClaimWorld(
            ForgeClaimWorld.Claim(5, holder, KeyValuePair.Create("session", "other-1"), KeyValuePair.Create("sprint", Sprint), KeyValuePair.Create("pid", "4242"), KeyValuePair.Create("pstart", "99")));

        var (result, exit) = await new ForgeClaim(world.Forge, host).RunAsync(new AcquireRequest(Slug, Issue, Me, null), TestContext.Current.CancellationToken);

        Assert.Equal((0, "acquired"), (exit, result.Verdict));
        Assert.Equal((global::System.Numerics.BigInteger)5, result.Acquire!.Takeover!.Claim);
        Assert.Equal(holder, result.Acquire.Takeover.Holder);
        var live = Assert.Single(world.Live());
        Assert.Contains("took=5", live.Body);
        Assert.Contains($"session={Caller}", live.Body);
        Assert.Contains("pid=500", live.Body); // the claim records the caller's own running process
    }

    [Fact]
    public void AHolderWhoseRecordedProcessStillRunsIsNotTakenOver()
    {
        Process(4242, 1, 99);
        var host = Host();

        Assert.Equal(SessionReading.Running, host.SessionReading("other-1", Caller, 4242, "99"));
        Assert.False(ClaimTakeover.Qualifies(Recording(host.ThisHost), host));
    }

    [Fact]
    public void ARecycledPidWithAnotherStartTimeReadsGone()
    {
        Process(4242, 1, 12345);

        Assert.Equal(SessionReading.Gone, Host().SessionReading("other-1", Caller, 4242, "99"));
    }

    [Fact]
    public void ARecordNamingTheHoldersSessionThatStillRunsKeepsTheClaim()
    {
        Register("other", "other-1", "/w/other", 4300, "7");
        Process(4300, 1, 7);

        Assert.Equal(SessionReading.Running, Host().SessionReading("other-1", Caller, 4242, "99"));
    }

    [Fact]
    public void ACallerWithNoRunningRecordOfItsOwnProvesNothing()
    {
        Directory.Delete(Path.Combine(Proc, CallerPid.ToString()), recursive: true);

        Assert.Equal(SessionReading.Unreadable, Host().SessionReading("other-1", Caller, 4242, "99"));
    }

    [Theory]
    [InlineData("not json")]
    [InlineData("{\"sessionId\":\"x\",\"cwd\":\"/w\",\"pid\":true}")]
    [InlineData("{\"sessionId\":\"x\",\"cwd\":\"/w\",\"pid\":1,\"pid\":2}")]
    [InlineData("{\"sessionId\":\"x\",\"cwd\":\"\",\"pid\":1}")]
    public void ARegistryThatCannotBeReadWholeProvesNothing(string record)
    {
        File.WriteAllText(Path.Combine(Home, ".claude", "sessions", "broken.json"), record);

        Assert.Equal(SessionReading.Unreadable, Host().SessionReading("other-1", Caller, 4242, "99"));
    }

    [Fact]
    public void ARegistryEntryThatIsASymlinkProvesNothing()
    {
        var target = Path.Combine(root, "target.json");
        File.WriteAllText(target, "{}");
        File.CreateSymbolicLink(Path.Combine(Home, ".claude", "sessions", "link.json"), target);

        Assert.Equal(SessionReading.Unreadable, Host().SessionReading("other-1", Caller, 4242, "99"));
    }

    [Fact]
    public void ARecordOfAnotherPidDomainIsUnreadable()
    {
        Register("foreign", "other-1", "/w/other", 4300, "7", domain: "linux:other:pid:[1]");

        Assert.Equal(SessionReading.Unreadable, Host().SessionReading("other-1", Caller, 4242, "99"));
    }

    [Fact]
    public void ProfileRegistriesUnderTheAccountsRootAreRead()
    {
        environment["CLAUDE_ACCOUNTS_DIR"] = Path.Combine(root, "accounts");
        Directory.CreateDirectory(Path.Combine(root, "accounts", "profiles", "p1", "sessions"));
        File.WriteAllText(
            Path.Combine(root, "accounts", "profiles", "p1", "sessions", "o.json"),
            $"{{\"sessionId\":\"other-1\",\"cwd\":\"/w/o\",\"pid\":4300,\"procStart\":\"7\",\"pidDomain\":\"{Domain}\"}}");
        Process(4300, 1, 7);

        Assert.Equal(SessionReading.Running, Host().SessionReading("other-1", Caller, 4242, "99"));
    }

    [Fact]
    public void WithoutAProcessFileSystemTheProbeDecides()
    {
        File.Delete(Path.Combine(Proc, "self", "stat"));
        var alive = new HashSet<int> { CallerPid };

        Assert.Equal(SessionReading.Gone, Host(probe: pid => alive.Contains(pid) ? ProcessState.Alive : ProcessState.Missing).SessionReading("other-1", Caller, 4242, "99"));
        alive.Add(4242);
        Assert.Equal(SessionReading.Running, Host(probe: pid => alive.Contains(pid) ? ProcessState.Alive : ProcessState.Missing).SessionReading("other-1", Caller, 4242, "99"));
    }

    [Fact]
    public void TheClaimRecordsTheCallersRunningProcess()
    {
        var fields = Host().ProcessFields("mbp/session-caller");

        Assert.Equal(new Dictionary<string, string> { ["pid"] = "500", ["pstart"] = "1000" }, fields);
    }

    [Fact]
    public void ABatchsClaimRecordsTheNearestAncestorARecordShowsRunning()
    {
        // This process (600) -> 550 -> 500, which a record shows running.
        Process(600, 550, 1);
        Process(550, CallerPid, 2);

        var fields = Host().ProcessFields("mbp/batch-x");

        Assert.Equal(new Dictionary<string, string> { ["pid"] = "500", ["pstart"] = "1000" }, fields);
    }

    [Fact]
    public void NoProcessIsNamedWithoutASessionOrWhenTwoRecordsRun()
    {
        Register("twin", Caller, "/w/twin", 501, "1001");
        Process(501, 1, 1001);
        Assert.Empty(Host().ProcessFields("mbp/session-caller"));

        environment.Remove("CLAUDE_CODE_SESSION_ID");
        Assert.Empty(Host().ProcessFields("mbp/session-caller"));
    }

    [Fact]
    public void ARunningSessionOfAnotherCallerHoldsItsWorktree()
    {
        Register("other", "other-1", "/w/topic/sub", 4300, "7");
        Process(4300, 1, 7);
        var host = Host();

        Assert.True(host.WorktreeHeld("/w/topic", Caller));
        Assert.False(host.WorktreeHeld("/w/elsewhere", Caller));
        Assert.False(host.WorktreeHeld(null, Caller));
        Assert.False(host.WorktreeHeld("/w/caller", Caller)); // the caller's own session never holds it
    }

    [Fact]
    public void AProvablyDeadSessionDoesNotHoldItsWorktree()
    {
        Register("other", "other-1", "/w/topic", 4300, "7");

        Assert.False(Host().WorktreeHeld("/w/topic", Caller));
    }

    [Fact]
    public void AnUnreadableRegistryHoldsEveryWorktree()
    {
        File.WriteAllText(Path.Combine(Home, ".claude", "sessions", "broken.json"), "nope");

        Assert.True(Host().WorktreeHeld("/w/topic", Caller));
    }

    [Fact]
    public void TheWorktreeReportNamesTheBranchsWorktreeAndItsChangedPaths()
    {
        var calls = new List<string>();
        string? Run(string program, IReadOnlyList<string> arguments)
        {
            calls.Add(program + " " + string.Join(" ", arguments));
            return string.Join(" ", arguments) switch
            {
                "--no-optional-locks remote get-url origin" => "git@github.com:Octo/Widgets.git\n",
                "--no-optional-locks worktree list --porcelain -z" =>
                    "worktree /w/main\0HEAD aaa\0branch refs/heads/main\0\0worktree /w/gone\0branch refs/heads/topic\0prunable gitdir file points to non-existent location\0\0worktree /w/topic\0HEAD bbb\0branch refs/heads/topic\0\0",
                "--no-optional-locks -C /w/topic status --porcelain -z --untracked-files=all" => " M a.txt\0R  new.txt\0old.txt\0?? b.txt\0",
                _ => null,
            };
        }

        var report = Host(Run).WorktreeReport("octo/widgets", "topic");

        Assert.Equal("/w/topic", report.Worktree);
        Assert.Equal(["a.txt", "new.txt", "b.txt"], report.Uncommitted);
        Assert.Equal(3, calls.Count);
    }

    [Theory]
    [InlineData("https://gitlab.com/octo/widgets.git")]
    [InlineData("https://github.com.evil.example/octo/widgets")]
    [InlineData("git@github.com:other/repo.git")]
    public void AnotherRepositoryOrHostNamesNoWorktree(string origin)
    {
        var report = Host((_, arguments) => arguments.Contains("get-url") ? origin : throw new InvalidOperationException("no further git command")).WorktreeReport("octo/widgets", "topic");

        Assert.Equal(new WorktreeReport(null, null).Worktree, report.Worktree);
        Assert.Null(report.Uncommitted);
    }

    [Fact]
    public void ABranchlessClaimRunsNoGit()
    {
        var report = Host((_, _) => throw new InvalidOperationException("no git")).WorktreeReport("octo/widgets", null);

        Assert.Null(report.Worktree);
    }

    [Fact]
    public void AStatusThatCannotBeReadLeavesTheUncommittedPathsUnknown()
    {
        string? Run(string program, IReadOnlyList<string> arguments) => arguments switch
        {
            [_, "remote", ..] => "https://github.com/octo/widgets\n",
            [_, "worktree", ..] => "worktree /w/topic\0branch refs/heads/topic\0\0",
            _ => null,
        };

        var report = Host(Run).WorktreeReport("octo/widgets", "topic");

        Assert.Equal("/w/topic", report.Worktree);
        Assert.Null(report.Uncommitted);
    }
}
