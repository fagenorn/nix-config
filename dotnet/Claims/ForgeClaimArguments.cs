using global::System.Globalization;
using global::System.Numerics;
using global::System.Text.RegularExpressions;

namespace AgentTools.Claims;

/// <summary>A validated forge-claim request.</summary>
public sealed record ClaimParsed(ForgeClaimRequest Request) : ParsedArguments;

/// <summary>
/// forge-claim's command line, as Python 3.13's argparse read it: the grammar of the five verbs, its error texts and its
/// order of checks. Pure: it returns every refusal as a value and never calls gh. <c>owner-action</c> and <c>land</c> are
/// choices of the top-level parser but are not built here: they are refused as usage.
/// </summary>
public static class ForgeClaimArguments
{
    private const int MaxDigits = 4300;

    private static readonly string[] Verbs = ["acquire", "renew", "release", "park", "status"];
    private static readonly string[] Commands = [.. Verbs, "owner-action", "land"];

    private const string RepoRegex = "[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+";
    private const string HolderRegex = "[A-Za-z0-9][A-Za-z0-9.-]*/[A-Za-z0-9][A-Za-z0-9._-]*";
    private const string BranchRegex = "[A-Za-z0-9_][A-Za-z0-9_./-]*";
    private const string ReasonRegex = "[A-Za-z0-9._:/@+-]+";
    private const string StopRegex = "[a-z][a-z0-9-]*";

    private static readonly Option Help = new(["-h", "--help"], "help");
    private static readonly Option Repo = new(["--repo"], "repo", Required: true);
    private static readonly Option Issue = new(["--issue"], "issue", Required: true);
    private static readonly Option Holder = new(["--holder"], "holder", Required: true);
    private static readonly Option Branch = new(["--branch"], "branch");
    private static readonly Option Reason = new(["--reason"], "reason");
    private static readonly Option StopName = new(["--stop"], "stop", Required: true);

    private static readonly Dictionary<string, (Option[] Options, string Help)> Subcommands = new()
    {
        ["acquire"] = ([Help, Repo, Issue, Holder, Branch], ForgeClaimHelp.Acquire),
        ["renew"] = ([Help, Repo, Issue, Holder, Branch], ForgeClaimHelp.Renew),
        ["release"] = ([Help, Repo, Issue, Holder, Reason], ForgeClaimHelp.Release),
        ["park"] = ([Help, Repo, Issue, Holder, StopName], ForgeClaimHelp.Park),
        ["status"] = ([Help, Repo, Issue, Holder], ForgeClaimHelp.Status),
    };

    private static readonly Dictionary<string, Regex> Patterns = new()
    {
        ["repo"] = Whole(RepoRegex),
        ["holder"] = Whole(HolderRegex),
        ["branch"] = Whole(BranchRegex),
        ["reason"] = Whole(ReasonRegex),
        ["stop"] = Whole(StopRegex),
    };

    private static readonly Dictionary<string, string> Sources = new()
    {
        ["repo"] = RepoRegex,
        ["holder"] = HolderRegex,
        ["branch"] = BranchRegex,
        ["reason"] = ReasonRegex,
        ["stop"] = StopRegex,
    };

    private static readonly Regex Digits = new(@"\A[0-9]+\z", RegexOptions.CultureInvariant);
    private static readonly Regex NegativeNumber = new(@"^-\d+$|^-\d*\.\d+$", RegexOptions.CultureInvariant);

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

    private static Regex Whole(string regex) => new(@"\A(?:" + regex + @")\z", RegexOptions.CultureInvariant);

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

            Reached(token, ForgeClaimHelp.Root);
        }

        if (command is null)
        {
            throw Refuse("the following arguments are required: command");
        }

        if (!Commands.Contains(command))
        {
            throw Refuse($"argument command: invalid choice: {PythonRepr.Of(command)} (choose from {string.Join(", ", Commands)})");
        }

        if (!Subcommands.TryGetValue(command, out var spec))
        {
            throw Refuse($"forge-claim {command} is not available here");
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

        return new ClaimParsed(Request(command, values));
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

    private static Dictionary<string, string> ParseSubcommand(Option[] options, string help, string[] argv, List<string> unrecognized)
    {
        var values = new Dictionary<string, string>();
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

            values[option.Dest] = Checked(option, raw);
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

    private static string Checked(Option option, string value)
    {
        if (option.Dest == "issue")
        {
            // `re.fullmatch("[0-9]+", value)`, then Python 3.13's int(), which refuses more than 4300 digits and which
            // argparse reports as an invalid value of the type function.
            if (!Digits.IsMatch(value))
            {
                throw Refuse($"argument --issue: issue {PythonRepr.Of(value)} is not an integer of at least 1");
            }

            if (value.Length > MaxDigits)
            {
                throw Refuse($"argument --issue: invalid _issue value: {PythonRepr.Of(value)}");
            }

            if (BigInteger.Parse(value, CultureInfo.InvariantCulture) < 1)
            {
                throw Refuse($"argument --issue: issue {PythonRepr.Of(value)} is not an integer of at least 1");
            }

            return value;
        }

        if (Patterns.TryGetValue(option.Dest, out var pattern) && !pattern.IsMatch(value))
        {
            throw Refuse($"argument {option.Names[0]}: {option.Dest} {PythonRepr.Of(value)} is outside {Sources[option.Dest]}");
        }

        return value;
    }

    private static ForgeClaimRequest Request(string command, Dictionary<string, string> values)
    {
        var repo = values["repo"];
        var issue = BigInteger.Parse(values["issue"], CultureInfo.InvariantCulture);
        var holder = values["holder"];
        return command switch
        {
            "acquire" => new AcquireRequest(repo, issue, holder, values.GetValueOrDefault("branch")),
            "renew" => new RenewRequest(repo, issue, holder, values.GetValueOrDefault("branch")),
            "release" => new ReleaseRequest(repo, issue, holder, values.GetValueOrDefault("reason", "done")),
            "park" => new ParkRequest(repo, issue, holder, values["stop"]),
            _ => new StatusRequest(repo, issue, holder),
        };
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

    private sealed record Option(string[] Names, string Dest, bool Required = false);
}
