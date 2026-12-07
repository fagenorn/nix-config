using global::System.Globalization;
using global::System.Numerics;
using global::System.Text;

namespace AgentTools.Claims;

/// <summary>forge-issue's one output line: Python's <c>json.dumps(result, sort_keys=True)</c> with
/// <c>ensure_ascii</c>, plus a newline.</summary>
public static class PythonJson
{
    public static string Line(ForgeIssueResult r)
    {
        var members = new SortedDictionary<string, string>(StringComparer.Ordinal)
        {
            ["command"] = Text(r.Command),
            ["repo"] = Text(r.Repo),
            ["issue"] = r.Issue is { } issue ? issue.ToString(CultureInfo.InvariantCulture) : "null",
            ["verdict"] = Text(r.Verdict),
            ["blocked_by"] = List(r.BlockedBy),
            ["blocked_by_states"] = Map(r.BlockedByStates),
            ["blocks"] = List(r.Blocks),
            ["missing_blocked_by"] = Numbers(r.MissingBlockedBy),
            ["missing_blocks"] = Numbers(r.MissingBlocks),
            ["unexpected_blocked_by"] = List(r.UnexpectedBlockedBy),
            ["unexpected_blocks"] = List(r.UnexpectedBlocks),
            ["error"] = Text(r.Error),
            ["detail"] = Text(r.Detail),
        };
        return "{" + string.Join(", ", members.Select(member => Quote(member.Key) + ": " + member.Value)) + "}\n";
    }

    private static string Text(string? value) => value is null ? "null" : Quote(value);

    private static string List(IReadOnlyList<string>? values) =>
        values is null ? "null" : "[" + string.Join(", ", values.Select(Quote)) + "]";

    private static string Numbers(IReadOnlyList<BigInteger>? values) =>
        values is null ? "null" : "[" + string.Join(", ", values.Select(value => value.ToString(CultureInfo.InvariantCulture))) + "]";

    private static string Map(IReadOnlyDictionary<string, string>? values) =>
        values is null
            ? "null"
            : "{" + string.Join(", ", values.OrderBy(entry => entry.Key, StringComparer.Ordinal).Select(entry => Quote(entry.Key) + ": " + Quote(entry.Value))) + "}";

    internal static string Quote(string value)
    {
        var text = new StringBuilder("\"");
        foreach (var unit in value)
        {
            switch (unit)
            {
                case '"':
                    text.Append("\\\"");
                    break;
                case '\\':
                    text.Append("\\\\");
                    break;
                case '\n':
                    text.Append("\\n");
                    break;
                case '\r':
                    text.Append("\\r");
                    break;
                case '\t':
                    text.Append("\\t");
                    break;
                case '\b':
                    text.Append("\\b");
                    break;
                case '\f':
                    text.Append("\\f");
                    break;
                case >= ' ' and <= '~':
                    text.Append(unit);
                    break;
                default:
                    text.Append(CultureInfo.InvariantCulture, $"\\u{(int)unit:x4}");
                    break;
            }
        }

        return text.Append('"').ToString();
    }
}
