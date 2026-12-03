using AgentTools.Claims;
using Xunit;

namespace AgentTools.Console.Tests;

/// <summary>The registry readings of <c>tests/test_claim_takeover_readings.py</c>: a registry that cannot be read whole reads
/// unreadable, never gone, over a fake <c>/proc</c> and registry tree. A denial is injected through <see cref="HostSystem.Denied"/>
/// as the Python's mocks do, because a mode-000 path denies nothing to a privileged process.</summary>
[global::System.Runtime.Versioning.UnsupportedOSPlatform("windows")]
public sealed class RegistryReadingsTests : IDisposable
{
    private const string Dead = "0d0d0d0d-dead";
    private const string TakerSession = "0e0e0e0e-taker";
    private const string Domain = "linux:21b1c3eb3a554a8792391e610443b8b8:pid:[4026532224]";

    private readonly string root = Directory.CreateTempSubdirectory("registry-readings-").FullName;
    private readonly Dictionary<string, string?> environment = new();
    private readonly HashSet<(string Operation, string Path)> denied = [];
    private readonly string home;
    private readonly string accounts;
    private readonly string defaultSessions;
    private readonly string profileSessions;

    public RegistryReadingsTests()
    {
        var proc = Path.Combine(root, "proc");
        Directory.CreateDirectory(Path.Combine(proc, "self", "ns"));
        File.WriteAllText(Path.Combine(proc, "self", "stat"), "1 (x) S");
        File.CreateSymbolicLink(Path.Combine(proc, "self", "ns", "pid"), "pid:[4026532224]");
        File.WriteAllText(Path.Combine(root, "machine-id"), "21b1c3eb3a554a8792391e610443b8b8\n");
        Running(proc, 2164);
        Running(proc, 2166);

        home = Path.Combine(root, "home");
        accounts = Path.Combine(root, "accounts");
        environment["CLAUDE_ACCOUNTS_DIR"] = accounts;
        defaultSessions = Path.Combine(home, ".claude", "sessions");
        profileSessions = Path.Combine(accounts, "profiles", "b", "sessions");
        Directory.CreateDirectory(defaultSessions);
        Directory.CreateDirectory(profileSessions);
        File.WriteAllText(Path.Combine(defaultSessions, "2164.json"), Record(TakerSession, 2164));
        File.WriteAllText(Path.Combine(profileSessions, "2166.json"), Record(Dead, 2166));
    }

    private string ProfileRecord => Path.Combine(profileSessions, "2166.json");

    public void Dispose()
    {
        Directory.Delete(root, recursive: true);
    }

    private static string Record(string session, int pid) =>
        $"{{\"pid\":{pid},\"sessionId\":\"{session}\",\"cwd\":\"/x\",\"procStart\":\"976\",\"pidDomain\":\"{Domain}\"}}";

    // /proc/<pid>/stat of a process started at 976: the state, the parent, fifteen-odd zeros, then the start time at index 19.
    private static void Running(string proc, int pid)
    {
        Directory.CreateDirectory(Path.Combine(proc, pid.ToString()));
        File.WriteAllText(Path.Combine(proc, pid.ToString(), "stat"), $"{pid} (a) S {string.Join(" ", Enumerable.Repeat("0", 18))} 976 0 0\n");
    }

    private SessionReading Reading() =>
        new SessionRegistry(
            new HostSystem
            {
                Home = home,
                Proc = Path.Combine(root, "proc"),
                MachineId = Path.Combine(root, "machine-id"),
                Run = (_, _) => null,
                Denied = (operation, path) => denied.Contains((operation, path)),
            },
            name => environment.GetValueOrDefault(name)).Read(Dead, TakerSession, 2165, "976");

    private SessionReading ReadingDenying(string operation, string path)
    {
        denied.Add((operation, path));
        try
        {
            return Reading();
        }
        finally
        {
            denied.Remove((operation, path));
        }
    }

    [Fact]
    public void AnUnreadableRegistryReadsUnreadable()
    {
        Assert.Equal(SessionReading.Running, Reading());

        var cases = new (string Label, string Operation, string Path)[]
        {
            ("sessions directory unreadable", "scandir", profileSessions),
            ("profile unreadable", "stat", profileSessions),
            ("profiles unreadable", "scandir", Path.Combine(accounts, "profiles")),
            ("record unreadable", "open", ProfileRecord),
            ("default directory unreadable", "scandir", defaultSessions),
        };
        foreach (var (label, operation, path) in cases)
        {
            Assert.True(SessionReading.Unreadable == ReadingDenying(operation, path), label);
        }
    }

    [Fact]
    public void AMalformedRegistryReadsUnreadable()
    {
        File.Delete(ProfileRecord);
        Assert.Equal(SessionReading.Gone, Reading());

        var blocker = Path.Combine(accounts, "profiles", "c", "sessions");
        Directory.CreateDirectory(Path.GetDirectoryName(blocker)!);
        File.WriteAllText(blocker, "");
        Assert.Equal(SessionReading.Unreadable, Reading()); // a sessions path that is a file
        File.Delete(blocker);

        var third = Path.Combine(profileSessions, "2170.json");
        File.WriteAllText(third, "{\"pid\": \"bad\", \"sessionId\": \"0c0c0c0c-third\", \"cwd\": \"/x\"}");
        Assert.Equal(SessionReading.Unreadable, Reading()); // a third session's malformed record
        File.Delete(third);

        var other = Path.Combine(root, "accounts2");
        Directory.CreateDirectory(other);
        File.WriteAllText(Path.Combine(other, "profiles"), "");
        environment["CLAUDE_ACCOUNTS_DIR"] = other;
        Assert.Equal(SessionReading.Unreadable, Reading()); // profiles is a file
    }

    [Fact]
    public void AnAccountsDirectoryThatIsAFileReadsUnreadable()
    {
        var file = Path.Combine(root, "accounts-file");
        File.WriteAllText(file, "");
        environment["CLAUDE_ACCOUNTS_DIR"] = file;

        Assert.Equal(SessionReading.Unreadable, Reading()); // its profiles child is not missing, it cannot be searched
    }

    [Fact]
    public async Task ARecordThatIsAFifoReadsUnreadableWithoutWaiting()
    {
        var fifo = Path.Combine(profileSessions, "2170.json");
        using (var made = global::System.Diagnostics.Process.Start("mkfifo", fifo))
        {
            await made.WaitForExitAsync(TestContext.Current.CancellationToken);
            Assert.Equal(0, made.ExitCode);
        }

        var reading = Task.Run(Reading, TestContext.Current.CancellationToken);
        var finished = await Task.WhenAny(reading, Task.Delay(TimeSpan.FromSeconds(20), TestContext.Current.CancellationToken)) == reading;
        if (!finished)
        {
            using var release = new FileStream(fifo, FileMode.Open, FileAccess.Write); // lets the blocked open return
        }

        Assert.True(finished, "the record was opened blocking");
        Assert.Equal(SessionReading.Unreadable, await reading);
    }
}
