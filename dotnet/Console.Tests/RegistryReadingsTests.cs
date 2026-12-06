using AgentTools.Claims;
using Xunit;

namespace AgentTools.Console.Tests;

/// <summary>The registry readings of <c>tests/test_claim_takeover_readings.py</c>'s <c>UnreadableRegistryTest</c>, over fake
/// <c>/proc</c> and registry trees with real mode 000 denials: a read that fails reads unreadable, never gone.</summary>
public sealed class RegistryReadingsTests : IDisposable
{
    private const string Dead = "0d0d0d0d-dead";
    private const string Taker = "0e0e0e0e-taker";
    private const string Domain = "linux:21b1c3eb3a554a8792391e610443b8b8:pid:[4026532224]";

    private readonly string root = Directory.CreateTempSubdirectory("registry-readings-").FullName;
    private readonly Dictionary<string, string?> environment = new();
    private readonly string defaultSessions;
    private readonly string profile;
    private readonly string profiles;
    private readonly string record;

    public RegistryReadingsTests()
    {
        var proc = Path.Combine(root, "proc");
        Directory.CreateDirectory(Path.Combine(proc, "self", "ns"));
        File.WriteAllText(Path.Combine(proc, "self", "stat"), "1 (x) S");
        File.CreateSymbolicLink(Path.Combine(proc, "self", "ns", "pid"), "pid:[4026532224]");
        File.WriteAllText(Path.Combine(root, "machine-id"), "21b1c3eb3a554a8792391e610443b8b8\n");
        Running(proc, 2164);
        Running(proc, 2166);

        var accounts = Path.Combine(root, "accounts");
        environment["CLAUDE_ACCOUNTS_DIR"] = accounts;
        defaultSessions = Path.Combine(root, "home", ".claude", "sessions");
        profiles = Path.Combine(accounts, "profiles");
        profile = Path.Combine(profiles, "b", "sessions");
        record = Path.Combine(profile, "2166.json");
        Directory.CreateDirectory(defaultSessions);
        Directory.CreateDirectory(profile);
        File.WriteAllText(Path.Combine(defaultSessions, "2164.json"), Json(Taker, 2164));
        File.WriteAllText(record, Json(Dead, 2166));
    }

    public void Dispose() => Directory.Delete(root, recursive: true);

    private static string Json(string session, int pid) =>
        $"{{\"pid\":{pid},\"sessionId\":\"{session}\",\"cwd\":\"/x\",\"procStart\":\"976\",\"pidDomain\":\"{Domain}\"}}";

    // /proc/<pid>/stat of a process started at 976: the fields after the name are the state, then eighteen zeros up to the start time.
    private static void Running(string proc, int pid)
    {
        Directory.CreateDirectory(Path.Combine(proc, pid.ToString()));
        File.WriteAllText(Path.Combine(proc, pid.ToString(), "stat"), $"{pid} (a) S {string.Join(" ", Enumerable.Repeat("0", 18))} 976 0 0\n");
    }

    private SessionReading Reading() =>
        new SessionRegistry(
            new HostSystem
            {
                Home = Path.Combine(root, "home"),
                Proc = Path.Combine(root, "proc"),
                MachineId = Path.Combine(root, "machine-id"),
            },
            name => environment.GetValueOrDefault(name)).SessionReading(Dead, Taker, 2165, "976");

    // Denies `path` by mode 000 for the call of `read`, and restores the mode afterwards.
    private static SessionReading Denied(string path, Func<SessionReading> read)
    {
        if (OperatingSystem.IsWindows())
        {
            throw new PlatformNotSupportedException("mode 000 denials need a Unix file system");
        }

        var mode = File.GetUnixFileMode(path);
        File.SetUnixFileMode(path, UnixFileMode.None);
        try
        {
            return read();
        }
        finally
        {
            File.SetUnixFileMode(path, mode);
        }
    }

    [Fact]
    public void AnUnreadableRegistryReadsUnreadable()
    {
        Assert.False(Environment.IsPrivilegedProcess, "a privileged process reads through mode 000, so the denials below would prove nothing");
        Assert.Equal(SessionReading.Running, Reading());

        Assert.Equal(SessionReading.Unreadable, Denied(profile, Reading));
        Assert.Equal(SessionReading.Unreadable, Denied(Path.GetDirectoryName(profile)!, Reading)); // the profile: its sessions path cannot be stat'ed
        Assert.Equal(SessionReading.Unreadable, Denied(profiles, Reading));
        Assert.Equal(SessionReading.Unreadable, Denied(record, Reading));
        Assert.Equal(SessionReading.Unreadable, Denied(defaultSessions, Reading));
        Assert.Equal(SessionReading.Running, Reading());
    }

    [Fact]
    public void AMalformedRegistryReadsUnreadable()
    {
        File.Delete(record);
        Assert.Equal(SessionReading.Gone, Reading());

        var blocker = Path.Combine(profiles, "c", "sessions"); // a sessions path that is a file
        Directory.CreateDirectory(Path.GetDirectoryName(blocker)!);
        File.WriteAllText(blocker, "");
        Assert.Equal(SessionReading.Unreadable, Reading());
        File.Delete(blocker);

        var third = Path.Combine(profile, "2170.json"); // a third session's malformed record
        File.WriteAllText(third, "{\"pid\": \"bad\", \"sessionId\": \"0c0c0c0c-third\", \"cwd\": \"/x\"}");
        Assert.Equal(SessionReading.Unreadable, Reading());
        File.Delete(third);

        var other = Path.Combine(root, "accounts2"); // profiles is a file
        Directory.CreateDirectory(other);
        File.WriteAllText(Path.Combine(other, "profiles"), "");
        environment["CLAUDE_ACCOUNTS_DIR"] = other;
        Assert.Equal(SessionReading.Unreadable, Reading());
    }
}
