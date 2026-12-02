using global::System.Globalization;
using global::System.Numerics;
using global::System.Text;
using global::System.Text.Json;
using global::System.Text.RegularExpressions;
using AgentTools.System;

namespace AgentTools.Claims;

/// <summary>Race-safe machine state on issue comments, as <c>agent_tools.claims.forge_markers</c>: a marker is a comment
/// whose first line is <c>&lt;!-- agent:KIND v1 key=value ... --&gt;</c>, a repeated key making it none (D1). This
/// is the pure half: the grammar, liveness (D9) and the contest (D2), reading no clock and calling no forge.</summary>
public static partial class ForgeMarkers
{
    public const string EndKind = "end";

    private const string Kind = "[a-z][a-z0-9-]*";
    private const string Key = "[a-z][a-z0-9_]*";
    private const string Value = "[A-Za-z0-9._:/@+-]+";

    private static readonly string[] Instants =
    [
        "yyyy-MM-dd'T'HH:mm:ss", "yyyy-MM-dd'T'HH:mm:ss.FFFFFFF", "yyyy-MM-dd'T'HH:mm:sszzz", "yyyy-MM-dd'T'HH:mm:ss.FFFFFFFzzz",
    ];

    /// <summary>The comment body of a marker; <see cref="ArgumentException"/> for anything outside the D1 grammar.</summary>
    public static string Render(string kind, IEnumerable<KeyValuePair<string, string>> fields, string sentence, string extra = "")
    {
        if (!KindOnly().IsMatch(kind))
        {
            throw new ArgumentException($"marker kind '{kind}' is outside the grammar");
        }

        var first = new StringBuilder($"<!-- agent:{kind} v1");
        foreach (var (key, value) in fields)
        {
            if (!KeyOnly().IsMatch(key))
            {
                throw new ArgumentException($"marker key '{key}' is outside the grammar");
            }

            if (!ValueOnly().IsMatch(value))
            {
                throw new ArgumentException($"marker value '{value}' for {key} is outside the grammar");
            }

            first.Append(' ').Append(key).Append('=').Append(value);
        }

        if (sentence.Length == 0 || sentence.Contains('\n') || sentence.Contains('\r'))
        {
            throw new ArgumentException("a marker sentence is one non-empty line");
        }

        first.Append(" -->\n").Append(sentence);
        return extra.Length == 0 ? first.ToString() : first.Append('\n').Append(extra).ToString();
    }

    public static string EndBody(BigInteger of, string reason, IEnumerable<KeyValuePair<string, string>>? extra = null) =>
        Render(
            EndKind,
            Merged(
                [KeyValuePair.Create("of", of.ToString(CultureInfo.InvariantCulture)), KeyValuePair.Create("reason", reason)],
                extra ?? []),
            $"Ends marker comment {of.ToString(CultureInfo.InvariantCulture)} ({reason}).");

    /// <summary>The marker a REST comment object carries, or null for any other comment.</summary>
    public static Marker? Parse(JsonElement comment)
    {
        if (comment.ValueKind != JsonValueKind.Object || Member(comment, "body") is not { ValueKind: JsonValueKind.String } text)
        {
            return null;
        }

        var body = JsonText.String(text)!;
        var first = body.Split('\n', 2)[0];
        if (first.EndsWith('\r'))
        {
            first = first[..^1];
        }

        if (Fields(first) is not var (kind, fields))
        {
            return null;
        }

        return new Marker(CommentId(Member(comment, "id")), kind, fields, body, Instant(Member(comment, "updated_at")));
    }

    /// <summary>The marker's body with its first line rendered from exactly <paramref name="fields"/>, in their order.</summary>
    public static string Rewritten(Marker marker, IEnumerable<KeyValuePair<string, string>> fields)
    {
        var line = Render(marker.Kind, fields, "x").Split('\n', 2)[0];
        var cut = marker.Body.IndexOf('\n', StringComparison.Ordinal);
        return cut < 0 ? line : line + marker.Body[cut..];
    }

    /// <summary>The marker's body with its first line re-rendered: existing keys keep their position and take the new
    /// value, new keys append in order.</summary>
    public static string WithFields(Marker marker, IEnumerable<KeyValuePair<string, string>> updates) =>
        Rewritten(marker, Merged(marker.Fields, updates));

    /// <summary>The fields of each whole line of <paramref name="body"/> that is a marker of <paramref name="kind"/>.</summary>
    public static IReadOnlyList<IReadOnlyList<KeyValuePair<string, string>>> BodyMarkers(string body, string kind)
    {
        var found = new List<IReadOnlyList<KeyValuePair<string, string>>>();
        foreach (var line in Lines(body))
        {
            if (Fields(line.TrimEnd(' ', '\r', '\t')) is var (lineKind, fields) && lineKind == kind)
            {
                found.Add(fields);
            }
        }

        return found;
    }

    /// <summary>Whether the item's author login is in <paramref name="logins"/> or its association in <paramref name="associations"/>.</summary>
    public static bool TrustedAuthor(JsonElement item, IReadOnlyCollection<string> logins, IReadOnlyCollection<string> associations)
    {
        var user = Member(item, "user");
        var login = user is { ValueKind: JsonValueKind.Object } found ? Member(found, "login") : null;
        var association = Member(item, "author_association");
        return (login is { ValueKind: JsonValueKind.String } && logins.Contains(JsonText.String(login.Value)!))
            || (association is { ValueKind: JsonValueKind.String } && associations.Contains(JsonText.String(association.Value)!));
    }

    /// <summary>The comment ids that some <c>end</c> marker names.</summary>
    public static HashSet<BigInteger> Ended(IEnumerable<Marker> markers)
    {
        var ids = new HashSet<BigInteger>();
        foreach (var marker in markers)
        {
            var of = marker.Kind == EndKind ? marker.Fields.FirstOrDefault(pair => pair.Key == "of").Value : null;
            if (!string.IsNullOrEmpty(of) && of.All(char.IsAsciiDigit))
            {
                ids.Add(BigInteger.Parse(of, CultureInfo.InvariantCulture));
            }
        }

        return ids;
    }

    public static bool IsLive(Marker marker, IEnumerable<Marker> markers) =>
        marker.Kind != EndKind
        && marker.Fields.All(pair => pair.Key != "released")
        && !Ended(markers).Contains(marker.CommentId);

    /// <summary>The live markers of <paramref name="kind"/> whose fields contain every <paramref name="match"/> pair, ascending id.</summary>
    public static IReadOnlyList<Marker> Contest(IEnumerable<Marker> markers, string kind, IEnumerable<KeyValuePair<string, string>> match)
    {
        var all = markers.ToList();
        var pairs = match.ToList();
        var ended = Ended(all);
        return
        [
            .. all
                .Where(marker => marker.Kind == kind
                    && marker.Kind != EndKind
                    && marker.Fields.All(pair => pair.Key != "released")
                    && !ended.Contains(marker.CommentId)
                    && pairs.All(want => marker.Fields.Any(have => have.Key == want.Key && have.Value == want.Value)))
                .OrderBy(marker => marker.CommentId),
        ];
    }

    // The kind and ordered fields of a first line, or null when it is no marker or repeats a key.
    private static (string Kind, List<KeyValuePair<string, string>> Fields)? Fields(string line)
    {
        var match = MarkerLine().Match(line);
        if (!match.Success)
        {
            return null;
        }

        var fields = Field().Matches(match.Groups["fields"].Value)
            .Select(found => KeyValuePair.Create(found.Groups["key"].Value, found.Groups["value"].Value))
            .ToList();
        return fields.Select(pair => pair.Key).Distinct().Count() == fields.Count ? (match.Groups["kind"].Value, fields) : null;
    }

    private static List<KeyValuePair<string, string>> Merged(
        IEnumerable<KeyValuePair<string, string>> fields,
        IEnumerable<KeyValuePair<string, string>> updates)
    {
        var merged = fields.ToList();
        foreach (var update in updates)
        {
            var at = merged.FindIndex(pair => pair.Key == update.Key);
            if (at < 0)
            {
                merged.Add(update);
            }
            else
            {
                merged[at] = update;
            }
        }

        return merged;
    }

    // The last member of that name, as Python's json.loads keeps the last of a duplicate.
    private static JsonElement? Member(JsonElement element, string name)
    {
        JsonElement? found = null;
        foreach (var property in element.EnumerateObject())
        {
            if (property.Name == name)
            {
                found = property.Value;
            }
        }

        return found;
    }

    private static BigInteger CommentId(JsonElement? id)
    {
        if (id is { ValueKind: JsonValueKind.Number } number)
        {
            var raw = number.GetRawText();
            if (raw.IndexOfAny(['.', 'e', 'E']) < 0)
            {
                return BigInteger.Parse(raw, CultureInfo.InvariantCulture);
            }
        }

        throw new ForgeError("payload_invalid", $"comment id {id?.GetRawText() ?? "null"}");
    }

    // An ISO 8601 timestamp (a trailing Z accepted) as a UTC instant; a zone-less one is read as UTC.
    private static DateTimeOffset Instant(JsonElement? value)
    {
        if (value is { ValueKind: JsonValueKind.String } text)
        {
            var raw = JsonText.String(text)!;
            raw = raw.EndsWith('Z') ? raw[..^1] + "+00:00" : raw;
            if (DateTimeOffset.TryParseExact(
                raw,
                Instants,
                CultureInfo.InvariantCulture,
                DateTimeStyles.AssumeUniversal | DateTimeStyles.AdjustToUniversal,
                out var parsed))
            {
                return parsed;
            }
        }

        throw new ForgeError("payload_invalid", $"unreadable timestamp {value?.GetRawText() ?? "null"}");
    }

    // str.splitlines: \n, \r, \r\n, \v, \f, \x1c-\x1e, \x85, U+2028 and U+2029 end a line.
    private static List<string> Lines(string text)
    {
        var lines = new List<string>();
        var start = 0;
        for (var i = 0; i < text.Length; i++)
        {
            if (text[i] is not ('\n' or '\r' or '\v' or '\f' or '\u001c' or '\u001d' or '\u001e' or '\u0085' or '\u2028' or '\u2029'))
            {
                continue;
            }

            lines.Add(text[start..i]);
            if (text[i] == '\r' && i + 1 < text.Length && text[i + 1] == '\n')
            {
                i++;
            }

            start = i + 1;
        }

        if (start < text.Length)
        {
            lines.Add(text[start..]);
        }

        return lines;
    }

    [GeneratedRegex($@"\A{Kind}\z", RegexOptions.CultureInvariant)]
    private static partial Regex KindOnly();

    [GeneratedRegex($@"\A{Key}\z", RegexOptions.CultureInvariant)]
    private static partial Regex KeyOnly();

    [GeneratedRegex($@"\A{Value}\z", RegexOptions.CultureInvariant)]
    private static partial Regex ValueOnly();

    [GeneratedRegex($@"\A<!-- agent:(?<kind>{Kind}) v1(?<fields>(?: {Key}={Value})*) -->\z", RegexOptions.CultureInvariant)]
    private static partial Regex MarkerLine();

    [GeneratedRegex($@" (?<key>{Key})=(?<value>{Value})", RegexOptions.CultureInvariant)]
    private static partial Regex Field();
}
