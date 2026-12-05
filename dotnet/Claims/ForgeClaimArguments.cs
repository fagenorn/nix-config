using global::System.Globalization;
using global::System.Numerics;
using global::System.Text.RegularExpressions;
using static AgentTools.Claims.Argparse;

namespace AgentTools.Claims;

/// <summary>A validated forge-claim request.</summary>
public sealed record ClaimParsed(ForgeClaimRequest Request) : ParsedArguments;

/// <summary>A validated <c>forge-claim owner-action</c> request.</summary>
public sealed record OwnerActionParsed(OwnerActionRequest Request) : ParsedArguments;

/// <summary>
/// forge-claim's command line, as Python 3.13's argparse read it: the grammar of the five verbs, its error texts and its
/// order of checks, and the grammar of <c>owner-action post|end|status</c>. Pure: it returns every refusal as a value and never
/// calls gh. <c>land</c> goes on to <see cref="ForgeLandArguments"/>; every choice of the top-level parser is built.
/// </summary>
public static class ForgeClaimArguments
{
    internal const int MaxDigits = 4300;

    private static readonly string[] Verbs = ["acquire", "renew", "release", "park", "status"];
    private static readonly string[] Commands = [.. Verbs, "owner-action", "land"];

    internal const string RepoRegex = "[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+";
    private const string HolderRegex = "[A-Za-z0-9][A-Za-z0-9.-]*/[A-Za-z0-9][A-Za-z0-9._-]*";
    internal const string BranchRegex = "[A-Za-z0-9_][A-Za-z0-9_./-]*";
    private const string ReasonRegex = "[A-Za-z0-9._:/@+-]+";
    private const string StopRegex = "[a-z][a-z0-9-]*";

    private static readonly Option Help = new(["-h", "--help"], "help");
    private static readonly Option Repo = new(["--repo"], "repo", Required: true);
    private static readonly Option Issue = new(["--issue"], "issue", Required: true);
    private static readonly Option Holder = new(["--holder"], "holder", Required: true);
    private static readonly Option Branch = new(["--branch"], "branch");
    private static readonly Option Reason = new(["--reason"], "reason");
    private static readonly Option StopName = new(["--stop"], "stop", Required: true);
    private static readonly Option OwnerReason = new(["--reason"], "owner_reason", Required: true);
    private static readonly Option ItemsFile = new(["--items-file"], "items_file");
    private static readonly Option QuestionsFile = new(["--questions-file"], "questions_file");
    private static readonly Option Clears = new(["--clears"], "clears");

    private static readonly Dictionary<string, (Option[] Options, string Help)> Subcommands = new()
    {
        ["acquire"] = ([Help, Repo, Issue, Holder, Branch], ForgeClaimHelp.Acquire),
        ["renew"] = ([Help, Repo, Issue, Holder, Branch], ForgeClaimHelp.Renew),
        ["release"] = ([Help, Repo, Issue, Holder, Reason], ForgeClaimHelp.Release),
        ["park"] = ([Help, Repo, Issue, Holder, StopName], ForgeClaimHelp.Park),
        ["status"] = ([Help, Repo, Issue, Holder], ForgeClaimHelp.Status),
    };

    private static readonly Dictionary<string, (Option[] Options, string Help)> OwnerActions = new()
    {
        ["post"] = ([Help, Repo, Issue, Holder, OwnerReason, ItemsFile, QuestionsFile, Clears], ForgeClaimHelp.OwnerActionPost),
        ["end"] = ([Help, Repo, Issue, OwnerReason], ForgeClaimHelp.OwnerActionEnd),
        ["status"] = ([Help, Repo, Issue, OwnerReason], ForgeClaimHelp.OwnerActionStatus),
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
        var (command, rest) = Choose(argv, ForgeClaimHelp.Root, unrecognized, "command", Commands);
        if (command == "owner-action")
        {
            return ParseOwnerAction(argv[rest..], unrecognized);
        }

        if (command == "land")
        {
            return ForgeLandArguments.Parse(argv[rest..], unrecognized);
        }

        if (!Subcommands.TryGetValue(command, out var spec))
        {
            throw Refuse($"forge-claim {command} is not available here");
        }

        var values = ParseSubcommand(spec.Options, spec.Help, argv[rest..], unrecognized);
        RequireAll(spec.Options, values);

        if (unrecognized.Count > 0)
        {
            throw Refuse($"unrecognized arguments: {string.Join(' ', unrecognized)}");
        }

        return new ClaimParsed(Request(command, values));
    }

    // The parser's one positional, a choice of subparsers: the first value token (or the one after `--`), with the options of
    // that parser (only -h) and unknown flags walked past on the way.
    private static (string Choice, int After) Choose(string[] argv, string help, List<string> unrecognized, string dest, IReadOnlyList<string> choices)
    {
        string? chosen = null;
        var rest = argv.Length;
        for (var i = 0; i < argv.Length; i++)
        {
            if (argv[i] == "--")
            {
                if (i + 1 < argv.Length)
                {
                    chosen = argv[i + 1];
                    rest = i + 2;
                }

                break;
            }

            var token = Classify(argv[i], [Help]);
            if (token.Kind == Kind.Value)
            {
                chosen = argv[i];
                rest = i + 1;
                break;
            }

            if (token.Kind == Kind.Unknown)
            {
                unrecognized.Add(argv[i]);
                continue;
            }

            Reached(token, help);
        }

        if (chosen is null)
        {
            throw Refuse($"the following arguments are required: {dest}");
        }

        if (!choices.Contains(chosen))
        {
            throw Refuse($"argument {dest}: invalid choice: {PythonRepr.Of(chosen)} (choose from {string.Join(", ", choices)})");
        }

        return (chosen, rest);
    }

    private static OwnerActionParsed ParseOwnerAction(string[] argv, List<string> unrecognized)
    {
        var (action, rest) = Choose(argv, ForgeClaimHelp.OwnerAction, unrecognized, "action", OwnerActionPrompt.Actions);
        var spec = OwnerActions[action];
        var values = ParseSubcommand(spec.Options, spec.Help, argv[rest..], unrecognized);
        RequireAll(spec.Options, values);
        if (unrecognized.Count > 0)
        {
            throw Refuse($"unrecognized arguments: {string.Join(' ', unrecognized)}");
        }

        return new OwnerActionParsed(new OwnerActionRequest(
            action,
            values["repo"],
            BigInteger.Parse(values["issue"], CultureInfo.InvariantCulture),
            values["owner_reason"],
            values.GetValueOrDefault("holder"),
            values.GetValueOrDefault("items_file"),
            values.GetValueOrDefault("questions_file"),
            values.GetValueOrDefault("clears")));
    }

    private static void RequireAll(Option[] options, Dictionary<string, string> values)
    {
        var missing = options.Where(option => option.Required && !values.ContainsKey(option.Dest)).Select(option => option.Names[0]).ToList();
        if (missing.Count > 0)
        {
            throw Refuse($"the following arguments are required: {string.Join(", ", missing)}");
        }
    }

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

        if (option.Dest == "owner_reason" && !OwnerActionPrompt.Reasons.Contains(value))
        {
            throw Refuse($"argument --reason: invalid choice: {PythonRepr.Of(value)} (choose from {string.Join(", ", OwnerActionPrompt.Reasons)})");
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
}
