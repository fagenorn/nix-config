using AgentTools.System;
using AgentTools.Claims;
using Xunit;

namespace AgentTools.Console.Tests;

/// <summary>The registry readings of <c>UnreadableRegistryTest</c> of the removed Python test_claim_takeover_readings, over fake
/// <c>/proc</c> and registry trees with permission denials injected (so a privileged run reads as an unprivileged one): a read that fails reads unreadable, never gone.</summary>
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
        FileBytes.Write(Path.Combine(proc, "self", "stat"), "1 (x) S");
        File.CreateSymbolicLink(Path.Combine(proc, "self", "ns", "pid"), "pid:[4026532224]");
        FileBytes.Write(Path.Combine(root, "machine-id"), "21b1c3eb3a554a8792391e610443b8b8\n");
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
        FileBytes.Write(Path.Combine(defaultSessions, "2164.json"), Json(Taker, 2164));
        FileBytes.Write(record, Json(Dead, 2166));
    }

    public void Dispose() => Directory.Delete(root, recursive: true);

    private static string Json(string session, int pid) =>
        $"{{\"pid\":{pid},\"sessionId\":\"{session}\",\"cwd\":\"/x\",\"procStart\":\"976\",\"pidDomain\":\"{Domain}\"}}";

    // /proc/<pid>/stat of a process started at 976: the fields after the name are the state, then eighteen zeros up to the start time.
    private static void Running(string proc, int pid)
    {
        Directory.CreateDirectory(Path.Combine(proc, pid.ToString()));
        FileBytes.Write(Path.Combine(proc, pid.ToString(), "stat"), $"{pid} (a) S {string.Join(" ", Enumerable.Repeat("0", 18))} 976 0 0\n");
    }

    private HostSystem Machine() => new()
    {
        Home = Path.Combine(root, "home"),
        Proc = Path.Combine(root, "proc"),
        MachineId = Path.Combine(root, "machine-id"),
    };

    private SessionReading Reading(HostSystem? system = null) =>
        new SessionRegistry(system ?? Machine(), name => environment.GetValueOrDefault(name)).SessionReading(Dead, Taker, 2165, "976");

    private static UnauthorizedAccessException Denial(string path) => new($"permission denied: {path}");

    // The machine with one operation on one path failing as a permission denial does, whatever the privilege of this process.
    private HostSystem Denying(string operation, string path) => operation switch
    {
        "scandir" => Machine() with { Entries = entry => entry == path ? throw Denial(path) : Directory.EnumerateFileSystemEntries(entry) },
        "stat" => Machine() with { Attributes = entry => entry == path ? throw Denial(path) : File.GetAttributes(entry) },
        "open" => Machine() with { OpenRecord = entry => entry == path ? throw Denial(path) : RegistryRecord.Open(entry) },
        _ => throw new ArgumentOutOfRangeException(nameof(operation)),
    };

    [Fact]
    public void AnUnreadableRegistryReadsUnreadable()
    {
        Assert.Equal(SessionReading.Running, Reading());

        Assert.Equal(SessionReading.Unreadable, Reading(Denying("scandir", profile))); // sessions directory unreadable
        Assert.Equal(SessionReading.Unreadable, Reading(Denying("stat", profile))); // profile unreadable
        Assert.Equal(SessionReading.Unreadable, Reading(Denying("scandir", profiles))); // profiles unreadable
        Assert.Equal(SessionReading.Unreadable, Reading(Denying("open", record))); // record unreadable
        Assert.Equal(SessionReading.Unreadable, Reading(Denying("scandir", defaultSessions))); // default directory unreadable
        Assert.Equal(SessionReading.Running, Reading());
    }

    [Fact]
    [global::System.Runtime.Versioning.UnsupportedOSPlatform("windows")]
    public async Task AFifoWhereARecordBelongsReadsUnreadableWithoutBlocking()
    {
        Assert.Equal(0, MakeFifo(Path.Combine(profile, "2170.json"), 0x1A4)); // 0644

        var reading = Task.Run(() => Reading(), TestContext.Current.CancellationToken);

        Assert.Same(reading, await Task.WhenAny(reading, Task.Delay(TimeSpan.FromSeconds(10), TestContext.Current.CancellationToken)));
        Assert.Equal(SessionReading.Unreadable, await reading);
    }

    [global::System.Runtime.InteropServices.DllImport("libc", EntryPoint = "mkfifo", SetLastError = true)]
    private static extern int MakeFifo([global::System.Runtime.InteropServices.MarshalAs(global::System.Runtime.InteropServices.UnmanagedType.LPUTF8Str)] string path, uint mode);

    [Fact]
    public void AMalformedRegistryReadsUnreadable()
    {
        File.Delete(record);
        Assert.Equal(SessionReading.Gone, Reading());

        var blocker = Path.Combine(profiles, "c", "sessions"); // a sessions path that is a file
        Directory.CreateDirectory(Path.GetDirectoryName(blocker)!);
        FileBytes.Write(blocker, "");
        Assert.Equal(SessionReading.Unreadable, Reading());
        File.Delete(blocker);

        var third = Path.Combine(profile, "2170.json"); // a third session's malformed record
        FileBytes.Write(third, "{\"pid\": \"bad\", \"sessionId\": \"0c0c0c0c-third\", \"cwd\": \"/x\"}");
        Assert.Equal(SessionReading.Unreadable, Reading());
        File.Delete(third);

        var other = Path.Combine(root, "accounts2"); // profiles is a file
        Directory.CreateDirectory(other);
        FileBytes.Write(Path.Combine(other, "profiles"), "");
        environment["CLAUDE_ACCOUNTS_DIR"] = other;
        Assert.Equal(SessionReading.Unreadable, Reading());
    }
}
