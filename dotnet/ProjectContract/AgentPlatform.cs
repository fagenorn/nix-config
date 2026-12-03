using global::System.Numerics;
using global::System.Runtime.InteropServices;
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
    private const int FileTypeMask = 0xF000;
    private const int RegularFile = 0x8000;
    private const int MaxDepth = 512;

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

        byte[] raw;
        switch (Classify(path))
        {
            case FileKind.Regular:
                try
                {
                    raw = global::System.IO.File.ReadAllBytes(path);
                }
                catch (Exception error) when (error is IOException or UnauthorizedAccessException)
                {
                    throw unreadable;
                }

                break;
            case FileKind.Absent:
                if (HasDanglingLink(path))
                {
                    throw unreadable;
                }

                return [];
            default:
                throw unreadable;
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

    // ---- the file's type, judged by stat so a FIFO with no writer is refused instead of waited for ----

    private enum FileKind { Regular, Absent, Other }

    [DllImport("libSystem.Native", EntryPoint = "SystemNative_Stat", SetLastError = true)]
    private static extern int Stat([MarshalAs(UnmanagedType.LPUTF8Str)] string path, byte[] status);

    private static FileKind Classify(string path)
    {
        var status = new byte[512];
        if (Stat(path, status) != 0)
        {
            return Marshal.GetLastPInvokeError() == NoSuchFile ? FileKind.Absent : FileKind.Other;
        }

        // The runtime's FileStatus: Flags (int) then Mode (int), the POSIX st_mode bits.
        var mode = BitConverter.ToInt32(status, 4);
        return (mode & FileTypeMask) == RegularFile ? FileKind.Regular : FileKind.Other;
    }

    /// <summary>A link at the path or at one of its directories whose target is missing (stat, since Path.Exists counts the link itself).</summary>
    private static bool HasDanglingLink(string path)
    {
        for (var current = path; current is not null; current = Path.GetDirectoryName(current))
        {
            if (new FileInfo(current).LinkTarget is not null && Classify(current) == FileKind.Absent)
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
    /// for an integer and <see cref="Fraction"/> for any other number. Nesting beyond 512 is a parse failure
    /// (Python would raise RecursionError).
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
            if (reader.text.StartsWith('﻿'))
            {
                throw new FormatException();
            }

            reader.SkipSpace();
            var value = reader.Value(0);
            reader.SkipSpace();
            return reader.at == reader.text.Length ? value : throw new FormatException();
        }

        private static string Decode(byte[] raw)
        {
            try
            {
                return Detect(raw) switch
                {
                    "utf-32" => new UTF32Encoding(raw[0] != 0xFF, false, true).GetString(raw, 4, raw.Length - 4),
                    "utf-16" => new UnicodeEncoding(raw[0] != 0xFF, false, true).GetString(raw, 2, raw.Length - 2),
                    "utf-8-sig" => new UTF8Encoding(false, true).GetString(raw, 3, raw.Length - 3),
                    "utf-16-be" => new UnicodeEncoding(true, false, true).GetString(raw),
                    "utf-16-le" => new UnicodeEncoding(false, false, true).GetString(raw),
                    "utf-32-be" => new UTF32Encoding(true, false, true).GetString(raw),
                    "utf-32-le" => new UTF32Encoding(false, false, true).GetString(raw),
                    _ => new UTF8Encoding(false, true).GetString(raw),
                };
            }
            catch (global::System.ArgumentException)
            {
                throw new FormatException();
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

        private object? Value(int depth)
        {
            if (at >= text.Length || depth > MaxDepth)
            {
                throw new FormatException();
            }

            switch (text[at])
            {
                case '"':
                    return String();
                case '{':
                    return Object(depth);
                case '[':
                    return Array(depth);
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

            return fractional ? Fraction.Value : BigInteger.Parse(text.AsSpan(start, integerEnd - start), global::System.Globalization.NumberStyles.AllowLeadingSign, global::System.Globalization.CultureInfo.InvariantCulture);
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

        private Dictionary<string, object?> Object(int depth)
        {
            at++;
            var members = new Dictionary<string, object?>(StringComparer.Ordinal);
            SkipSpace();
            if (at < text.Length && text[at] == '}')
            {
                at++;
                return members;
            }

            while (true)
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

                SkipSpace();
                members[key] = Value(depth + 1);
                SkipSpace();
                if (at >= text.Length)
                {
                    throw new FormatException();
                }

                var next = text[at++];
                if (next == '}')
                {
                    return members;
                }

                if (next != ',')
                {
                    throw new FormatException();
                }
            }
        }

        private List<object?> Array(int depth)
        {
            at++;
            var items = new List<object?>();
            SkipSpace();
            if (at < text.Length && text[at] == ']')
            {
                at++;
                return items;
            }

            while (true)
            {
                SkipSpace();
                items.Add(Value(depth + 1));
                SkipSpace();
                if (at >= text.Length)
                {
                    throw new FormatException();
                }

                var next = text[at++];
                if (next == ']')
                {
                    return items;
                }

                if (next != ',')
                {
                    throw new FormatException();
                }
            }
        }
    }
}
