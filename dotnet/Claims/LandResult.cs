using global::System.Collections;
using global::System.Globalization;
using global::System.Numerics;

namespace AgentTools.Claims;

/// <summary>The keys of one <c>forge-claim land</c> answer: the eleven every answer carries, then the action's own
/// <paramref name="Extras"/> (a string, bool, integer, null, or a nested map or list of those), printed as Python's
/// <c>json.dumps(result, sort_keys=True)</c> and a newline.</summary>
public sealed record LandResult(
    string? Action,
    string? Repo,
    string? Branch,
    string? Sha,
    string Verdict,
    string? LockSha = null,
    BigInteger? Pr = null,
    string? By = null,
    string? TookOver = null,
    int? WaitedS = null,
    IReadOnlyDictionary<string, object?>? Extras = null)
{
    private static readonly string[] Actions = ["acquire", "release", "status", "refresh", "hold", "keep", "forget"];

    /// <summary>The answer of a usage error: only the action (when argv names one) is known, every other key null.</summary>
    public static LandResult Usage(IReadOnlyList<string> argv, string detail) =>
        new(
            argv.Count > 1 && Actions.Contains(argv[1]) ? argv[1] : null,
            null,
            null,
            null,
            "error",
            Extras: new Dictionary<string, object?> { ["error"] = "usage", ["detail"] = detail });

    public string Line()
    {
        var members = new Dictionary<string, object?>
        {
            ["command"] = "land",
            ["action"] = Action,
            ["repo"] = Repo,
            ["branch"] = Branch,
            ["sha"] = Sha,
            ["verdict"] = Verdict,
            ["lock_sha"] = LockSha,
            ["pr"] = Pr,
            ["by"] = By,
            ["took_over"] = TookOver,
            ["waited_s"] = WaitedS,
        };
        foreach (var extra in Extras ?? new Dictionary<string, object?>())
        {
            members[extra.Key] = extra.Value;
        }

        return Render(members) + "\n";
    }

    private static string Render(object? value) => value switch
    {
        null => "null",
        string text => PythonJson.Quote(text),
        bool flag => flag ? "true" : "false",
        int number => number.ToString(CultureInfo.InvariantCulture),
        long number => number.ToString(CultureInfo.InvariantCulture),
        BigInteger number => number.ToString(CultureInfo.InvariantCulture),
        IDictionary<string, object?> map => "{" + string.Join(", ", map.OrderBy(member => member.Key, StringComparer.Ordinal).Select(member => PythonJson.Quote(member.Key) + ": " + Render(member.Value))) + "}",
        IReadOnlyList<object?> list => "[" + string.Join(", ", list.Select(Render)) + "]",
        IReadOnlyDictionary<string, object?> map => Render(map.ToDictionary(member => member.Key, member => member.Value)),
        _ => throw new ArgumentException($"cannot print {value.GetType().Name} as JSON", nameof(value)),
    };
}
