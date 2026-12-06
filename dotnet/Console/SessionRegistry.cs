using global::System.Numerics;
using global::System.Text;
using global::System.Text.Json;
using global::System.Text.RegularExpressions;
using AgentTools.Claims;
using Verdict = AgentTools.Claims.SessionReading;

namespace AgentTools.Console;

/// <summary>The readings of <c>agent_tools.claims.claim_takeover</c> over this host's Claude Code session registry (the default
/// config's <c>sessions</c> directory and each account profile's) and its process file system. A session reads
/// <see cref="Verdict.Gone"/> only when the registry was read whole without an error, the caller's own session has a
/// running record, and both the process its claim records and each record naming the session are conclusively dead; every
/// other reading is running or unreadable, and any failure reading is unreadable.</summary>
public sealed partial class SessionRegistry(HostSystem system, Func<string, string?> environment) : IHolderLiveness
{
    private const int AncestorLimit = 64;

    private sealed record Record(string SessionId, string Cwd, BigInteger Pid, string? Start, string? Domain);

    /// <summary>The reading of <paramref name="session"/> by <paramref name="caller"/>; never throws. The holder is the process
    /// <paramref name="pid"/> (start time <paramref name="start"/>) its claim records plus every record naming the session,
    /// because a running session rewrites its record when its id changes and a missing record proves nothing.</summary>
    public SessionReading SessionReading(string? session, string caller, long? pid, string? start)
    {
        try
        {
            var records = Records();
            var held = records.Where(record => record.SessionId == session).ToList();
            var own = records.Where(record => record.SessionId == caller).ToList();
            var (procfs, domain) = Procfs();
            if (!own.Select(record => Reading(record, procfs, domain)).ToList().Contains(Verdict.Running))
            {
                return Verdict.Unreadable;
            }

            var recorded = pid is null ? [] : new List<Record> { new(session ?? "", "", pid.Value, start, domain) };
            var readings = held.Concat(recorded).Select(record => Reading(record, procfs, domain)).ToList();
            if (readings.Contains(Verdict.Running))
            {
                return Verdict.Running;
            }

            return readings.Contains(Verdict.Unreadable) ? Verdict.Unreadable : Verdict.Gone;
        }
        catch (Exception error) when (error is not OutOfMemoryException)
        {
            return Verdict.Unreadable;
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
            var running = own.Where(record => Reading(record, procfs, domain) == Verdict.Running).ToList();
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
                    && Reading(record, procfs, domain) != Verdict.Gone)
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
                    if (record.Pid == pid && Reading(record, procfs, domain) == Verdict.Running)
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
            return ProcessMatches(record.Pid, null, null, procfs: false) ? Verdict.Running : Verdict.Gone;
        }

        if (record.Start is not { } start || !Start().IsMatch(start) || record.Domain != own)
        {
            return Verdict.Unreadable;
        }

        if (ProcessMatches(record.Pid, start, record.Domain, procfs: true))
        {
            return Verdict.Running;
        }

        if (StatFields(record.Pid) is not { } fields)
        {
            return Verdict.Gone;
        }

        if (fields.Length < 20 || !Digits().IsMatch(fields[19]))
        {
            return Verdict.Unreadable;
        }

        return BigInteger.Parse(fields[19]) != BigInteger.Parse(start) ? Verdict.Gone : Verdict.Unreadable;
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

    // The record at `path`; null for a name that vanished, an exception for anything but a readable regular file.
    private static JsonDocument? ReadRecord(string path)
    {
        FileAttributes attributes;
        try
        {
            attributes = File.GetAttributes(path);
        }
        catch (Exception error) when (error is FileNotFoundException or DirectoryNotFoundException)
        {
            return null;
        }

        if (attributes.HasFlag(FileAttributes.Directory) || attributes.HasFlag(FileAttributes.ReparsePoint) || attributes.HasFlag(FileAttributes.Device))
        {
            throw new IOException($"not a regular file: {path}");
        }

        return JsonDocument.Parse(File.ReadAllBytes(path), new JsonDocumentOptions { AllowDuplicateProperties = false });
    }

    // The `*.json` entries of `directory`, hidden ones left out; a missing directory holds none, an unreadable one throws.
    private static List<string> JsonFiles(string directory)
    {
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
        catch (DirectoryNotFoundException) when (IsAbsent(directory))
        {
            return [];
        }
    }

    // Whether `path` is missing (ENOENT), as opposed to under a file (ENOTDIR), which .NET also reports as a missing directory.
    private static bool IsAbsent(string path)
    {
        for (var parent = path; !string.IsNullOrEmpty(parent); parent = Path.GetDirectoryName(parent))
        {
            if (File.Exists(parent))
            {
                return false;
            }
        }

        return true;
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

    private static List<string> ProfileSessions(string profiles)
    {
        List<string> names;
        try
        {
            names = [.. Directory.EnumerateFileSystemEntries(profiles).Select(Path.GetFileName).OfType<string>().Order(StringComparer.Ordinal)];
        }
        catch (DirectoryNotFoundException) when (IsAbsent(profiles))
        {
            return [];
        }

        var found = new List<string>();
        foreach (var name in names)
        {
            var path = Path.Combine(profiles, name, "sessions");
            try
            {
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
