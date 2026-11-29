using global::System.Globalization;
using global::System.Numerics;
using global::System.Text;
using global::System.Text.RegularExpressions;

namespace AgentTools.Claims;

/// <summary>What forge-issue's argv came to: a help text to print, a usage refusal, or a validated request.</summary>
public abstract record ParsedArguments;

public sealed record HelpRequested(string Text) : ParsedArguments;

public sealed record UsageRefused(string Message) : ParsedArguments;

public sealed record RequestParsed(ForgeIssueRequest Request) : ParsedArguments;

/// <summary>
/// forge-issue's command line, as Python 3.13's argparse read it: the grammar, its error texts and its order of checks.
/// Pure: it reads the <c>--body-file</c> bytes itself, returns every refusal as a value and never calls gh.
/// </summary>
public static class ForgeIssueArguments
{
    private const int MaxDigits = 4300;

    private static readonly string[] Commands = ["create", "link", "read"];

    private static readonly Option Help = new(["-h", "--help"], "help");
    private static readonly Option Repo = new(["--repo"], "repo", Required: true);
    private static readonly Option BlockedBy = new(["--blocked-by"], "blocked_by", Append: true);
    private static readonly Option Blocks = new(["--blocks"], "blocks", Append: true);
    private static readonly Option Title = new(["--title"], "title", Required: true);
    private static readonly Option BodyFile = new(["--body-file"], "body_file", Required: true);
    private static readonly Option Label = new(["--label"], "label", Append: true);
    private static readonly Option Issue = new(["--issue"], "issue", Required: true);

    private static readonly Dictionary<string, (Option[] Options, string Help)> Subcommands = new()
    {
        ["create"] = ([Help, Repo, BlockedBy, Blocks, Title, BodyFile, Label], ForgeIssueHelp.Create),
        ["link"] = ([Help, Repo, BlockedBy, Blocks, Issue], ForgeIssueHelp.Link),
        ["read"] = ([Help, Repo, Issue], ForgeIssueHelp.Read),
    };

    private static readonly Regex RepoPattern = new(@"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\z", RegexOptions.CultureInvariant);
    private static readonly Regex NumberPattern = new(@"^[1-9][0-9]*\z", RegexOptions.CultureInvariant);
    private static readonly Regex NegativeNumber = new(@"^-\d+$|^-\d*\.\d+$", RegexOptions.CultureInvariant);
    private static readonly UTF8Encoding StrictUtf8 = new(false, true);

    public static ParsedArguments Parse(IReadOnlyList<string> argv)
    {
        try
        {
            return ParseCore([.. argv]);
        }
        catch (Stop stop)
        {
            return stop.Result;
        }
    }

    private static ParsedArguments ParseCore(string[] argv)
    {
        var unrecognized = new List<string>();
        string? command = null;
        var rest = argv.Length;
        for (var i = 0; i < argv.Length; i++)
        {
            if (argv[i] == "--")
            {
                if (i + 1 < argv.Length)
                {
                    command = argv[i + 1];
                    rest = i + 2;
                }

                break;
            }

            var token = Classify(argv[i], [Help]);
            if (token.Kind == Kind.Value)
            {
                command = argv[i];
                rest = i + 1;
                break;
            }

            if (token.Kind == Kind.Unknown)
            {
                unrecognized.Add(argv[i]);
                continue;
            }

            Reached(token, ForgeIssueHelp.Root);
        }

        if (command is null)
        {
            throw Refuse("the following arguments are required: command");
        }

        if (!Subcommands.TryGetValue(command, out var spec))
        {
            throw Refuse($"argument command: invalid choice: {PythonRepr.Of(command)} (choose from {string.Join(", ", Commands)})");
        }

        var values = ParseSubcommand(spec.Options, spec.Help, argv[rest..], unrecognized);
        var missing = spec.Options.Where(option => option.Required && !values.ContainsKey(option.Dest)).Select(option => option.Names[0]).ToList();
        if (missing.Count > 0)
        {
            throw Refuse($"the following arguments are required: {string.Join(", ", missing)}");
        }

        if (unrecognized.Count > 0)
        {
            throw Refuse($"unrecognized arguments: {string.Join(' ', unrecognized)}");
        }

        return new RequestParsed(Request(command, values));
    }

    /// <summary>What a token is to one parser. An ambiguous prefix is a refusal only when the walk reaches it
    /// (<see cref="Reached"/>).</summary>
    private static Token Classify(string token, IReadOnlyList<Option> options)
    {
        if (token.Length == 0 || token[0] != '-')
        {
            return Token.Value;
        }

        if (Named(options, token) is { } exact)
        {
            return new Token(Kind.Option, exact);
        }

        if (token == "-")
        {
            return Token.Value;
        }

        var at = token.IndexOf('=', StringComparison.Ordinal);
        var name = at >= 0 ? token[..at] : token;
        if (at >= 0 && Named(options, name) is { } given)
        {
            return new Token(Kind.Option, given, token[(at + 1)..], Separated: true);
        }

        if (token.Length > 2 && token[1] != '-' && Named(options, token[..2]) is { } cluster)
        {
            return new Token(Kind.Option, cluster, token[2..]);
        }

        var matches = options.SelectMany(option => option.Names).Where(candidate => candidate.StartsWith(name, StringComparison.Ordinal)).ToList();
        if (matches.Count > 1)
        {
            return new Token(Kind.Ambiguous, Explicit: $"ambiguous option: {token} could match {string.Join(", ", matches)}");
        }

        if (matches.Count == 1)
        {
            return new Token(Kind.Option, Named(options, matches[0]), at >= 0 ? token[(at + 1)..] : null, Separated: at >= 0);
        }

        return NegativeNumber.IsMatch(token) || token.Contains(' ') ? Token.Value : Token.Unknown;
    }

    private static Option? Named(IReadOnlyList<Option> options, string name) => options.FirstOrDefault(option => option.Names.Contains(name));

    private static Dictionary<string, List<string>> ParseSubcommand(Option[] options, string help, string[] argv, List<string> unrecognized)
    {
        var values = new Dictionary<string, List<string>>();
        for (var i = 0; i < argv.Length; i++)
        {
            if (argv[i] == "--")
            {
                unrecognized.AddRange(argv[i..]);
                break;
            }

            var token = Classify(argv[i], options);
            if (token.Kind is Kind.Value or Kind.Unknown)
            {
                unrecognized.Add(argv[i]);
                continue;
            }

            Reached(token, help);
            var option = token.Option!;
            string raw;
            if (token.Explicit is not null)
            {
                raw = token.Explicit;
            }
            else if (i + 1 < argv.Length && argv[i + 1] != "--" && Classify(argv[i + 1], options).Kind == Kind.Value)
            {
                raw = argv[++i];
            }
            else
            {
                throw Refuse($"argument {string.Join('/', option.Names)}: expected one argument");
            }

            Store(values, option, Checked(option, raw));
        }

        return values;
    }

    /// <summary>The walk has reached an option token: an ambiguous one is refused, and help ends the parse.</summary>
    private static void Reached(Token token, string help)
    {
        if (token.Kind == Kind.Ambiguous)
        {
            throw Refuse(token.Explicit!);
        }

        if (!ReferenceEquals(token.Option, Help))
        {
            return;
        }

        if (token.Explicit is { } given && (token.Separated || given.StartsWith('-')))
        {
            throw Refuse($"argument -h/--help: ignored explicit argument {PythonRepr.Of(given)}");
        }

        throw new Stop(new HelpRequested(help));
    }

    private static void Store(Dictionary<string, List<string>> values, Option option, string value)
    {
        if (option.Append && values.TryGetValue(option.Dest, out var list))
        {
            list.Add(value);
        }
        else
        {
            values[option.Dest] = [value];
        }
    }

    private static string Checked(Option option, string value) => option.Dest switch
    {
        "repo" when !RepoPattern.IsMatch(value) => throw Refuse($"argument --repo: repository {PythonRepr.Of(value)} is not <owner>/<name>"),
        "blocked_by" or "blocks" or "issue" when !NumberPattern.IsMatch(value) =>
            throw Refuse($"argument {option.Names[0]}: issue number {PythonRepr.Of(value)} is outside [1-9][0-9]*"),
        // Python 3.13's int() refuses more than 4300 digits, which argparse reports as an invalid value of the
        // type function.
        "blocked_by" or "blocks" or "issue" when value.Length > MaxDigits =>
            throw Refuse($"argument {option.Names[0]}: invalid _number value: {PythonRepr.Of(value)}"),
        "label" when value.Length == 0 => throw Refuse("argument --label: a label must not be empty"),
        _ => value,
    };

    private static ForgeIssueRequest Request(string command, Dictionary<string, List<string>> values)
    {
        var blockedBy = Numbers(values, "blocked_by");
        var blocks = Numbers(values, "blocks");
        if (command == "read")
        {
            return new ReadRequest(Last(values, "repo"), Numbers(values, "issue")[^1]);
        }

        var numbers = blockedBy.Concat(blocks).ToList();
        if (numbers.Distinct().Count() != numbers.Count)
        {
            throw Refuse("an issue number is repeated within or across --blocked-by and --blocks");
        }

        if (command == "link")
        {
            var issue = Numbers(values, "issue")[^1];
            if (numbers.Contains(issue))
            {
                throw Refuse("--issue cannot be one of its own blockers or blocked issues");
            }

            if (numbers.Count == 0)
            {
                throw Refuse("link needs at least one --blocked-by or --blocks");
            }

            return new LinkRequest(Last(values, "repo"), issue, blockedBy, blocks);
        }

        var title = Last(values, "title");
        if (title.All(IsPythonSpace))
        {
            throw Refuse("--title is empty");
        }

        var labels = values.TryGetValue("label", out var given) ? given : [];
        return new CreateRequest(Last(values, "repo"), title, ReadBody(Last(values, "body_file")), labels, blockedBy, blocks);
    }

    /// <summary>Python's <c>str.isspace</c> for one character: Unicode white space and the separators U+001C to
    /// U+001F.</summary>
    private static bool IsPythonSpace(char c) => char.IsWhiteSpace(c) || c is >= '\u001C' and <= '\u001F';

    private static string Last(Dictionary<string, List<string>> values, string dest) => values[dest][^1];

    private static List<BigInteger> Numbers(Dictionary<string, List<string>> values, string dest) =>
        values.TryGetValue(dest, out var given) ? [.. given.Select(text => BigInteger.Parse(text, CultureInfo.InvariantCulture))] : [];

    private static string ReadBody(string path)
    {
        try
        {
            var opened = KernelPath.Resolve(path);
            if (Directory.Exists(opened)) // the walk of Python's Path("") ends in the current directory
            {
                throw Refuse($"cannot read --body-file {path}: [Errno 21] Is a directory: {PythonRepr.Of(PosixText(path))}");
            }

            var bytes = File.ReadAllBytes(opened);
            if (Undecodable(bytes) is { } reason)
            {
                throw Refuse($"cannot read --body-file {path}: {reason}");
            }

            return StrictUtf8.GetString(bytes);
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or ArgumentException or NotSupportedException)
        {
            var reason = error switch
            {
                FileNotFoundException or DirectoryNotFoundException => "[Errno 2] No such file or directory",
                NotADirectoryException => "[Errno 20] Not a directory",
                SymbolicLinkLoopException => $"[Errno {(OperatingSystem.IsMacOS() ? 62 : 40)}] Too many levels of symbolic links",
                UnauthorizedAccessException => "[Errno 13] Permission denied",
                _ => "[Errno 5] Input/output error",
            };
            throw Refuse($"cannot read --body-file {path}: {reason}: {PythonRepr.Of(PosixText(path))}");
        }
    }

    /// <summary>Python's UnicodeDecodeError text for the first malformed byte, or null for UTF-8 bytes.</summary>
    private static string? Undecodable(byte[] bytes)
    {
        for (var i = 0; i < bytes.Length;)
        {
            if (Rune.DecodeFromUtf8(bytes.AsSpan(i), out _, out var used) == global::System.Buffers.OperationStatus.Done)
            {
                i += used;
                continue;
            }

            var first = bytes[i];
            var why = first is >= 0x80 and <= 0xC1 or >= 0xF5 ? "invalid start byte" : "invalid continuation byte";
            return $"'utf-8' codec can't decode byte 0x{first:x2} in position {i}: {why}";
        }

        return null;
    }

    /// <summary>The path as Python's <c>Path</c> spells it in an OSError: no empty or <c>.</c> segments, an empty
    /// path is <c>.</c>.</summary>
    private static string PosixText(string path)
    {
        var rooted = path.StartsWith('/');
        var lead = path.StartsWith("//", StringComparison.Ordinal) && !path.StartsWith("///", StringComparison.Ordinal) ? "//" : rooted ? "/" : "";
        var joined = string.Join('/', path.Split('/').Where(part => part.Length > 0 && part != "."));
        return lead + joined is { Length: > 0 } text ? text : ".";
    }

    private static Stop Refuse(string message) => new(new UsageRefused(message));

    private sealed class Stop(ParsedArguments result) : Exception
    {
        public ParsedArguments Result { get; } = result;
    }

    private enum Kind
    {
        Value,
        Unknown,
        Option,
        Ambiguous,
    }

    private sealed record Token(Kind Kind, Option? Option = null, string? Explicit = null, bool Separated = false)
    {
        public static readonly Token Value = new(Kind.Value);

        public static readonly Token Unknown = new(Kind.Unknown);
    }

    private sealed record Option(string[] Names, string Dest, bool Append = false, bool Required = false);
}
