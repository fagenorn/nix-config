using global::System.Numerics;
using global::System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;
using global::System.Text;

namespace AgentTools.ProjectContract;

/// <summary>
/// The user-scope state root and the fleet registry, read the way python/agent_tools/project_contract/agent_platform.py
/// reads them; tests/fixtures/fleet-registry-cases.json holds both to the same answers.
/// </summary>
public static class AgentPlatform
{
    private static readonly string[] RegistryMembers = ["schema_version", "projects"];
    private static readonly string[] EntryMembers = ["project_id", "root"];
    private static readonly string[] OverrideMembers = ["branch", "default_branch", "reason"];
    private static readonly string[] OverrideReasons = ["default_contract_unresolved"];

    private const int NoSuchFile = 2;
    private const int Interrupted = 4;
    private const int FileTypeMask = 0xF000;
    private const int RegularFile = 0x8000;
    private const int SymbolicLink = 0xA000;

    // Python 3.13 parses JSON nested up to 9998 containers deep and raises RecursionError beyond (measured).
    private const int MaxDepth = 9998;

    // Python's json.loads converts an integer through int(), which refuses more digits than this by default.
    private const int MaxIntegerDigits = 4300;

    /// <summary>The state directory beneath <paramref name="home"/>, normalised the way pathlib normalises it.</summary>
    public static string StateRoot(string home)
    {
        var prefix = home.StartsWith("//", StringComparison.Ordinal) && !home.StartsWith("///", StringComparison.Ordinal) ? "//"
            : home.StartsWith('/') ? "/"
            : "";
        var parts = home.Split('/').Where(part => part.Length > 0 && part != ".").Concat([".agents", "state"]);
        return prefix + string.Join('/', parts);
    }

    /// <summary>The state root of the HOME environment variable.</summary>
    public static string StateRoot() => StateRoot(Home());

    /// <summary>The one fleet registry location beneath <paramref name="home"/>.</summary>
    public static string RegistryPath(string home) => StateRoot(home) + "/fleet/registry.json";

    /// <summary>The registry location of the HOME environment variable.</summary>
    public static string RegistryPath() => RegistryPath(Home());

    [DllImport("libc", EntryPoint = "umask")]
    private static extern uint Umask(uint mask);

    /// <summary>
    /// The one atomic writer (D37): replaces <paramref name="target"/> with <paramref name="data"/> in one step, never a
    /// partial file. The parent is created when missing; the bytes go to a <c>.resolve-project.*.tmp</c> file beside the
    /// target, which takes the target's existing permission bits (a new target gets 0666 with the umask applied, what a
    /// plain create would give it) and is renamed over it. The temporary file is removed on any failure.
    /// </summary>
    public static void WriteAtomically(string target, byte[] data)
    {
        if (OperatingSystem.IsWindows())
        {
            throw new PlatformNotSupportedException("permission bits are POSIX");
        }

        var mode = DestinationMode(target);
        var parent = Path.GetDirectoryName(Path.GetFullPath(target))!;
        Directory.CreateDirectory(parent);
        string? pending = null;
        try
        {
            while (pending is null)
            {
                var candidate = Path.Combine(parent, $".resolve-project.{Path.GetRandomFileName()}.tmp");
                try
                {
                    using var handle = new FileStream(candidate, new FileStreamOptions
                    {
                        Mode = FileMode.CreateNew,
                        Access = FileAccess.Write,
                        Share = FileShare.None,
                        UnixCreateMode = UnixFileMode.UserRead | UnixFileMode.UserWrite,
                    });
                    pending = candidate;
                    handle.Write(data);
                    handle.Flush();
                }
                catch (IOException) when (pending is null && File.Exists(candidate))
                {
                    // a name collision: draw another
                }
            }

            File.SetUnixFileMode(pending, mode);
            File.Move(pending, target, overwrite: true);
            pending = null;
        }
        finally
        {
            if (pending is not null)
            {
                File.Delete(pending);
            }
        }
    }

    /// <summary>
    /// The permission bits a replaced target must end up holding. A temporary file is created at 0600 and the rename
    /// carries that mode onto the destination, so an existing target keeps exactly the bits it had, and a new one gets
    /// 0666 with the process umask applied.
    /// </summary>
    private static UnixFileMode DestinationMode(string target)
    {
        if (OperatingSystem.IsWindows())
        {
            throw new PlatformNotSupportedException("permission bits are POSIX");
        }

        if (File.Exists(target))
        {
            return File.GetUnixFileMode(target);
        }

        var umask = Umask(0);
        Umask(umask);
        return (UnixFileMode)(0x1B6 & ~umask & 0xFFF);
    }

    /// <summary>The registered fleet entries of the HOME environment variable.</summary>
    public static IReadOnlyList<RegistryEntry> ReadRegistry() => ReadRegistry(Home());

    /// <summary>
    /// The registered entries beneath <paramref name="home"/>, in file order. An absent registry is the empty fleet;
    /// one that will not read, will not parse or breaks the schema is a <see cref="PlatformRefusal"/>.
    /// </summary>
    public static IReadOnlyList<RegistryEntry> ReadRegistry(string home)
    {
        var path = RegistryPath(home);
        var unreadable = Refuse([new Found("", "the fleet registry could not be read", "unreadable")]);
        if (!path.StartsWith('/'))
        {
            throw unreadable;
        }

        var raw = ReadRegularFile(path, unreadable);
        if (raw is null)
        {
            return HasDanglingLink(path) ? throw unreadable : [];
        }

        object? source;
        try
        {
            source = Json.Parse(raw);
        }
        catch (FormatException)
        {
            throw Refuse([new Found("", "the fleet registry is not valid JSON", "parse")]);
        }

        var violations = Validate(source);
        if (violations.Count > 0)
        {
            throw Refuse(violations);
        }

        return [.. ((List<object?>)((Dictionary<string, object?>)source!)["projects"]!).Select(Entry)];
    }

    private static string Home() =>
        Environment.GetEnvironmentVariable("HOME") ?? throw new InvalidOperationException("HOME is not set");

    // ---- the file, opened once nonblocking and judged by its descriptor, as read_regular_file does ----

    // The flag values of the two platforms this runs on; the runtime's own open takes neither.
    private static int OpenFlags => OperatingSystem.IsMacOS()
        ? 0x4 | 0x1000000 // O_NONBLOCK | O_CLOEXEC
        : 0x800 | 0x80000;

    [DllImport("libc", EntryPoint = "open", SetLastError = true)]
    private static extern int Open([MarshalAs(UnmanagedType.LPUTF8Str)] string path, int flags);

    [DllImport("libSystem.Native", EntryPoint = "SystemNative_Stat", SetLastError = true)]
    private static extern int Stat([MarshalAs(UnmanagedType.LPUTF8Str)] string path, byte[] status);

    [DllImport("libSystem.Native", EntryPoint = "SystemNative_LStat", SetLastError = true)]
    private static extern int LStat([MarshalAs(UnmanagedType.LPUTF8Str)] string path, byte[] status);

    [DllImport("libSystem.Native", EntryPoint = "SystemNative_FStat", SetLastError = true)]
    private static extern int FStat(SafeFileHandle descriptor, byte[] status);

    // The runtime's FileStatus: Flags (int) then Mode (int), the POSIX st_mode bits.
    private static int TypeOf(byte[] status) => BitConverter.ToInt32(status, 4) & FileTypeMask;

    /// <summary>
    /// The bytes of the regular file at <paramref name="path"/>, null when nothing is there (ENOENT); any other kind
    /// or failure is the refusal. One open serves the type check and the read, so a FIFO swapped in for the file
    /// cannot be waited on, and the path is the kernel's, not one with its <c>..</c> folded away first.
    /// </summary>
    private static byte[]? ReadRegularFile(string path, PlatformRefusal unreadable)
    {
        int descriptor, error;
        do
        {
            descriptor = Open(path, OpenFlags);
            error = descriptor < 0 ? Marshal.GetLastPInvokeError() : 0;
        }
        while (descriptor < 0 && error == Interrupted);

        if (descriptor < 0)
        {
            return error == NoSuchFile ? null : throw unreadable;
        }

        using var handle = new SafeFileHandle(descriptor, ownsHandle: true);
        var status = new byte[512];
        if (FStat(handle, status) != 0 || TypeOf(status) != RegularFile)
        {
            throw unreadable;
        }

        try
        {
            using var stream = new FileStream(handle, FileAccess.Read, bufferSize: 0);
            using var bytes = new MemoryStream();
            stream.CopyTo(bytes);
            return bytes.ToArray();
        }
        catch (Exception failure) when (failure is IOException or UnauthorizedAccessException)
        {
            throw unreadable;
        }
    }

    /// <summary>A link at the path or at one of its directories whose target is missing: it is a link itself (lstat) and stat fails.</summary>
    private static bool HasDanglingLink(string path)
    {
        var status = new byte[512];
        for (var current = path; current is not null; current = Path.GetDirectoryName(current))
        {
            if (LStat(current, status) == 0 && TypeOf(status) == SymbolicLink && Stat(current, status) != 0)
            {
                return true;
            }
        }

        return false;
    }

    // ---- the schema: validate_registry, every violation collected in one pass ----

    private sealed record Found(string Pointer, string Message, string Code);

    private static PlatformRefusal Refuse(List<Found> violations)
    {
        // A stable sort by code point, as Python's sorted() over str; the repair id is the first one's.
        var ordered = violations.OrderBy(v => v.Pointer, CodePointOrder.Instance).ToList();
        return new PlatformRefusal(
            "platform.registry." + ordered[0].Code,
            [.. ordered.Select(v => new Violation(v.Pointer, v.Message))]);
    }

    private static bool IsPositiveInt(object? value) => value is BigInteger number && number.Sign > 0;

    private static bool IsNonEmptyString(object? value) => value is string { Length: > 0 };

    private static List<Found> Validate(object? source)
    {
        if (source is not Dictionary<string, object?> top)
        {
            return [new Found("", "must be a JSON object", "not_object")];
        }

        var violations = new List<Found>();
        foreach (var name in RegistryMembers.Where(name => !top.ContainsKey(name)))
        {
            violations.Add(new Found($"/{name}", "required member is absent", "member_missing"));
        }

        foreach (var name in Sorted(top.Keys).Where(name => !RegistryMembers.Contains(name)))
        {
            violations.Add(new Found($"/{name}", "member is not part of this schema", "member_unexpected"));
        }

        if (top.TryGetValue("schema_version", out var version) && !IsPositiveInt(version))
        {
            violations.Add(new Found("/schema_version", "must be a positive integer", "schema_version.not_positive_int"));
        }

        if (!top.TryGetValue("projects", out var projects))
        {
            return violations;
        }

        if (projects is not List<object?> entries)
        {
            violations.Add(new Found("/projects", "must be an array", "projects.not_array"));
            return violations;
        }

        for (var index = 0; index < entries.Count; index++)
        {
            var pointer = $"/projects/{index}";
            if (entries[index] is not Dictionary<string, object?> entry)
            {
                violations.Add(new Found(pointer, "must be an object", "projects.not_object"));
                continue;
            }

            foreach (var name in EntryMembers)
            {
                if (!entry.TryGetValue(name, out var member))
                {
                    violations.Add(new Found($"{pointer}/{name}", "required member is absent", "projects.member_missing"));
                }
                else if (!IsNonEmptyString(member))
                {
                    violations.Add(new Found($"{pointer}/{name}", "must be a non-empty string", "projects.not_string"));
                }
            }

            foreach (var name in Sorted(entry.Keys).Where(name => !EntryMembers.Contains(name) && name != "branch_override"))
            {
                violations.Add(new Found($"{pointer}/{name}", "member is not part of this schema", "projects.member_unexpected"));
            }

            if (entry.TryGetValue("branch_override", out var branchOverride))
            {
                OverrideViolations($"{pointer}/branch_override", branchOverride, violations);
            }
        }

        return violations;
    }

    private static void OverrideViolations(string pointer, object? value, List<Found> violations)
    {
        if (value is not Dictionary<string, object?> record)
        {
            violations.Add(new Found(pointer, "must be an object", "projects.branch_override.not_object"));
            return;
        }

        foreach (var name in OverrideMembers)
        {
            if (!record.TryGetValue(name, out var member))
            {
                violations.Add(new Found($"{pointer}/{name}", "required member is absent", "projects.branch_override.member_missing"));
            }
            else if (!IsNonEmptyString(member))
            {
                violations.Add(new Found($"{pointer}/{name}", "must be a non-empty string", "projects.branch_override.not_string"));
            }
            else if (name == "reason" && !OverrideReasons.Contains((string)member!))
            {
                violations.Add(new Found($"{pointer}/{name}", "is not a known override reason", "projects.branch_override.reason_unknown"));
            }
        }

        foreach (var name in Sorted(record.Keys).Where(name => !OverrideMembers.Contains(name)))
        {
            violations.Add(new Found($"{pointer}/{name}", "member is not part of this schema", "projects.branch_override.member_unexpected"));
        }
    }

    private static IEnumerable<string> Sorted(IEnumerable<string> names) => names.OrderBy(name => name, CodePointOrder.Instance);

    private static RegistryEntry Entry(object? validated)
    {
        var entry = (Dictionary<string, object?>)validated!;
        BranchOverride? branchOverride = null;
        if (entry.TryGetValue("branch_override", out var found))
        {
            var record = (Dictionary<string, object?>)found!;
            branchOverride = new BranchOverride((string)record["branch"]!, (string)record["default_branch"]!, (string)record["reason"]!);
        }

        return new RegistryEntry((string)entry["project_id"]!, (string)entry["root"]!, branchOverride);
    }

    /// <summary>
    /// Python's str order: by code point, where UTF-16 order differs for characters beyond the Basic Multilingual Plane.
    /// A lone surrogate keeps its own value, as in Python.
    /// </summary>
    private sealed class CodePointOrder : IComparer<string>
    {
        public static readonly CodePointOrder Instance = new();

        public int Compare(string? left, string? right)
        {
            var (a, b) = (left!, right!);
            int i = 0, j = 0;
            while (i < a.Length && j < b.Length)
            {
                var (x, y) = (Next(a, ref i), Next(b, ref j));
                if (x != y)
                {
                    return x < y ? -1 : 1;
                }
            }

            return (a.Length - i).CompareTo(b.Length - j);
        }

        private static int Next(string text, ref int index)
        {
            var c = text[index++];
            if (char.IsHighSurrogate(c) && index < text.Length && char.IsLowSurrogate(text[index]))
            {
                return char.ConvertToUtf32(c, text[index++]);
            }

            return c;
        }
    }

    // ---- Python's json.loads, on bytes: encoding detection, the same literals, the same number grammar ----

    /// <summary>
    /// A JSON reader that reads what Python's json.loads reads: NaN, Infinity and -Infinity are accepted (as floats),
    /// the last of a repeated key wins, a lone surrogate escape is kept, and big integers are exact. It yields
    /// <see cref="Dictionary{TKey,TValue}"/>, <see cref="List{T}"/>, string, bool, null, <see cref="BigInteger"/>
    /// for an integer and <see cref="Fraction"/> for any other number. The text is decoded as json.loads decodes bytes, with
    /// surrogatepass: an encoded lone surrogate is kept. Nesting beyond <see cref="MaxDepth"/> containers and an integer of
    /// more than <see cref="MaxIntegerDigits"/> digits are parse failures, as Python's RecursionError and ValueError are.
    /// </summary>
    private sealed class Json
    {
        private readonly string text;
        private int at;

        private Json(string text) => this.text = text;

        /// <summary>Any other number than an integer: a fraction, an exponent, NaN or an infinity.</summary>
        public sealed class Fraction
        {
            public static readonly Fraction Value = new();
        }

        public static object? Parse(byte[] raw)
        {
            var reader = new Json(Decode(raw));
            if (reader.text.StartsWith('\uFEFF'))
            {
                throw new FormatException();
            }

            var value = reader.Document();
            reader.SkipSpace();
            return reader.at == reader.text.Length ? value : throw new FormatException();
        }

        // bytes.decode(detect_encoding(raw), "surrogatepass"): a surrogate is a character here, as it is in a Python str.
        private static string Decode(byte[] raw) => Detect(raw) switch
        {
            "utf-32" => Utf32(raw, 4, raw[0] != 0xFF),
            "utf-16" => Utf16(raw, 2, raw[0] != 0xFF),
            "utf-8-sig" => Utf8(raw, 3),
            "utf-16-be" => Utf16(raw, 0, true),
            "utf-16-le" => Utf16(raw, 0, false),
            "utf-32-be" => Utf32(raw, 0, true),
            "utf-32-le" => Utf32(raw, 0, false),
            _ => Utf8(raw, 0),
        };

        private static string Utf16(byte[] bytes, int start, bool bigEndian)
        {
            if ((bytes.Length - start) % 2 != 0)
            {
                throw new FormatException();
            }

            var units = new char[(bytes.Length - start) / 2];
            for (var i = 0; i < units.Length; i++)
            {
                var (first, second) = (bytes[start + 2 * i], bytes[start + 2 * i + 1]);
                units[i] = (char)(bigEndian ? first << 8 | second : second << 8 | first);
            }

            return new string(units);
        }

        private static string Utf32(byte[] bytes, int start, bool bigEndian)
        {
            if ((bytes.Length - start) % 4 != 0)
            {
                throw new FormatException();
            }

            var builder = new StringBuilder();
            for (var at = start; at < bytes.Length; at += 4)
            {
                var word = bigEndian
                    ? (uint)bytes[at] << 24 | (uint)bytes[at + 1] << 16 | (uint)bytes[at + 2] << 8 | bytes[at + 3]
                    : (uint)bytes[at + 3] << 24 | (uint)bytes[at + 2] << 16 | (uint)bytes[at + 1] << 8 | bytes[at];
                AppendCodePoint(builder, word);
            }

            return builder.ToString();
        }

        private static string Utf8(byte[] bytes, int start)
        {
            var builder = new StringBuilder(bytes.Length - start);
            var at = start;
            while (at < bytes.Length)
            {
                int lead = bytes[at];
                if (lead < 0x80)
                {
                    builder.Append((char)lead);
                    at++;
                    continue;
                }

                // The sequences UTF-8 allows (no overlong, nothing beyond U+10FFFF) with the surrogates (ED A0..BF) let through.
                int length, low = 0x80, high = 0xBF;
                uint code;
                if (lead is >= 0xC2 and <= 0xDF)
                {
                    (length, code) = (2, (uint)lead & 0x1F);
                }
                else if (lead is >= 0xE0 and <= 0xEF)
                {
                    (length, code) = (3, (uint)lead & 0x0F);
                    low = lead == 0xE0 ? 0xA0 : low;
                }
                else if (lead is >= 0xF0 and <= 0xF4)
                {
                    (length, code) = (4, (uint)lead & 0x07);
                    low = lead == 0xF0 ? 0x90 : low;
                    high = lead == 0xF4 ? 0x8F : high;
                }
                else
                {
                    throw new FormatException();
                }

                if (at + length > bytes.Length)
                {
                    throw new FormatException();
                }

                for (var k = 1; k < length; k++)
                {
                    var next = bytes[at + k];
                    if (next < (k == 1 ? low : 0x80) || next > (k == 1 ? high : 0xBF))
                    {
                        throw new FormatException();
                    }

                    code = code << 6 | (uint)(next & 0x3F);
                }

                AppendCodePoint(builder, code);
                at += length;
            }

            return builder.ToString();
        }

        private static void AppendCodePoint(StringBuilder builder, uint code)
        {
            if (code > 0x10FFFF)
            {
                throw new FormatException();
            }

            if (code is >= 0xD800 and <= 0xDFFF)
            {
                builder.Append((char)code);
            }
            else
            {
                builder.Append(char.ConvertFromUtf32((int)code));
            }
        }

        // json.detect_encoding
        private static string Detect(byte[] b)
        {
            if (b.Length >= 4 && ((b[0] == 0xFF && b[1] == 0xFE && b[2] == 0 && b[3] == 0) || (b[0] == 0 && b[1] == 0 && b[2] == 0xFE && b[3] == 0xFF)))
            {
                return "utf-32";
            }

            if (b.Length >= 2 && ((b[0] == 0xFF && b[1] == 0xFE) || (b[0] == 0xFE && b[1] == 0xFF)))
            {
                return "utf-16";
            }

            if (b.Length >= 3 && b[0] == 0xEF && b[1] == 0xBB && b[2] == 0xBF)
            {
                return "utf-8-sig";
            }

            if (b.Length >= 4)
            {
                if (b[0] == 0)
                {
                    return b[1] != 0 ? "utf-16-be" : "utf-32-be";
                }

                if (b[1] == 0)
                {
                    return b[2] != 0 || b[3] != 0 ? "utf-16-le" : "utf-32-le";
                }
            }
            else if (b.Length == 2)
            {
                if (b[0] == 0)
                {
                    return "utf-16-be";
                }

                if (b[1] == 0)
                {
                    return "utf-16-le";
                }
            }

            return "utf-8";
        }

        private void SkipSpace()
        {
            while (at < text.Length && (text[at] is ' ' or '\t' or '\n' or '\r'))
            {
                at++;
            }
        }

        /// <summary>One open container: the dictionary and the key its next value belongs to, or the list.</summary>
        private sealed class Frame(Dictionary<string, object?>? members, List<object?>? items)
        {
            public string Key = "";

            public void Add(object? value)
            {
                if (members is not null)
                {
                    members[Key] = value;
                }
                else
                {
                    items!.Add(value);
                }
            }

            public bool Closes(char c) => c == (members is not null ? '}' : ']');

            public object Container => (object?)members ?? items!;

            public bool IsObject => members is not null;
        }

        /// <summary>One value and what it holds, read without recursion so that the depth is a limit and not a stack.</summary>
        private object? Document()
        {
            var open = new Stack<Frame>();
            while (true)
            {
                SkipSpace();
                if (at >= text.Length)
                {
                    throw new FormatException();
                }

                object? value;
                if (text[at] is '{' or '[')
                {
                    if (open.Count >= MaxDepth)
                    {
                        throw new FormatException();
                    }

                    var isObject = text[at++] == '{';
                    SkipSpace();
                    var closer = isObject ? '}' : ']';
                    if (at < text.Length && text[at] == closer)
                    {
                        at++;
                        value = isObject ? new Dictionary<string, object?>(StringComparer.Ordinal) : new List<object?>();
                    }
                    else
                    {
                        var frame = isObject
                            ? new Frame(new Dictionary<string, object?>(StringComparer.Ordinal), null)
                            : new Frame(null, new List<object?>());
                        open.Push(frame);
                        if (isObject)
                        {
                            frame.Key = Key();
                        }

                        continue;
                    }
                }
                else
                {
                    value = Scalar();
                }

                // The value is whole: it joins its container, and every container it ends is whole in turn.
                while (true)
                {
                    if (open.Count == 0)
                    {
                        return value;
                    }

                    var frame = open.Peek();
                    frame.Add(value);
                    SkipSpace();
                    if (at >= text.Length)
                    {
                        throw new FormatException();
                    }

                    var next = text[at++];
                    if (frame.Closes(next))
                    {
                        open.Pop();
                        value = frame.Container;
                        continue;
                    }

                    if (next != ',')
                    {
                        throw new FormatException();
                    }

                    if (frame.IsObject)
                    {
                        frame.Key = Key();
                    }

                    break;
                }
            }
        }

        /// <summary>A member's key and the colon after it.</summary>
        private string Key()
        {
            SkipSpace();
            if (at >= text.Length || text[at] != '"')
            {
                throw new FormatException();
            }

            var key = String();
            SkipSpace();
            if (at >= text.Length || text[at++] != ':')
            {
                throw new FormatException();
            }

            return key;
        }

        private object? Scalar()
        {
            switch (text[at])
            {
                case '"':
                    return String();
                case 'n' when Literal("null"):
                    return null;
                case 't' when Literal("true"):
                    return true;
                case 'f' when Literal("false"):
                    return false;
                case 'N' when Literal("NaN"):
                case 'I' when Literal("Infinity"):
                    return Fraction.Value;
                case '-' when Literal("-Infinity"):
                    return Fraction.Value;
                default:
                    return Number();
            }
        }

        private bool Literal(string word)
        {
            if (string.CompareOrdinal(text, at, word, 0, word.Length) != 0)
            {
                return false;
            }

            at += word.Length;
            return true;
        }

        private object Number()
        {
            var start = at;
            if (at < text.Length && text[at] == '-')
            {
                at++;
            }

            if (at >= text.Length || !IsDigit(text[at]))
            {
                throw new FormatException();
            }

            if (text[at] == '0')
            {
                at++;
            }
            else
            {
                Digits();
            }

            var integerEnd = at;
            var fractional = false;
            if (at + 1 < text.Length && text[at] == '.' && IsDigit(text[at + 1]))
            {
                at++;
                Digits();
                fractional = true;
            }

            if (at < text.Length && (text[at] is 'e' or 'E'))
            {
                var sign = at + 1 < text.Length && (text[at + 1] is '+' or '-') ? 1 : 0;
                if (at + 1 + sign < text.Length && IsDigit(text[at + 1 + sign]))
                {
                    at += 1 + sign;
                    Digits();
                    fractional = true;
                }
            }

            if (fractional)
            {
                return Fraction.Value;
            }

            if (integerEnd - start - (text[start] == '-' ? 1 : 0) > MaxIntegerDigits)
            {
                throw new FormatException();
            }

            return BigInteger.Parse(text.AsSpan(start, integerEnd - start), global::System.Globalization.NumberStyles.AllowLeadingSign, global::System.Globalization.CultureInfo.InvariantCulture);
        }

        private static bool IsDigit(char c) => c is >= '0' and <= '9';

        private void Digits()
        {
            while (at < text.Length && IsDigit(text[at]))
            {
                at++;
            }
        }

        private string String()
        {
            at++;
            var builder = new StringBuilder();
            while (true)
            {
                if (at >= text.Length)
                {
                    throw new FormatException();
                }

                var c = text[at++];
                if (c == '"')
                {
                    return builder.ToString();
                }

                if (c < ' ')
                {
                    throw new FormatException();
                }

                if (c != '\\')
                {
                    builder.Append(c);
                    continue;
                }

                if (at >= text.Length)
                {
                    throw new FormatException();
                }

                var escape = text[at++];
                switch (escape)
                {
                    case '"' or '\\' or '/':
                        builder.Append(escape);
                        break;
                    case 'b':
                        builder.Append('\b');
                        break;
                    case 'f':
                        builder.Append('\f');
                        break;
                    case 'n':
                        builder.Append('\n');
                        break;
                    case 'r':
                        builder.Append('\r');
                        break;
                    case 't':
                        builder.Append('\t');
                        break;
                    case 'u':
                        builder.Append(Hex4());
                        break;
                    default:
                        throw new FormatException();
                }
            }
        }

        private char Hex4()
        {
            if (at + 4 > text.Length)
            {
                throw new FormatException();
            }

            var digits = text.Substring(at, 4);
            if (!digits.All(Uri.IsHexDigit))
            {
                throw new FormatException();
            }

            at += 4;
            return (char)Convert.ToInt32(digits, 16);
        }
    }
}
