using AgentTools.System;
using AgentTools.Claims;
using Xunit;

namespace AgentTools.Console.Tests;

/// <summary>The <see cref="SessionRegistry"/> over a fake machine: a directory tree for home, registry, <c>/proc</c> and the
/// machine id. A session reads gone only on the proof <c>claim_takeover</c> demands. Of the <c>ReadingTest</c> of
/// the removed Python test_forge_claims_takeover it also ports the running readings of <c>test_a_running_session_reads_running</c>
/// (AHolderWhoseRecordedProcessStillRunsReadsRunning, ARecordNamingTheHoldersSessionThatStillRunsKeepsTheClaim), the symlink row of
/// <c>test_a_dangling_symlink_or_a_fifo_in_the_registry_reads_unreadable</c> (ARegistryEntryThatIsASymlinkProvesNothing) and three rows of
/// <c>test_inconclusive_evidence_reads_unreadable</c> (ARegistryThatCannotBeReadWholeProvesNothing, ARecordOfAnotherPidDomainIsUnreadable);
/// SessionReadingTests ports the rest of that class, and <c>test_the_runner_is_the_nearest_ancestor_with_a_running_record</c> of
/// <c>RunnerProcessTest</c> of the removed Python test_claim_takeover_old_shape is ABatchsClaimRecordsTheNearestAncestorARecordShowsRunning and its sibling; SessionRunnerTests ports the other tests of that class.</summary>
public sealed class SessionRegistryTests : IDisposable
{
    private const string Caller = "caller-1";
    private const string Domain = "linux:abc123:pid:[4026531836]";
    private const int CallerPid = 500;

    private readonly string root = Directory.CreateTempSubdirectory("session-registry-").FullName;
    private readonly Dictionary<string, string?> environment = new()
    {
        ["CLAUDE_CODE_SESSION_ID"] = Caller,
    };

    public SessionRegistryTests()
    {
        Directory.CreateDirectory(Path.Combine(Proc, "self", "ns"));
        FileBytes.Write(Path.Combine(Proc, "self", "stat"), "1 (self) S");
        File.CreateSymbolicLink(Path.Combine(Proc, "self", "ns", "pid"), "pid:[4026531836]");
        FileBytes.Write(MachineId, "abc123\n");
        Register("caller", Caller, "/w/caller", CallerPid, "1000");
        Process(CallerPid, 1, 1000);
    }

    private string Proc => Path.Combine(root, "proc");

    private string MachineId => Path.Combine(root, "machine-id");

    private string Home => Path.Combine(root, "home");

    public void Dispose() => Directory.Delete(root, recursive: true);

    private SessionRegistry Registry(int ownPid = 600, Func<int, ProcessState>? probe = null) =>
        new(
            new HostSystem { Home = Home, Proc = Proc, MachineId = MachineId, OwnPid = ownPid, Probe = probe ?? (_ => ProcessState.Missing) },
            name => environment.GetValueOrDefault(name));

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

        FileBytes.Write(Path.Combine(folder, file + ".json"), "{" + string.Join(",", fields) + "}");
    }

    // /proc/<pid>/stat: the fields after the name are the state, the parent, then fifteen zeros and the start time at index 19.
    private void Process(int pid, int parent, long start)
    {
        Directory.CreateDirectory(Path.Combine(Proc, pid.ToString()));
        FileBytes.Write(Path.Combine(Proc, pid.ToString(), "stat"), $"{pid} (a b) c) S {parent} {string.Join(" ", Enumerable.Repeat("0", 17))} {start} 0 0");
    }

    [Fact]
    public void AHolderWhoseRecordedProcessIsGoneReadsGone()
    {
        Assert.Equal(SessionReading.Gone, Registry().SessionReading("other-1", Caller, 4242, "99"));
    }

    [Fact]
    public void AHolderWhoseRecordedProcessStillRunsReadsRunning()
    {
        Process(4242, 1, 99);

        Assert.Equal(SessionReading.Running, Registry().SessionReading("other-1", Caller, 4242, "99"));
    }

    [Fact]
    public void ARecordThatStartsWithAByteOrderMarkIsStillRead()
    {
        Register("other", "other-1", "/w/other", 4300, "7");
        var record = Path.Combine(Home, ".claude", "sessions", "other.json");
        FileBytes.Write(record, [.. global::System.Text.Encoding.UTF8.Preamble, .. FileBytes.Read(record)]);
        Process(4300, 1, 7);

        Assert.Equal(SessionReading.Running, Registry().SessionReading("other-1", Caller, 4242, "99"));
    }

    [Fact]
    public void ARecycledPidWithAnotherStartTimeReadsGone()
    {
        Process(4242, 1, 12345);

        Assert.Equal(SessionReading.Gone, Registry().SessionReading("other-1", Caller, 4242, "99"));
    }

    [Fact]
    public void ARecordNamingTheHoldersSessionThatStillRunsKeepsTheClaim()
    {
        Register("other", "other-1", "/w/other", 4300, "7");
        Process(4300, 1, 7);

        Assert.Equal(SessionReading.Running, Registry().SessionReading("other-1", Caller, 4242, "99"));
    }

    [Fact]
    public void ACallerWithNoRunningRecordOfItsOwnProvesNothing()
    {
        Directory.Delete(Path.Combine(Proc, CallerPid.ToString()), recursive: true);

        Assert.Equal(SessionReading.Unreadable, Registry().SessionReading("other-1", Caller, 4242, "99"));
    }

    [Theory]
    [InlineData("not json")]
    [InlineData("{\"sessionId\":\"x\",\"cwd\":\"/w\",\"pid\":true}")]
    [InlineData("{\"sessionId\":\"x\",\"cwd\":\"/w\",\"pid\":1,\"pid\":2}")]
    [InlineData("{\"sessionId\":\"x\",\"cwd\":\"\",\"pid\":1}")]
    public void ARegistryThatCannotBeReadWholeProvesNothing(string record)
    {
        FileBytes.Write(Path.Combine(Home, ".claude", "sessions", "broken.json"), record);

        Assert.Equal(SessionReading.Unreadable, Registry().SessionReading("other-1", Caller, 4242, "99"));
    }

    [Fact]
    public void ARegistryEntryThatIsASymlinkProvesNothing()
    {
        var target = Path.Combine(root, "target.json");
        FileBytes.Write(target, "{}");
        File.CreateSymbolicLink(Path.Combine(Home, ".claude", "sessions", "link.json"), target);

        Assert.Equal(SessionReading.Unreadable, Registry().SessionReading("other-1", Caller, 4242, "99"));
    }

    [Fact]
    public void ARecordOfAnotherPidDomainIsUnreadable()
    {
        Register("foreign", "other-1", "/w/other", 4300, "7", domain: "linux:other:pid:[1]");

        Assert.Equal(SessionReading.Unreadable, Registry().SessionReading("other-1", Caller, 4242, "99"));
    }

    [Fact]
    public void ProfileRegistriesUnderTheAccountsRootAreRead()
    {
        environment["CLAUDE_ACCOUNTS_DIR"] = Path.Combine(root, "accounts");
        Directory.CreateDirectory(Path.Combine(root, "accounts", "profiles", "p1", "sessions"));
        FileBytes.Write(
            Path.Combine(root, "accounts", "profiles", "p1", "sessions", "o.json"),
            $"{{\"sessionId\":\"other-1\",\"cwd\":\"/w/o\",\"pid\":4300,\"procStart\":\"7\",\"pidDomain\":\"{Domain}\"}}");
        Process(4300, 1, 7);

        Assert.Equal(SessionReading.Running, Registry().SessionReading("other-1", Caller, 4242, "99"));
    }

    [Fact]
    public void WithoutAProcessFileSystemTheProbeDecides()
    {
        File.Delete(Path.Combine(Proc, "self", "stat"));
        var alive = new HashSet<int> { CallerPid };

        Assert.Equal(SessionReading.Gone, Registry(probe: pid => alive.Contains(pid) ? ProcessState.Alive : ProcessState.Missing).SessionReading("other-1", Caller, 4242, "99"));
        alive.Add(4242);
        Assert.Equal(SessionReading.Running, Registry(probe: pid => alive.Contains(pid) ? ProcessState.Alive : ProcessState.Missing).SessionReading("other-1", Caller, 4242, "99"));
    }

    [Fact]
    public void TheClaimRecordsTheCallersRunningProcess()
    {
        var fields = Registry().ProcessFields("mbp/session-caller");

        Assert.Equal(new Dictionary<string, string> { ["pid"] = "500", ["pstart"] = "1000" }, fields);
    }

    [Fact]
    public void ABatchsClaimRecordsTheNearestAncestorARecordShowsRunning()
    {
        // This process (600) -> 550 -> 500, which a record shows running.
        Process(600, 550, 1);
        Process(550, CallerPid, 2);

        var fields = Registry().ProcessFields("mbp/batch-x");

        Assert.Equal(new Dictionary<string, string> { ["pid"] = "500", ["pstart"] = "1000" }, fields);
    }

    [Fact]
    public void ABatchsClaimRecordsTheNearerOfTwoAncestorsWhoseRecordsShowRunning()
    {
        // This process (600) -> 550 -> 500: both ancestors have a running record, with distinct process fields.
        Process(600, 550, 1);
        Process(550, CallerPid, 2);
        Register("near", "near-1", "/w/near", 550, "2");

        var fields = Registry().ProcessFields("mbp/batch-x");

        Assert.Equal(new Dictionary<string, string> { ["pid"] = "550", ["pstart"] = "2" }, fields);
    }

    [Fact]
    public void NoProcessIsNamedWithoutASessionOrWhenTwoRecordsRun()
    {
        Register("twin", Caller, "/w/twin", 501, "1001");
        Process(501, 1, 1001);
        Assert.Empty(Registry().ProcessFields("mbp/session-caller"));

        environment.Remove("CLAUDE_CODE_SESSION_ID");
        Assert.Empty(Registry().ProcessFields("mbp/session-caller"));
    }

    [Fact]
    public void ARunningSessionOfAnotherCallerHoldsItsWorktree()
    {
        Register("other", "other-1", "/w/topic/sub", 4300, "7");
        Process(4300, 1, 7);
        var host = Registry();

        Assert.True(host.WorktreeHeld("/w/topic", Caller));
        Assert.False(host.WorktreeHeld("/w/elsewhere", Caller));
        Assert.False(host.WorktreeHeld(null, Caller));
        Assert.False(host.WorktreeHeld("/w/caller", Caller)); // the caller's own session never holds it
    }

    [Fact]
    public void ASessionInASiblingDirectorySharingTheWorktreesPrefixDoesNotHoldIt()
    {
        Register("other", "other-1", "/w/topic-other", 4300, "7");
        Process(4300, 1, 7);
        var host = Registry();

        Assert.False(host.WorktreeHeld("/w/topic", Caller));
        Assert.True(host.WorktreeHeld("/w/topic-other", Caller)); // the record is running: only the path boundary excludes it above
    }

    [Fact]
    public void ASessionAtADotDotBehindASymlinkHoldsTheDirectoryTheLinkLeadsOutOf()
    {
        // /alias -> /repo/sub, so a session at /alias/.. is in /repo, not in the parent of /alias.
        var repo = Path.Combine(root, "repo");
        Directory.CreateDirectory(Path.Combine(repo, "sub"));
        File.CreateSymbolicLink(Path.Combine(root, "alias"), Path.Combine(repo, "sub"));
        Register("other", "other-1", Path.Combine(root, "alias", ".."), 4300, "7");
        Process(4300, 1, 7);

        Assert.True(Registry().WorktreeHeld(repo, Caller));
    }

    [Fact]
    public void AProvablyDeadSessionDoesNotHoldItsWorktree()
    {
        Register("other", "other-1", "/w/topic", 4300, "7");

        Assert.False(Registry().WorktreeHeld("/w/topic", Caller));
    }

    [Fact]
    public void AnUnreadableRegistryHoldsEveryWorktree()
    {
        FileBytes.Write(Path.Combine(Home, ".claude", "sessions", "broken.json"), "nope");

        Assert.True(Registry().WorktreeHeld("/w/topic", Caller));
    }
}
