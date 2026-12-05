using global::System.Globalization;
using global::System.Numerics;
using global::System.Text.RegularExpressions;
using static AgentTools.Claims.Argparse;

namespace AgentTools.Claims;

/// <summary>A validated <c>forge-claim land</c> request.</summary>
public sealed record LandParsed(LandRequest Request) : ParsedArguments;

/// <summary>
/// <c>forge-claim land</c>'s command line, as Python 3.13's argparse read it: the nested subparser of the seven actions with
/// its store_true flags, hidden options, error texts and order of checks. Pure: it returns every refusal as a value.
/// </summary>
internal static class ForgeLandArguments
{
    private const string ShaRegex = "[0-9a-f]{40}";

    private static readonly Option Help = new(["-h", "--help"], "help");
    private static readonly Option Repo = new(["--repo"], "repo", Required: true);
    private static readonly Option Branch = new(["--branch"], "branch", Required: true);
    private static readonly Option Sha = new(["--sha"], "sha", Required: true);
    private static readonly Option Wait = new(["--wait"], "wait");
    private static readonly Option Release = new(["--release"], "release");
    private static readonly Option FollowHead = new(["--follow-head"], "follow_head");
    private static readonly Option Lease = new(["--lease"], "lease");
    private static readonly Option KeepPlace = new(["--keep-place"], "keep_place");
    private static readonly Option Since = new(["--since"], "since");
    private static readonly Option KeepSince = new(["--since"], "since", Required: true);
    private static readonly Option Seconds = new(["--seconds"], "seconds");
    private static readonly Option Detach = new(["--detach"], "detach");
    private static readonly Option Pr = new(["--pr"], "pr", Required: true);
    private static readonly Option Owner = new(["--owner"], "owner");
    private static readonly Option OwnerStart = new(["--owner-start"], "owner_start");
    private static readonly Option Bound = new(["--bound"], "bound");
    private static readonly Option Tries = new(["--tries"], "tries");
    private static readonly Option FromStep = new(["--from-step"], "from_step");

    // The store_true options: argparse gives them no value, so an explicit `--wait=x` is refused.
    private static readonly HashSet<string> Flags = ["wait", "release", "follow_head", "lease", "keep_place", "detach", "from_step"];

    private static readonly Dictionary<string, (Option[] Options, string Help)> Subcommands = new()
    {
        ["acquire"] = ([Help, Repo, Branch, Sha, Wait, Release, FollowHead, Lease, Bound, Tries], ForgeLandHelp.Acquire),
        ["release"] = ([Help, Repo, Branch, Sha, Tries, KeepPlace, Since, FromStep], ForgeLandHelp.Release),
        ["status"] = ([Help, Repo, Branch, Sha], ForgeLandHelp.Status),
        ["refresh"] = ([Help, Repo, Branch, Sha], ForgeLandHelp.Refresh),
        ["hold"] = ([Help, Repo, Branch, Sha, Seconds, Detach, Owner, OwnerStart], ForgeLandHelp.Hold),
        ["keep"] = ([Help, Repo, Branch, Sha, Pr, KeepSince, Seconds, Owner, OwnerStart], ForgeLandHelp.Keep),
        ["forget"] = ([Help, Repo, Branch, Pr], ForgeLandHelp.Forget),
    };

    private static readonly Dictionary<string, (Regex Pattern, string Source)> Patterns = new()
    {
        ["repo"] = (Whole(ForgeClaimArguments.RepoRegex), ForgeClaimArguments.RepoRegex),
        ["branch"] = (Whole(ForgeClaimArguments.BranchRegex), ForgeClaimArguments.BranchRegex),
        ["sha"] = (Whole(ShaRegex), ShaRegex),
    };

    /// <summary>Whether <paramref name="name"/> is an action the parser takes.</summary>
    internal static bool IsAction(string name) => Subcommands.ContainsKey(name);

    private static readonly Regex Digits = new(@"\A[0-9]+\z", RegexOptions.CultureInvariant);

    private static Regex Whole(string regex) => new(@"\A(?:" + regex + @")\z", RegexOptions.CultureInvariant);

    /// <summary>Parses what follows <c>land</c> on the command line; <paramref name="unrecognized"/> carries the tokens the
    /// parsers above this one did not recognise, and gains this level's and the action's, in argparse's order.</summary>
    internal static ParsedArguments Parse(string[] argv, List<string> unrecognized)
    {
        string? action = null;
        var rest = argv.Length;
        for (var i = 0; i < argv.Length; i++)
        {
            if (argv[i] == "--")
            {
                if (i + 1 < argv.Length)
                {
                    action = argv[i + 1];
                    rest = i + 2;
                }

                break;
            }

            var token = Classify(argv[i], [Help]);
            if (token.Kind == Kind.Value)
            {
                action = argv[i];
                rest = i + 1;
                break;
            }

            if (token.Kind == Kind.Unknown)
            {
                unrecognized.Add(argv[i]);
                continue;
            }

            Reached(token, ForgeLandHelp.Land);
        }

        if (action is null)
        {
            throw Refuse("the following arguments are required: action");
        }

        if (!IsAction(action))
        {
            throw Refuse($"argument action: invalid choice: {PythonRepr.Of(action)} (choose from {string.Join(", ", Subcommands.Keys)})");
        }

        var (options, help) = Subcommands[action];
        var (values, flags) = ParseAction(options, help, argv[rest..], unrecognized);
        var missing = options.Where(option => option.Required && !values.ContainsKey(option.Dest)).Select(option => option.Names[0]).ToList();
        if (missing.Count > 0)
        {
            throw Refuse($"the following arguments are required: {string.Join(", ", missing)}");
        }

        if (unrecognized.Count > 0)
        {
            throw Refuse($"unrecognized arguments: {string.Join(' ', unrecognized)}");
        }

        return new LandParsed(Request(action, values, flags));
    }

    private static (Dictionary<string, string> Values, HashSet<string> Flags) ParseAction(Option[] options, string help, string[] argv, List<string> unrecognized)
    {
        var values = new Dictionary<string, string>();
        var flags = new HashSet<string>();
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
            if (Flags.Contains(option.Dest))
            {
                if (token.Explicit is { } given)
                {
                    throw Refuse($"argument {string.Join('/', option.Names)}: ignored explicit argument {PythonRepr.Of(given)}");
                }

                flags.Add(option.Dest);
                continue;
            }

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

        return (values, flags);
    }

    private static string Checked(Option option, string value)
    {
        var name = option.Names[0];
        switch (option.Dest)
        {
            case "pr":
                // `re.fullmatch("[0-9]+", value)`, then int(), which Python 3.13 refuses beyond 4300 digits.
                if (!Digits.IsMatch(value) || BelowOne(value, name, "_issue"))
                {
                    throw Refuse($"argument {name}: issue {PythonRepr.Of(value)} is not an integer of at least 1");
                }

                return value;
            case "since":
                if (!Digits.IsMatch(value))
                {
                    throw Refuse($"argument {name}: {PythonRepr.Of(value)} is not a non-negative integer");
                }

                TooLong(value, name, "_seconds");
                return value;
            case "seconds":
                if (!Digits.IsMatch(value))
                {
                    throw Refuse($"argument {name}: seconds {PythonRepr.Of(value)} is not an integer from 0 to {ForgeLand.HoldMax}");
                }

                TooLong(value, name, "_hold_seconds");
                if (BigInteger.Parse(value, CultureInfo.InvariantCulture) > ForgeLand.HoldMax)
                {
                    throw Refuse($"argument {name}: seconds {PythonRepr.Of(value)} is not an integer from 0 to {ForgeLand.HoldMax}");
                }

                return value;
            case "bound":
                return Ranged(value, name, 0, ForgeLand.Bound);
            case "tries":
                return Ranged(value, name, 1, ForgeClaimCommand.Tries);
            case "owner":
                if (ParseInt(value) is not { } owner)
                {
                    throw Refuse($"argument {name}: invalid int value: {PythonRepr.Of(value)}");
                }

                return owner.ToString(CultureInfo.InvariantCulture);
            default:
                if (Patterns.TryGetValue(option.Dest, out var pattern) && !pattern.Pattern.IsMatch(value))
                {
                    throw Refuse($"argument {name}: {option.Dest} {PythonRepr.Of(value)} is outside {pattern.Source}");
                }

                return value;
        }
    }

    // `_ranged(low, high, what)`: `re.fullmatch("[0-9]+", value)`, then int() (refused beyond 4300 digits, as the type function `parse`), in range.
    private static string Ranged(string value, string name, int low, double high)
    {
        if (Digits.IsMatch(value))
        {
            TooLong(value, name, "parse");
        }

        if (!Digits.IsMatch(value) || BigInteger.Parse(value, CultureInfo.InvariantCulture) < low || BigInteger.Parse(value, CultureInfo.InvariantCulture) > (BigInteger)high)
        {
            throw Refuse($"argument {name}: {name[2..]} {PythonRepr.Of(value)} is not an integer from {low} to {high.ToString(CultureInfo.InvariantCulture)}");
        }

        return value;
    }

    // Python's int(str): surrounding whitespace, an optional sign, decimal digits (any script) with single underscores
    // between them; more than 4300 digits is a ValueError.
    private static BigInteger? ParseInt(string text)
    {
        var body = text.Trim();
        var negative = body.StartsWith('-');
        if (body.StartsWith('-') || body.StartsWith('+'))
        {
            body = body[1..];
        }

        var digits = new global::System.Text.StringBuilder();
        var previousUnderscore = true;
        foreach (var rune in body.EnumerateRunes())
        {
            if (rune.Value == '_' && !previousUnderscore)
            {
                previousUnderscore = true;
                continue;
            }

            if (global::System.Text.Rune.GetUnicodeCategory(rune) != global::System.Globalization.UnicodeCategory.DecimalDigitNumber)
            {
                return null;
            }

            digits.Append((char)('0' + (int)global::System.Text.Rune.GetNumericValue(rune)));
            previousUnderscore = false;
        }

        if (digits.Length == 0 || previousUnderscore || digits.Length > ForgeClaimArguments.MaxDigits)
        {
            return null;
        }

        var value = BigInteger.Parse(digits.ToString(), CultureInfo.InvariantCulture);
        return negative ? -value : value;
    }

    private static bool BelowOne(string value, string name, string type)
    {
        TooLong(value, name, type);
        return BigInteger.Parse(value, CultureInfo.InvariantCulture) < 1;
    }

    // Python 3.13's int() refuses more than 4300 digits; argparse reports that ValueError as an invalid value of the type function.
    private static void TooLong(string value, string name, string type)
    {
        if (value.Length > ForgeClaimArguments.MaxDigits)
        {
            throw Refuse($"argument {name}: invalid {type} value: {PythonRepr.Of(value)}");
        }
    }

    private static LandRequest Request(string action, Dictionary<string, string> values, HashSet<string> flags)
    {
        BigInteger? Number(string key) => values.TryGetValue(key, out var text) ? BigInteger.Parse(text, CultureInfo.InvariantCulture) : null;
        return new LandRequest(action, values["repo"], values["branch"], values.GetValueOrDefault("sha", ""))
        {
            Wait = flags.Contains("wait"),
            Release = flags.Contains("release"),
            FollowHead = flags.Contains("follow_head"),
            Lease = flags.Contains("lease"),
            KeepPlace = flags.Contains("keep_place"),
            Since = Number("since"),
            Pr = Number("pr"),
            Seconds = Number("seconds") ?? (action == "keep" ? ForgeLand.HoldBound : 0),
            Detach = flags.Contains("detach"),
            Owner = Number("owner"),
            OwnerStart = values.GetValueOrDefault("owner_start"),
            Bound = Number("bound"),
            Tries = Number("tries"),
            FromStep = flags.Contains("from_step"),
        };
    }
}
