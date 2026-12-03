using global::System.Numerics;
using global::System.Runtime.InteropServices;
using global::System.Text;
using global::System.Text.Json;
using global::System.Text.RegularExpressions;
using AgentTools.Claims;
using Microsoft.Win32.SafeHandles;

namespace AgentTools.Console;

/// <summary>The readings of <c>agent_tools.claims.claim_takeover</c> over this host's Claude Code session registry (the default
/// config's <c>sessions</c> directory and each account profile's) and its process file system. A session reads
/// <see cref="SessionReading.Gone"/> only when the registry was read whole without an error, the caller's own session has a
/// running record, and both the process its claim records and each record naming the session are conclusively dead; every
/// other reading is running or unreadable, and any failure reading is unreadable.</summary>
public sealed partial class SessionRegistry(HostSystem system, Func<string, string?> environment) : IHolderLiveness
{
    private const int AncestorLimit = 64;
    private const int Interrupted = 4;
    private const int NoSuchFile = 2;
    private const int RegularFile = 0x8000;

    private sealed record Record(string SessionId, string Cwd, BigInteger Pid, string? Start, string? Domain);

    SessionReading IHolderLiveness.SessionReading(string? session, string caller, long? pid, string? start) => Read(session, caller, pid, start);

    /// <summary>The reading of <paramref name="session"/> by <paramref name="caller"/>; never throws. The holder is the process
    /// <paramref name="pid"/> (start time <paramref name="start"/>) its claim records plus every record naming the session,
    /// because a running session rewrites its record when its id changes and a missing record proves nothing.</summary>
    public SessionReading Read(string? session, string caller, long? pid, string? start)
    {
        try
        {
            var records = Records();
            var held = records.Where(record => record.SessionId == session).ToList();
            var own = records.Where(record => record.SessionId == caller).ToList();
            var (procfs, domain) = Procfs();
            if (!own.Select(record => Reading(record, procfs, domain)).ToList().Contains(SessionReading.Running))
            {
                return SessionReading.Unreadable;
            }

            var recorded = pid is null ? [] : new List<Record> { new(session ?? "", "", pid.Value, start, domain) };
            var readings = held.Concat(recorded).Select(record => Reading(record, procfs, domain)).ToList();
            if (readings.Contains(SessionReading.Running))
            {
                return SessionReading.Running;
            }

            return readings.Contains(SessionReading.Unreadable) ? SessionReading.Unreadable : SessionReading.Gone;
        }
        catch (Exception error) when (error is not OutOfMemoryException)
        {
            return SessionReading.Unreadable;
        }
    }

    /// <summary>The claim fields <c>pid</c> and <c>pstart</c> naming the process that holds <paramref name="holder"/>'s claim: a
    /// batch's runner, any other the caller's own running process; empty when it cannot be named exactly.</summary>
    public IReadOnlyDictionary<string, string> ProcessFields(string? holder)
    {
        if (ClaimTakeover.IsBatch(holder))
        {
            return RunnerFields();
        }

        if (environment(ClaimTakeover.SessionEnv) is not { } session || !ClaimTakeover.IsSession(session))
        {
            return Empty;
        }

        try
        {
            var own = Records().Where(record => record.SessionId == session).ToList();
            var (procfs, domain) = Procfs();
            var running = own.Where(record => Reading(record, procfs, domain) == SessionReading.Running).ToList();
            return running.Count == 1 ? FieldsOf(running[0]) : Empty;
        }
        catch (Exception error) when (error is not OutOfMemoryException)
        {
            return Empty;
        }
    }

    /// <summary>Whether a session other than <paramref name="caller"/> may run in <paramref name="worktree"/> or a directory under
    /// it: a record whose working directory is there and that is not provably dead, or any registry that cannot be read whole.</summary>
    public bool WorktreeHeld(string? worktree, string caller)
    {
        if (worktree is null)
        {
            return false;
        }

        try
        {
            var records = Records();
            var (procfs, domain) = Procfs();
            var root = RealPath(worktree);
            foreach (var record in records)
            {
                var cwd = RealPath(record.Cwd);
                if (record.SessionId != caller
                    && (cwd == root || cwd.StartsWith(root + Path.DirectorySeparatorChar, StringComparison.Ordinal))
                    && Reading(record, procfs, domain) != SessionReading.Gone)
                {
                    return true;
                }
            }
        }
        catch (Exception error) when (error is not OutOfMemoryException)
        {
            return true;
        }

        return false;
    }

    private static readonly IReadOnlyDictionary<string, string> Empty = new Dictionary<string, string>();

    private static string? Text(JsonElement element) => element.ValueKind == JsonValueKind.String ? element.GetString() : null;

    private static bool IsInteger(JsonElement element) =>
        element.ValueKind == JsonValueKind.Number && IntegerLiteral().IsMatch(element.GetRawText());

    private IReadOnlyDictionary<string, string> RunnerFields()
    {
        try
        {
            var records = Records();
            var (procfs, domain) = Procfs();
            foreach (var pid in Ancestors())
            {
                foreach (var record in records)
                {
                    if (record.Pid == pid && Reading(record, procfs, domain) == SessionReading.Running)
                    {
                        return FieldsOf(record);
                    }
                }
            }
        }
        catch (Exception error) when (error is not OutOfMemoryException)
        {
            // an unreadable registry names no runner
        }

        return Empty;
    }

    private static Dictionary<string, string> FieldsOf(Record record)
    {
        var fields = new Dictionary<string, string> { ["pid"] = record.Pid.ToString() };
        if (record.Start is { } start && Start().IsMatch(start))
        {
            fields["pstart"] = start;
        }

        return fields;
    }

    // The caller's parent process, its parent and so on, up to but not including init.
    private List<int> Ancestors()
    {
        var chain = new List<int>();
        var pid = Parent(system.OwnPid);
        while (pid is { } current && current > 1 && !chain.Contains(current) && chain.Count < AncestorLimit)
        {
            chain.Add(current);
            pid = Parent(current);
        }

        return chain;
    }

    private int? Parent(int pid)
    {
        if (File.Exists(Path.Combine(system.Proc, "self", "stat")))
        {
            try
            {
                var fields = AfterName(File.ReadAllBytes(Path.Combine(system.Proc, pid.ToString(), "stat")));
                return int.Parse(fields[1], global::System.Globalization.CultureInfo.InvariantCulture);
            }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException or IndexOutOfRangeException or FormatException or OverflowException)
            {
                return null;
            }
        }

        var printed = system.Run("ps", ["-o", "ppid=", "-p", pid.ToString()]);
        return int.TryParse(printed?.Trim(), global::System.Globalization.NumberStyles.None, global::System.Globalization.CultureInfo.InvariantCulture, out var parent) ? parent : null;
    }

    // The whitespace-separated fields after the last `)` of a stat line (a process name is any bytes, so the bytes are read as Latin-1).
    private static string[] AfterName(byte[] line)
    {
        var text = Encoding.Latin1.GetString(line);
        var close = text.LastIndexOf(')');
        return close < 0 ? [] : text[(close + 1)..].Split([' ', '\t', '\n', '\r', '\v', '\f'], StringSplitOptions.RemoveEmptyEntries);
    }

    private (bool Procfs, string? Domain) Procfs()
    {
        var procfs = File.Exists(Path.Combine(system.Proc, "self", "stat"));
        return (procfs, procfs ? OwnPidDomain() : null);
    }

    // This process's pid domain; throws when it cannot be read.
    private string OwnPidDomain()
    {
        var identity = File.ReadAllText(system.MachineId).Trim();
        var namespaceLink = new FileInfo(Path.Combine(system.Proc, "self", "ns", "pid")).LinkTarget
            ?? throw new IOException("the pid namespace is not a link");
        return identity.Length == 0 ? throw new IOException("the machine id is empty") : $"linux:{identity}:{namespaceLink}";
    }

    // Whether the pid still runs the process the record names. A failed read of the stat file throws; a missing one is a dead process.
    private bool ProcessMatches(BigInteger pid, string? start, string? domain, bool procfs)
    {
        if (pid <= 0)
        {
            return false;
        }

        if (!procfs)
        {
            return pid <= int.MaxValue ? system.Probe((int)pid) == ProcessState.Alive : throw new OverflowException("pid");
        }

        if (domain is null || domain != OwnPidDomain())
        {
            return false;
        }

        var fields = StatFields(pid);
        return fields is { Length: >= 20 } && start == fields[19];
    }

    private string[]? StatFields(BigInteger pid)
    {
        try
        {
            return AfterName(File.ReadAllBytes(Path.Combine(system.Proc, pid.ToString(), "stat")));
        }
        catch (Exception error) when (error is FileNotFoundException or DirectoryNotFoundException)
        {
            return null;
        }
    }

    private SessionReading Reading(Record record, bool procfs, string? own)
    {
        if (!procfs)
        {
            return ProcessMatches(record.Pid, null, null, procfs: false) ? SessionReading.Running : SessionReading.Gone;
        }

        if (record.Start is not { } start || !Start().IsMatch(start) || record.Domain != own)
        {
            return SessionReading.Unreadable;
        }

        if (ProcessMatches(record.Pid, start, record.Domain, procfs: true))
        {
            return SessionReading.Running;
        }

        if (StatFields(record.Pid) is not { } fields)
        {
            return SessionReading.Gone;
        }

        if (fields.Length < 20 || !Digits().IsMatch(fields[19]))
        {
            return SessionReading.Unreadable;
        }

        return BigInteger.Parse(fields[19]) != BigInteger.Parse(start) ? SessionReading.Gone : SessionReading.Unreadable;
    }

    // Every well formed record of the registry; throws when any record cannot be read whole.
    private List<Record> Records()
    {
        var found = new List<Record>();
        foreach (var directory in RegistryDirectories())
        {
            foreach (var path in JsonFiles(directory))
            {
                if (ReadRecord(path) is not { } document)
                {
                    continue;
                }

                using (document)
                {
                    found.Add(WellFormed(document.RootElement) ?? throw new FormatException($"malformed record: {path}"));
                }
            }
        }

        return found;
    }

    private static Record? WellFormed(JsonElement root)
    {
        if (root.ValueKind != JsonValueKind.Object
            || !root.TryGetProperty("sessionId", out var id) || Text(id) is not { Length: > 0 } sessionId
            || !root.TryGetProperty("cwd", out var directory) || Text(directory) is not { Length: > 0 } cwd || cwd.Contains('\0')
            || !root.TryGetProperty("pid", out var pidElement) || !IsInteger(pidElement) || BigInteger.Parse(pidElement.GetRawText()) is not { Sign: > 0 } pid)
        {
            return null;
        }

        string? start = null;
        if (root.TryGetProperty("procStart", out var raw))
        {
            start = IsInteger(raw) ? BigInteger.Parse(raw.GetRawText()).ToString() : Text(raw);
        }

        return new Record(sessionId, cwd, pid, start, root.TryGetProperty("pidDomain", out var domain) ? Text(domain) : null);
    }

    // The flag values of the platforms this runs on; the runtime's own open takes none of them. O_NOFOLLOW is 0x8000 on Linux ARM.
    private static int OpenFlags => OperatingSystem.IsMacOS()
        ? 0x4 | 0x100 | 0x1000000 // O_NONBLOCK | O_NOFOLLOW | O_CLOEXEC
        : 0x800 | (RuntimeInformation.ProcessArchitecture is Architecture.Arm or Architecture.Arm64 ? 0x8000 : 0x20000) | 0x80000;

    [DllImport("libc", EntryPoint = "open", SetLastError = true)]
    private static extern int Open([MarshalAs(UnmanagedType.LPUTF8Str)] string path, int flags);

    [DllImport("libSystem.Native", EntryPoint = "SystemNative_FStat", SetLastError = true)]
    private static extern int FStat(SafeFileHandle descriptor, byte[] status);

    // The runtime's FileStatus: Flags (int) then Mode (int), the POSIX st_mode bits.
    private static int TypeOf(byte[] status) => BitConverter.ToInt32(status, 4) & 0xF000;

    // A refused operation throws what the file system throws for a denied path.
    private void Access(string operation, string path)
    {
        if (system.Denied(operation, path))
        {
            throw new UnauthorizedAccessException($"{operation} denied: {path}");
        }
    }

    // The record at `path`, opened once nonblocking and without following a link and judged by its descriptor, as the Python does;
    // null for a name that vanished, an exception for anything but a readable regular file.
    private JsonDocument? ReadRecord(string path)
    {
        Access("open", path);
        int descriptor, error;
        do
        {
            descriptor = Open(path, OpenFlags);
            error = descriptor < 0 ? Marshal.GetLastPInvokeError() : 0;
        }
        while (descriptor < 0 && error == Interrupted);

        if (descriptor < 0)
        {
            return error == NoSuchFile ? null : throw new IOException($"cannot open {path}: errno {error}");
        }

        using var handle = new SafeFileHandle(descriptor, ownsHandle: true);
        var status = new byte[512];
        if (FStat(handle, status) != 0 || TypeOf(status) != RegularFile)
        {
            throw new IOException($"not a regular file: {path}");
        }

        using var stream = new FileStream(handle, FileAccess.Read, bufferSize: 0);
        return JsonDocument.Parse(stream, new JsonDocumentOptions { AllowDuplicateProperties = false });
    }

    // Whether a missing path is plain absence: no part above it is a file (a kernel's ENOTDIR, which is not ENOENT).
    private static bool Absent(string path)
    {
        for (var part = path; part is { Length: > 0 }; part = Path.GetDirectoryName(part))
        {
            if (File.Exists(part))
            {
                return false;
            }
        }

        return true;
    }

    // The `*.json` entries of `directory`, hidden ones left out; a missing directory holds none, an unreadable one or a file throws.
    private List<string> JsonFiles(string directory)
    {
        Access("scandir", directory);
        try
        {
            return
            [
                .. Directory.EnumerateFileSystemEntries(directory)
                    .Select(Path.GetFileName)
                    .OfType<string>()
                    .Where(name => name.EndsWith(".json", StringComparison.Ordinal) && !name.StartsWith('.'))
                    .Order(StringComparer.Ordinal)
                    .Select(name => Path.Combine(directory, name)),
            ];
        }
        catch (DirectoryNotFoundException) when (Absent(directory))
        {
            return [];
        }
    }

    // Every directory a session of this host registers in; throws when a profile tree cannot be read.
    private List<string> RegistryDirectories()
    {
        var home = system.Home;
        var defaultRoot = Path.Combine(home, ".claude-accounts");
        var named = environment("CLAUDE_ACCOUNTS_DIR") is { Length: > 0 } configured ? configured : defaultRoot;
        var directories = new List<string> { Path.Combine(home, ".claude", "sessions") };
        directories.AddRange(ProfileSessions(Path.Combine(named, "profiles")));
        if (named != defaultRoot)
        {
            directories.AddRange(ProfileSessions(Path.Combine(defaultRoot, "profiles")).Where(path => !directories.Contains(path)));
        }

        return directories;
    }

    private List<string> ProfileSessions(string profiles)
    {
        Access("scandir", profiles);
        List<string> names;
        try
        {
            names = [.. Directory.EnumerateFileSystemEntries(profiles).Select(Path.GetFileName).OfType<string>().Order(StringComparer.Ordinal)];
        }
        catch (DirectoryNotFoundException) when (Absent(profiles))
        {
            return [];
        }

        var found = new List<string>();
        foreach (var name in names)
        {
            var path = Path.Combine(profiles, name, "sessions");
            try
            {
                Access("stat", path);
                File.GetAttributes(path);
            }
            catch (Exception error) when (error is FileNotFoundException or DirectoryNotFoundException)
            {
                continue;
            }

            found.Add(path);
        }

        return found;
    }

    // os.path.realpath: each symlink of the path resolved, a part that does not exist left as it is.
    private static string RealPath(string path) => Resolve(Path.GetFullPath(path), 0);

    private static string Resolve(string full, int depth)
    {
        var parts = full.Split('/', StringSplitOptions.RemoveEmptyEntries);
        var current = "/";
        for (var i = 0; i < parts.Length; i++)
        {
            var next = Path.Combine(current, parts[i]);
            if (new FileInfo(next).LinkTarget is not { } target)
            {
                current = next;
                continue;
            }

            if (depth > 40)
            {
                return full;
            }

            var absolute = Path.IsPathRooted(target) ? target : Path.Combine(current, target);
            var rest = string.Join('/', parts[(i + 1)..]);
            return Resolve(Path.GetFullPath(rest.Length > 0 ? Path.Combine(absolute, rest) : absolute), depth + 1);
        }

        return current;
    }

    [GeneratedRegex(@"\A-?(?:0|[1-9][0-9]*)\z", RegexOptions.CultureInvariant)]
    private static partial Regex IntegerLiteral();

    [GeneratedRegex(@"\A(?:0|[1-9][0-9]*)\z", RegexOptions.CultureInvariant)]
    private static partial Regex Start();

    [GeneratedRegex(@"\A[0-9]+\z", RegexOptions.CultureInvariant)]
    private static partial Regex Digits();
}
