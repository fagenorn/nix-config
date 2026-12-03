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

        var pairs = fields.ToList();
        if (pairs.Select(pair => pair.Key).Distinct().Count() != pairs.Count)
        {
            throw new ArgumentException("a marker's fields repeat no key");
        }

        var first = new StringBuilder($"<!-- agent:{kind} v1");
        foreach (var (key, value) in pairs)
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

    /// <summary>The body of an <c>end</c> marker; an <paramref name="extra"/> field named <c>of</c> or <c>reason</c> would
    /// change what the marker ends or says, so it is an <see cref="ArgumentException"/>.</summary>
    public static string EndBody(BigInteger of, string reason, IEnumerable<KeyValuePair<string, string>>? extra = null)
    {
        var rest = (extra ?? []).ToList();
        if (rest.Any(pair => pair.Key is "of" or "reason"))
        {
            throw new ArgumentException("an end marker's extra fields cannot name 'of' or 'reason'");
        }

        return Render(
            EndKind,
            [KeyValuePair.Create("of", of.ToString(CultureInfo.InvariantCulture)), KeyValuePair.Create("reason", reason), .. rest],
            $"Ends marker comment {of.ToString(CultureInfo.InvariantCulture)} ({reason}).");
    }

    /// <summary>Whether <paramref name="value"/> is a marker field value (D1), as <c>re.fullmatch(fm.VALUE, value)</c>.</summary>
    public static bool IsValue(string value) => ValueOnly().IsMatch(value);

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

    /// <summary>Every REST comment object of the issue, ascending comment id; a comment whose id is no integer sorts first.</summary>
    public static async Task<IReadOnlyList<JsonElement>> ListCommentsAsync(
        Forge forge,
        string slug,
        BigInteger issue,
        CancellationToken cancellationToken)
    {
        var pages = await forge.PagesAsync($"{CommentsPath(slug, issue)}?per_page=100", cancellationToken);
        if (pages.Any(page => page.ValueKind != JsonValueKind.Array))
        {
            throw new ForgeError("payload_invalid", "comment listing is not an array of pages");
        }

        return
        [
            .. pages
                .SelectMany(page => page.EnumerateArray())
                .Where(comment => comment.ValueKind == JsonValueKind.Object)
                .OrderBy(comment => Integer(Member(comment, "id")) ?? BigInteger.MinusOne),
        ];
    }

    /// <summary>Every parseable marker on the issue, ascending comment id. With <paramref name="associations"/> a comment
    /// whose <c>author_association</c> is not in it is dropped before parsing, <c>end</c> markers included.</summary>
    public static async Task<IReadOnlyList<Marker>> ListMarkersAsync(
        Forge forge,
        string slug,
        BigInteger issue,
        IReadOnlyCollection<string>? associations,
        CancellationToken cancellationToken)
    {
        var comments = await ListCommentsAsync(forge, slug, issue, cancellationToken);
        return
        [
            .. comments
                .Where(comment => associations is null
                    || (Member(comment, "author_association") is { ValueKind: JsonValueKind.String } association
                        && associations.Contains(JsonText.String(association)!)))
                .Select(Parse)
                .OfType<Marker>()
                .OrderBy(marker => marker.CommentId),
        ];
    }

    /// <summary>Posts a comment; the new comment's id.</summary>
    public static async Task<BigInteger> PostAsync(Forge forge, string slug, BigInteger issue, string body, CancellationToken cancellationToken) =>
        PostedId(await forge.PostCommentAsync(slug, issue, body, cancellationToken));

    /// <summary>Ends marker <paramref name="of"/> by appending an <c>end</c> marker (D9); the target is never touched.</summary>
    public static Task<BigInteger> EndAsync(
        Forge forge,
        string slug,
        BigInteger issue,
        BigInteger of,
        string reason,
        IEnumerable<KeyValuePair<string, string>>? extra = null,
        CancellationToken cancellationToken = default) =>
        PostAsync(forge, slug, issue, EndBody(of, reason, extra), cancellationToken);

    public static Task EditAsync(Forge forge, string slug, BigInteger commentId, string body, CancellationToken cancellationToken) =>
        forge.EditCommentAsync(slug, commentId, body, cancellationToken);

    /// <summary>Deletes a comment; HTTP 404 means it is already gone.</summary>
    public static Task DeleteAsync(Forge forge, string slug, BigInteger commentId, CancellationToken cancellationToken) =>
        forge.DeleteCommentAsync(slug, commentId, cancellationToken);

    /// <summary>Posts a marker and settles contention for it (D2): the winner is the smallest live comment id of
    /// <paramref name="kind"/> matching <paramref name="match"/> in the re-read plus this write's own comment, and a loser
    /// deletes its own comment. One post, at most one delete, no retry. <paramref name="match"/> must be contained in
    /// <paramref name="fields"/>, and with <paramref name="accept"/> this write's own marker must satisfy it
    /// (<see cref="ArgumentException"/> otherwise, before anything is posted); only markers it admits are contested.</summary>
    public static async Task<WriteResult> WriteAsync(
        Forge forge,
        string slug,
        BigInteger issue,
        string kind,
        IReadOnlyList<KeyValuePair<string, string>> fields,
        string sentence,
        IReadOnlyList<KeyValuePair<string, string>> match,
        string extra = "",
        IReadOnlyCollection<string>? associations = null,
        Func<Marker, bool>? accept = null,
        CancellationToken cancellationToken = default)
    {
        if (match.Any(want => !fields.Contains(want)))
        {
            throw new ArgumentException("match pairs must be contained in the marker's fields");
        }

        var body = Render(kind, fields, sentence, extra);
        if (accept is not null && !accept(Parse(Synthetic(0, body, "\"1970-01-01T00:00:00Z\""))!))
        {
            throw new ArgumentException("the marker to write is not one `accept` admits");
        }

        var posted = await forge.PostCommentAsync(slug, issue, body, cancellationToken);
        var ownId = PostedId(posted);
        var reread = await ListMarkersAsync(forge, slug, issue, associations, cancellationToken);
        if (reread.All(marker => marker.CommentId != ownId))
        {
            var stamp = Member(posted, "updated_at") is { } at && Truthy(at) ? at.GetRawText() : "\"1970-01-01T00:00:00Z\"";
            reread = [.. reread.Append(Parse(Synthetic(ownId, body, stamp))!).OrderBy(marker => marker.CommentId)];
        }

        var contested = Contest(reread, kind, match).Where(marker => accept is null || accept(marker)).ToList();
        if (contested.Count > 0 && contested[0].CommentId == ownId)
        {
            return new WriteResult(true, ownId, contested[0]);
        }

        await DeleteAsync(forge, slug, ownId, cancellationToken);
        return new WriteResult(false, ownId, contested.FirstOrDefault(marker => marker.CommentId != ownId));
    }

    /// <summary>The time of the branch's last push; null when it has none or no longer exists (D4).</summary>
    public static async Task<DateTimeOffset?> LatestPushAsync(Forge forge, string slug, string branch, CancellationToken cancellationToken)
    {
        var activity = await forge.GetIfPresentAsync(
            $"repos/{slug}/activity?ref=refs/heads/{Quoted(branch)}&activity_type=push&per_page=1",
            cancellationToken);
        if (activity is null || activity is { ValueKind: JsonValueKind.Array } empty && empty.GetArrayLength() == 0)
        {
            return null;
        }

        if (activity is not { ValueKind: JsonValueKind.Array } list || list[0].ValueKind != JsonValueKind.Object)
        {
            throw new ForgeError("payload_invalid", "activity is not an array of objects");
        }

        return Instant(Member(list[0], "timestamp"));
    }

    /// <summary>The newest <c>updated_at</c> among pull requests whose head is the branch; null when none (D4).</summary>
    public static async Task<DateTimeOffset?> LatestPrEventAsync(Forge forge, string slug, string branch, CancellationToken cancellationToken)
    {
        var owner = slug.Split('/', 2)[0];
        var pulls = await forge.GetAsync(
            $"repos/{slug}/pulls?state=all&head={owner}:{Quoted(branch)}&per_page=100",
            cancellationToken);
        if (pulls.ValueKind != JsonValueKind.Array || pulls.EnumerateArray().Any(pull => pull.ValueKind != JsonValueKind.Object))
        {
            throw new ForgeError("payload_invalid", "pull requests are not an array of objects");
        }

        var newest = pulls.EnumerateArray().Select(pull => Instant(Member(pull, "updated_at"))).ToList();
        return newest.Count == 0 ? null : newest.Max();
    }

    private static string CommentsPath(string slug, BigInteger issue) =>
        string.Create(CultureInfo.InvariantCulture, $"repos/{slug}/issues/{issue}/comments");

    private static BigInteger PostedId(JsonElement posted) =>
        (posted.ValueKind == JsonValueKind.Object ? Integer(Member(posted, "id")) : null)
        ?? throw new ForgeError("payload_invalid", "posted comment has no id");

    // A REST comment object as JSON; the timestamp is given as JSON text.
    private static JsonElement Synthetic(BigInteger id, string body, string updatedAtJson) =>
        JsonDocument.Parse(
            $"{{\"id\":{id.ToString(CultureInfo.InvariantCulture)},\"body\":{JsonSerializer.Serialize(body)},\"updated_at\":{updatedAtJson}}}").RootElement;

    // Python truthiness of a JSON value, for `posted.get("updated_at") or ...`.
    private static bool Truthy(JsonElement value) => value.ValueKind switch
    {
        JsonValueKind.Null or JsonValueKind.False => false,
        JsonValueKind.String => value.GetString()!.Length > 0,
        JsonValueKind.Number => value.GetDouble() != 0,
        JsonValueKind.Array => value.GetArrayLength() > 0,
        JsonValueKind.Object => value.EnumerateObject().Any(),
        _ => true,
    };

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

    private static BigInteger CommentId(JsonElement? id) =>
        Integer(id) ?? throw new ForgeError("payload_invalid", $"comment id {id?.GetRawText() ?? "null"}");

    // A JSON number written as an integer (no fraction or exponent), as Python's isinstance(int) and not bool.
    private static BigInteger? Integer(JsonElement? id)
    {
        if (id is { ValueKind: JsonValueKind.Number } number)
        {
            var raw = number.GetRawText();
            if (raw.IndexOfAny(['.', 'e', 'E']) < 0)
            {
                return BigInteger.Parse(raw, CultureInfo.InvariantCulture);
            }
        }

        return null;
    }

    // An ISO 8601 timestamp (a trailing Z accepted) as a UTC instant; a zone-less one is read as UTC.
    private static DateTimeOffset Instant(JsonElement? value)
    {
        if (value is { ValueKind: JsonValueKind.String } text)
        {
            var raw = JsonText.String(text)!;
            raw = raw.EndsWith('Z') ? raw[..^1] + "+00:00" : raw;
            raw = Fraction().Replace(raw, found => found.Value[..Math.Min(found.Value.Length, 7)]); // Python keeps microseconds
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
    internal static List<string> Lines(string text)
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

    // The fractional seconds of an ISO 8601 timestamp: the point and its digits.
    [GeneratedRegex(@"(?<=T\d\d:\d\d:\d\d)\.\d+", RegexOptions.CultureInvariant)]
    private static partial Regex Fraction();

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
