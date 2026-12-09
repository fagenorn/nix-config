using AgentTools.System;
using AgentTools.Claims;
using Xunit;

namespace AgentTools.Console.Tests;

/// <summary>The registry readings of <c>ReadingTest</c> of the removed Python test_forge_claims_takeover, against the real
/// <see cref="SessionRegistry"/> over a temporary home, <c>/proc</c> and machine-id tree. Its ports, one per Python test:
/// <c>test_a_session_missing_from_a_fully_read_registry_reads_gone</c>, <c>test_a_recorded_session_whose_process_is_absent_reads_gone</c>,
/// <c>test_a_running_session_reads_running</c>, <c>test_a_well_formed_start_time_mismatch_reads_gone</c>,
/// <c>test_a_session_whose_id_changed_in_place_is_judged_by_its_recorded_process</c>,
/// <c>test_a_dangling_symlink_or_a_fifo_in_the_registry_reads_unreadable</c>, <c>test_an_entry_that_vanishes_after_the_listing_is_skipped</c>,
/// <c>test_process_fields_name_the_callers_running_process</c>, <c>test_a_registry_that_does_not_show_its_caller_running_is_unreadable</c>,
/// <c>test_inconclusive_evidence_reads_unreadable</c>, <c>test_without_procfs_an_absent_pid_reads_gone</c> and
/// <c>test_registry_dirs_are_the_consoles_on_a_readable_tree</c>. A Python case that an existing test already ports is not written
/// again: the running readings by SessionRegistryTests.AHolderWhoseRecordedProcessStillRunsReadsRunning and
/// ARecordNamingTheHoldersSessionThatStillRunsKeepsTheClaim, the symlink to a readable record by
/// SessionRegistryTests.ARegistryEntryThatIsASymlinkProvesNothing, the FIFO by RegistryReadingsTests.AFifoWhereARecordBelongsReadsUnreadableWithoutBlocking,
/// and the inconclusive rows "a file that is not JSON", "bad pid boolean" and "other pid domain" by SessionRegistryTests.ARegistryThatCannotBeReadWholeProvesNothing
/// and ARecordOfAnotherPidDomainIsUnreadable. The Python's check that <c>registry_dirs</c> equals the service's <c>default_session_dirs</c> has no
/// .NET counterpart; the directories are observed here as the ones the registry lists.</summary>
public sealed class SessionReadingTests : IDisposable
{
    private const string Dead = "0d0d0d0d-dead";
    private const string Taker = "0e0e0e0e-taker";
    private const string MachineName = "21b1c3eb3a554a8792391e610443b8b8";
    private const string Domain = $"linux:{MachineName}:pid:[4026532224]";
    private const string DomainJson = $"\"{Domain}\"";
    private const string Start = "\"976\"";
    private const string Cwd = "\"/x\"";

    private readonly string root = Directory.CreateTempSubdirectory("session-reading-").FullName;
    private readonly Dictionary<string, string?> environment = new() { ["CLAUDE_CODE_SESSION_ID"] = Taker };

    public SessionReadingTests()
    {
        Directory.CreateDirectory(Path.Combine(Proc, "self", "ns"));
        FileBytes.Write(Path.Combine(Proc, "self", "stat"), "1 (x) S");
        File.CreateSymbolicLink(Path.Combine(Proc, "self", "ns", "pid"), "pid:[4026532224]");
        FileBytes.Write(MachineId, MachineName + "\n");
        Running(2164);
        Running(2166);
        Directory.CreateDirectory(Registry);
        Write("2164", Record(2164, Taker));
    }

    public void Dispose() => Directory.Delete(root, recursive: true);

    private string Proc => Path.Combine(root, "proc");

    private string MachineId => Path.Combine(root, "machine-id");

    private string Home => Path.Combine(root, "home");

    private string Registry => Path.Combine(Home, ".claude", "sessions");

    // A record's JSON; each field is raw JSON text, and a null one is left out.
    private static string Record(object pid, string session, string? start = Start, string? domain = DomainJson, string? cwd = Cwd) =>
        Document(("pid", pid.ToString()), ("sessionId", $"\"{session}\""), ("cwd", cwd), ("procStart", start), ("pidDomain", domain));

    private static string Document(params (string Key, string? Raw)[] fields) =>
        "{" + string.Join(",", fields.Where(field => field.Raw is not null).Select(field => $"\"{field.Key}\":{field.Raw}")) + "}";

    private void Write(string name, string text) => FileBytes.Write(Path.Combine(Registry, name + ".json"), text);

    // /proc/<pid>/stat of a process started at 976: the fields after the name are the state, then eighteen zeros up to the start time.
    private void Running(int pid)
    {
        Directory.CreateDirectory(Path.Combine(Proc, pid.ToString()));
        FileBytes.Write(Path.Combine(Proc, pid.ToString(), "stat"), $"{pid} (a) S {string.Join(" ", Enumerable.Repeat("0", 18))} 976 0 0\n");
    }

    // The registry emptied.
    private void Empty()
    {
        foreach (var path in Directory.EnumerateFileSystemEntries(Registry))
        {
            File.Delete(path);
        }
    }

    // The registry emptied and holding the caller's running record again.
    private void Fresh()
    {
        Empty();
        Write("2164", Record(2164, Taker));
    }

    private HostSystem Machine() => new() { Home = Home, Proc = Proc, MachineId = MachineId };

    private SessionRegistry Over(HostSystem system) => new(system, name => environment.GetValueOrDefault(name));

    private SessionReading Reading(long? pid = 2165, string? start = "976", HostSystem? system = null) =>
        Over(system ?? Machine()).SessionReading(Dead, Taker, pid, start);

    private IReadOnlyDictionary<string, string> Fields() => Over(Machine()).ProcessFields($"mbp/session-{Taker}");

    [Fact]
    public void ASessionMissingFromAFullyReadRegistryReadsGone()
    {
        Write("2166", Record(2166, Dead));
        File.Delete(Path.Combine(Registry, "2166.json"));

        Assert.Equal(SessionReading.Gone, Reading());
    }

    [Fact]
    public void ARecordedSessionWhoseProcessIsAbsentReadsGone()
    {
        Write("2165", Record(2165, Dead));

        Assert.Equal(SessionReading.Gone, Reading());
    }

    [Fact]
    public void ARunningSessionReadsRunning()
    {
        Write("2166", Record(2166, Dead));
        Assert.Equal(SessionReading.Running, Reading());

        Write("2166", Record(2166, Dead, start: "976")); // an integer start time
        Assert.Equal(SessionReading.Running, Reading());
    }

    [Fact]
    public void AWellFormedStartTimeMismatchReadsGone()
    {
        Write("2166", Record(2166, Dead, start: "\"975\""));

        Assert.Equal(SessionReading.Gone, Reading());
    }

    [Fact]
    public void ASessionWhoseIdChangedInPlaceIsJudgedByItsRecordedProcess()
    {
        // Claude Code rewrites a running session's record with the new id: no record names the old one.
        Write("2166", Record(2166, "0b0b0b0b-renamed"));

        Assert.Equal(SessionReading.Running, Reading(pid: 2166)); // the recorded process still runs
        Assert.Equal(SessionReading.Gone, Reading(pid: 2165)); // the recorded process is gone
        Assert.Equal(SessionReading.Gone, Reading(pid: 2166, start: "975")); // the recorded start time differs
        Assert.Equal(SessionReading.Unreadable, Reading(pid: 2165, start: null)); // no start time on a host with /proc

        Write("2166", Record(2166, Dead)); // a record of the session still runs
        Assert.Equal(SessionReading.Running, Reading(pid: 2165));
    }

    [Fact]
    public void ADanglingSymlinkInTheRegistryReadsUnreadable()
    {
        File.CreateSymbolicLink(Path.Combine(Registry, "2166.json"), Path.Combine(root, "missing.json"));

        Assert.Equal(SessionReading.Unreadable, Reading());
    }

    [Fact]
    public void AnEntryThatVanishesAfterTheListingIsSkipped()
    {
        var listed = new[] { Path.Combine(Registry, "2164.json"), Path.Combine(Registry, "2170.json") };
        var system = Machine() with { Entries = directory => directory == Registry ? listed : Directory.EnumerateFileSystemEntries(directory) };

        Assert.Equal(SessionReading.Gone, Reading(system: system));
    }

    [Fact]
    public void ProcessFieldsNameTheCallersRunningProcess()
    {
        var process = new Dictionary<string, string> { ["pid"] = "2164", ["pstart"] = "976" };
        Assert.Equal(process, Fields());

        Write("2164", Record(2164, Taker, start: "976")); // an integer start time
        Assert.Equal(process, Fields());

        environment.Remove("CLAUDE_CODE_SESSION_ID"); // no session
        Assert.Empty(Fields());
        environment["CLAUDE_CODE_SESSION_ID"] = Taker;

        Empty(); // the process does not run
        Write("2164", Record(2165, Taker));
        Assert.Empty(Fields());

        Fresh(); // two running records
        Write("2166", Record(2166, Taker));
        Assert.Empty(Fields());

        Fresh(); // an unreadable registry
        File.CreateSymbolicLink(Path.Combine(Registry, "9.json"), Path.Combine(root, "missing.json"));
        Assert.Empty(Fields());
    }

    [Fact]
    public void WithoutProcfsProcessFieldsNameThePidAlone()
    {
        var bare = Directory.CreateDirectory(Path.Combine(root, "bare")).FullName;
        Empty();
        Write("2164", Document(("pid", "2164"), ("sessionId", $"\"{Taker}\""), ("cwd", Cwd), ("procStart", "\"Fri Nov 27 16:45:09 2026\""), ("pidDomain", "\"darwin\"")));
        var system = Machine() with { Proc = bare, Probe = _ => ProcessState.Alive };

        Assert.Equal(new Dictionary<string, string> { ["pid"] = "2164" }, Over(system).ProcessFields($"mbp/session-{Taker}"));
    }

    [Theory]
    [InlineData("empty registry")]
    [InlineData("no registry directory")]
    [InlineData("only the holder")]
    [InlineData("the caller's process is absent")]
    [InlineData("the caller's record is malformed")]
    public void ARegistryThatDoesNotShowItsCallerRunningIsUnreadable(string label)
    {
        Empty();
        var system = Machine();
        switch (label)
        {
            case "no registry directory":
                system = system with { Home = Path.Combine(root, "elsewhere") };
                break;
            case "only the holder":
                Write("2165", Record(2165, Dead));
                break;
            case "the caller's process is absent":
                Write("2164", Record(2165, Taker));
                break;
            case "the caller's record is malformed":
                Write("2164", Record(2164, Taker, start: "\"unknown\""));
                break;
        }

        Assert.Equal(SessionReading.Unreadable, Reading(system: system));
    }

    public static TheoryData<string> InconclusiveRows =>
    [
        "malformed start of a running pid",
        "noncanonical start of a running pid",
        "malformed start of an absent pid",
        "no start",
        "boolean start",
        "truncated stat",
        "start field not digits",
        "no pid domain",
        "bad pid string",
        "bad pid zero",
        "bad pid negative",
        "no cwd",
        "cwd with NUL",
        "machine id missing",
        "machine id empty",
        "a stat read that fails",
        "a document that is not an object",
        "no session id",
        "a duplicate key",
        "a non-finite literal",
        "a decoder recursion",
    ];

    [Theory]
    [MemberData(nameof(InconclusiveRows))]
    public void InconclusiveEvidenceReadsUnreadable(string label)
    {
        Directory.CreateDirectory(Path.Combine(Proc, "2167"));
        File.Delete(Path.Combine(Registry, "2164.json"));
        Write("2164", Record(2164, Taker));
        switch (label)
        {
            case "malformed start of a running pid": Write("2166", Record(2166, Dead, start: "\"unknown\"")); break;
            case "noncanonical start of a running pid": Write("2166", Record(2166, Dead, start: "\"0976\"")); break;
            case "malformed start of an absent pid": Write("2165", Record(2165, Dead, start: "\"unknown\"")); break;
            case "no start": Write("2165", Record(2165, Dead, start: null)); break;
            case "boolean start": Write("2165", Record(2165, Dead, start: "true")); break;
            case "truncated stat":
                FileBytes.Write(Path.Combine(Proc, "2167", "stat"), "2167 (a) S 0 0\n");
                Write("2167", Record(2167, Dead));
                break;
            case "start field not digits":
                FileBytes.Write(Path.Combine(Proc, "2167", "stat"), "2167 (a) S " + string.Join(" ", Enumerable.Repeat("0", 18)) + " x 0 0\n");
                Write("2167", Record(2167, Dead));
                break;
            case "no pid domain": Write("2165", Record(2165, Dead, domain: null)); break;
            case "bad pid string": Write("9", Record("\"2165\"", Dead)); break;
            case "bad pid zero": Write("9", Record(0, Dead)); break;
            case "bad pid negative": Write("9", Record(-1, Dead)); break;
            case "no cwd": Write("2165", Record(2165, Dead, cwd: null)); break;
            case "cwd with NUL": Write("2165", Record(2165, Dead, cwd: "\"/a\\u0000b\"")); break;
            case "machine id missing":
                Write("2165", Record(2165, Dead));
                File.Delete(MachineId);
                break;
            case "machine id empty":
                Write("2165", Record(2165, Dead));
                FileBytes.Write(MachineId, "");
                break;
            case "a stat read that fails":
                Write("2166", Record(2166, Dead));
                File.Delete(Path.Combine(Proc, "2166", "stat"));
                Directory.CreateDirectory(Path.Combine(Proc, "2166", "stat")); // reading it fails as an I/O error, not a missing file
                break;
            case "a document that is not an object": Write("9", "[]"); break;
            case "no session id": Write("9", "{\"pid\": 9, \"cwd\": \"/x\"}"); break;
            case "a duplicate key":
                Write("2165", $"{{\"pid\": 2166, \"pid\": 2165, \"sessionId\": \"{Dead}\", \"cwd\": \"/x\", \"procStart\": \"976\", \"pidDomain\": {DomainJson}}}");
                break;
            case "a non-finite literal":
                Write("2165", $"{{\"pid\": 2165, \"sessionId\": \"{Dead}\", \"cwd\": \"/x\", \"procStart\": \"976\", \"pidDomain\": {DomainJson}, \"extra\": NaN}}");
                break;
            case "a decoder recursion":
                Write("2165", Document(("pid", "2165"), ("sessionId", $"\"{Dead}\""), ("cwd", Cwd), ("procStart", Start), ("pidDomain", DomainJson), ("extra", new string('[', 5000) + new string(']', 5000))));
                break;
            default: throw new ArgumentOutOfRangeException(nameof(label));
        }

        Assert.Equal(SessionReading.Unreadable, Reading());
    }

    [Fact]
    public void TwoRecordsOfWhichOneRunsReadRunning()
    {
        Write("2165", Record(2165, Dead));
        Write("2166", Record(2166, Dead));

        Assert.Equal(SessionReading.Running, Reading());
    }

    [Theory]
    [InlineData("no holder record")]
    [InlineData("an absent pid")]
    [InlineData("a running pid")]
    [InlineData("a pid we may not signal")]
    [InlineData("the caller's pid is absent")]
    public void WithoutProcfsAnAbsentPidReadsGone(string label)
    {
        var bare = Directory.CreateDirectory(Path.Combine(root, "bare")).FullName;
        Empty();
        string Caller(int pid) => Document(("pid", pid.ToString()), ("sessionId", $"\"{Taker}\""), ("cwd", Cwd));
        string Holder(int pid) => Document(("pid", pid.ToString()), ("sessionId", $"\"{Dead}\""), ("cwd", Cwd));
        Write("2164", Caller(label == "the caller's pid is absent" ? 2165 : 2164));
        switch (label)
        {
            case "an absent pid": Write("2165", Holder(2165)); break;
            case "a running pid": Write("2166", Holder(2166)); break;
            case "a pid we may not signal": Write("2163", Holder(2163)); break;
        }

        // Only 2165 is gone; any other pid answers, as a pid this process may or may not signal does.
        var system = Machine() with { Proc = bare, Probe = pid => pid == 2165 ? ProcessState.Missing : ProcessState.Alive };

        var expected = label switch
        {
            "no holder record" or "an absent pid" => SessionReading.Gone,
            "the caller's pid is absent" => SessionReading.Unreadable,
            _ => SessionReading.Running,
        };
        Assert.Equal(expected, Reading(system: system));
    }

    [Theory]
    [InlineData("a readable tree")]
    [InlineData("no profiles")]
    [InlineData("the default root by name")]
    [InlineData("unset")]
    [InlineData("a redirected root keeps the default")]
    public void RegistryDirsAreTheConsolesOnAReadableTree(string label)
    {
        var accounts = Path.Combine(root, "tree", "accounts");
        var defaults = Path.Combine(Home, ".claude-accounts");
        foreach (var path in new[] { "b/sessions", "a/sessions", ".hidden/sessions", "c" })
        {
            Directory.CreateDirectory(Path.Combine(accounts, "profiles", path));
        }

        Directory.CreateDirectory(Path.Combine(accounts, "profiles", "d"));
        FileBytes.Write(Path.Combine(accounts, "profiles", "d", "sessions"), ""); // a file named sessions
        FileBytes.Write(Path.Combine(accounts, "profiles", "e"), "");
        var bare = Directory.CreateDirectory(Path.Combine(root, "tree", "bare")).FullName;
        var profiles = Path.Combine(accounts, "profiles");
        var home = Path.Combine(Home, ".claude", "sessions");
        string[] redirected = [home, Path.Combine(profiles, ".hidden", "sessions"), Path.Combine(profiles, "a", "sessions"), Path.Combine(profiles, "b", "sessions"), Path.Combine(profiles, "d", "sessions")];
        var defaultProfile = Path.Combine(defaults, "profiles", "t1", "sessions");
        Directory.CreateDirectory(defaultProfile);
        if (label is "a readable tree" or "no profiles")
        {
            Directory.Delete(defaults, recursive: true); // the default root has no profiles yet
        }

        var (named, expected) = label switch
        {
            "a readable tree" => (accounts, redirected),
            "no profiles" => (bare, [home]),
            "the default root by name" => (defaults, [home, defaultProfile]),
            "unset" => (null, [home, defaultProfile]),
            _ => (accounts, [.. redirected, defaultProfile]),
        };
        environment["CLAUDE_ACCOUNTS_DIR"] = named;
        var listed = new List<string>();
        var system = Machine() with
        {
            Entries = directory =>
            {
                if (Path.GetFileName(directory) != "sessions")
                {
                    return Directory.EnumerateFileSystemEntries(directory);
                }

                listed.Add(directory); // a registry directory read; the file named sessions reads as an empty one so the scan goes on
                try
                {
                    return Directory.EnumerateFileSystemEntries(directory).ToList();
                }
                catch (Exception error) when (error is IOException or UnauthorizedAccessException)
                {
                    return [];
                }
            },
        };

        Reading(system: system);

        Assert.Equal(expected, listed);
    }
}
