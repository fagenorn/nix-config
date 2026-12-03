using global::System.Text.RegularExpressions;

namespace AgentTools.Claims;

/// <summary>The token walk of Python 3.13's argparse that forge-issue and forge-claim share: what a token is to one parser
/// (an exact option, an <c>--name=value</c>, a short-option cluster, an unambiguous prefix, a value, an unknown flag), when an
/// ambiguous prefix or <c>-h</c> ends the parse, and the value types they carry. A fix to argparse compatibility lands here
/// and reaches both commands.</summary>
internal static class Argparse
{
    private static readonly Regex NegativeNumber = new(@"^-\d+$|^-\d*\.\d+$", RegexOptions.CultureInvariant);

    /// <summary>What a token is to one parser. An ambiguous prefix is a refusal only when the walk reaches it
    /// (<see cref="Reached"/>).</summary>
    internal static Token Classify(string token, IReadOnlyList<Option> options)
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

    internal static Option? Named(IReadOnlyList<Option> options, string name) => options.FirstOrDefault(option => option.Names.Contains(name));

    /// <summary>The walk has reached an option token: an ambiguous one is refused, and help ends the parse.</summary>
    internal static void Reached(Token token, string help)
    {
        if (token.Kind == Kind.Ambiguous)
        {
            throw Refuse(token.Explicit!);
        }

        if (token.Option is not { Names: ["-h", "--help"] })
        {
            return;
        }

        if (token.Explicit is { } given && (token.Separated || given.StartsWith('-')))
        {
            throw Refuse($"argument -h/--help: ignored explicit argument {PythonRepr.Of(given)}");
        }

        throw new Stop(new HelpRequested(help));
    }

    internal static Stop Refuse(string message) => new(new UsageRefused(message));

    internal sealed class Stop(ParsedArguments result) : Exception
    {
        public ParsedArguments Result { get; } = result;
    }

    internal enum Kind
    {
        Value,
        Unknown,
        Option,
        Ambiguous,
    }

    internal sealed record Token(Kind Kind, Option? Option = null, string? Explicit = null, bool Separated = false)
    {
        public static readonly Token Value = new(Kind.Value);

        public static readonly Token Unknown = new(Kind.Unknown);
    }

    internal sealed record Option(string[] Names, string Dest, bool Append = false, bool Required = false);
}
