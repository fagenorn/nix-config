using global::System.Globalization;
using global::System.Numerics;
using global::System.Security.Cryptography;
using global::System.Text;
using global::System.Text.RegularExpressions;

namespace AgentTools.Claims;

/// <summary>One question of a decision prompt. <see cref="Recommended"/> is the option a poster hints at (only a call's
/// input carries it); <see cref="Chosen"/> is the option whose box is the only one ticked (only a read prompt carries it).</summary>
public sealed record PromptQuestion(string Question, IReadOnlyList<string> Options, string? Recommended = null, string? Chosen = null);

/// <summary>The owner-action prompt format, as <c>agent_tools.claims.forge_owner_action</c> holds it: the sentences, the
/// box text a decision prompt renders, the digest of its question and option text, and the reading of a body back into
/// questions, ticks and the recommended options. Pure: no clock, no forge. tests/fixtures/owner-action-prompts.json is
/// the contract both runtimes hold. Python's line breaks (<c>str.splitlines</c>), white space (<c>\s</c>,
/// <c>str.split()</c>) and <c>json.dumps</c> escaping differ from .NET's, so each is spelled out here.</summary>
public static partial class OwnerActionPrompt
{
    public const string Kind = "owner-action";
    public const string RecField = "rec";
    public const string Resolved = "resolved";
    public const string Superseded = "superseded";
    public const int MaxItems = 20;
    public const int MaxOptions = 8;

    public static readonly KeyValuePair<string, string> Label = KeyValuePair.Create("owner-action", "D93F0B");
    public static readonly KeyValuePair<string, string> AnsweredLabel = KeyValuePair.Create("owner-answered", "0E8A16");
    public static readonly IReadOnlyList<string> Reasons = ["decision", "conflict", "needs-label"];
    public static readonly IReadOnlyList<string> Actions = ["post", "end", "status"];
    public static readonly IReadOnlyList<string> Trusted = ["OWNER", "MEMBER", "COLLABORATOR"];

    public static readonly IReadOnlyDictionary<string, string> Sentences = new Dictionary<string, string>
    {
        ["decision"] = "Delivery waits for the owner's choice: tick exactly one box under each question.",
        ["conflict"] = "Landing stopped on a second merge conflict with the integration branch; resolve it on the branch, then relaunch the batch.",
        ["needs-label"] = "A required check needs a label that only the owner applies.",
    };

    // Python's \s on a str: every character str.isspace() holds, U+001C to U+001F included, which .NET's \s leaves out.
    private const string Space = @"\t\n\v\f\r\x1c-\x20\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000";

    // Python's \d is every decimal digit (Nd), supplementary-plane ones included, which .NET's \d matches one UTF-16 unit at a
    // time and so misses: the number is read as units or surrogate pairs and each scalar checked as a digit in QuestionText.
    [GeneratedRegex(@"\A\*\*Q((?:\p{Nd}|[\uD800-\uDBFF][\uDC00-\uDFFF])+)\.\*\* (.+)\z")]
    private static partial Regex QuestionLine();

    /// <summary>The question text of a header line (<c>**Q&lt;digits&gt;.** text</c>), or null for any other line.</summary>
    private static string? QuestionText(string line) =>
        QuestionLine().Match(line) is { Success: true } header && header.Groups[1].Value.EnumerateRunes().All(rune => Rune.GetUnicodeCategory(rune) == UnicodeCategory.DecimalDigitNumber)
            ? header.Groups[2].Value
            : null;

    [GeneratedRegex(@"\A[" + Space + @"]*[-*] \[( |x|X)\] (.+?)[" + Space + @"]*\z")]
    private static partial Regex BoxLine();

    /// <summary>The prompt text after the sentence line: per question an empty line, its header and its boxes.</summary>
    public static string RenderQuestions(IEnumerable<PromptQuestion> questions)
    {
        var lines = new List<string>();
        var index = 0;
        foreach (var question in questions)
        {
            index++;
            lines.Add("");
            lines.Add($"**Q{index.ToString(CultureInfo.InvariantCulture)}.** {question.Question}");
            lines.AddRange(question.Options.Select(option => $"- [ ] {option}"));
        }

        return string.Join("\n", lines);
    }

    /// <summary>The first 16 hex digits of the SHA-256 of the question and option text (never the ticks) as Python's
    /// <c>json.dumps</c> writes it with its defaults: compact separators and <c>ensure_ascii</c> escapes.</summary>
    public static string OptionsDigest(IEnumerable<PromptQuestion> questions)
    {
        var text = "[" + string.Join(",", questions.Select(question =>
            "[" + PythonJson.Quote(question.Question) + ",[" + string.Join(",", question.Options.Select(PythonJson.Quote)) + "]]")) + "]";
        return Convert.ToHexStringLower(SHA256.HashData(Encoding.UTF8.GetBytes(text)))[..16];
    }

    /// <summary>The questions of a decision prompt, read from its header and box lines only (the first two lines never).</summary>
    public static IReadOnlyList<PromptQuestion> ReadQuestions(string body)
    {
        var questions = new List<(string Question, List<string> Options, List<string> Ticked)>();
        foreach (var line in SplitLines(body, keepEnds: false).Skip(2))
        {
            if (QuestionText(line) is { } header)
            {
                questions.Add((header, [], []));
            }
            else if (questions.Count > 0 && BoxLine().Match(line) is { Success: true } box)
            {
                questions[^1].Options.Add(box.Groups[2].Value);
                if (box.Groups[1].Value != " ")
                {
                    questions[^1].Ticked.Add(box.Groups[2].Value);
                }
            }
        }

        return [.. questions.Select(found => new PromptQuestion(found.Question, found.Options, null, found.Ticked.Count == 1 ? found.Ticked[0] : null))];
    }

    /// <summary>The questions of a decision prompt, or none when the text of its questions and options is no longer what was
    /// posted (its <c>opts</c> digest is absent or names other text): such a prompt is never read as an answer.</summary>
    public static IReadOnlyList<PromptQuestion> VerifiedQuestions(Marker marker)
    {
        var questions = ReadQuestions(marker.Body);
        return Field(marker, "opts") == OptionsDigest(questions) ? questions : [];
    }

    public static bool Answered(Marker marker)
    {
        if (marker.Kind != Kind || Field(marker, "reason") != "decision")
        {
            return false;
        }

        var questions = VerifiedQuestions(marker);
        return questions.Count > 0 && questions.All(question => question.Chosen is not null);
    }

    /// <summary>One entry per verified question: the option the <c>rec</c> field names for it (its 1-based number, 0 for none), else null.
    /// A field that is not <c>n1.n2...</c> for exactly the questions names none.</summary>
    public static IReadOnlyList<string?> Recommended(Marker marker)
    {
        var questions = VerifiedQuestions(marker);
        var parts = (Field(marker, RecField) ?? "").Split('.');
        var numbers = parts.Length == questions.Count && parts.All(part => part.Length > 0 && part.All(char.IsAsciiDigit))
            ? parts.Select(part => BigInteger.Parse(part, CultureInfo.InvariantCulture)).ToList()
            : [.. questions.Select(_ => BigInteger.Zero)];
        return [.. questions.Select((question, at) => numbers[at] >= 1 && numbers[at] <= question.Options.Count
            ? question.Options[(int)numbers[at] - 1]
            : null)];
    }

    /// <summary><paramref name="body"/> with exactly the box of option <c>choices[i]</c> ticked under question <c>i</c> and every
    /// other box of a question empty; only the bracket character of those lines changes, line endings kept.
    /// <see cref="ArgumentException"/> when <paramref name="choices"/> does not fit the questions.</summary>
    public static string TickBody(string body, IReadOnlyList<int> choices)
    {
        var lines = SplitLines(body, keepEnds: true);
        var counts = new List<int>();
        for (var index = 2; index < lines.Count; index++)
        {
            var text = lines[index].TrimEnd('\r', '\n');
            if (QuestionText(text) is not null)
            {
                counts.Add(0);
            }
            else if (counts.Count > 0 && BoxLine().IsMatch(text))
            {
                counts[^1]++;
            }
        }

        if (choices.Count != counts.Count)
        {
            throw new ArgumentException($"{choices.Count} choices for {counts.Count} questions");
        }

        for (var at = 0; at < counts.Count; at++)
        {
            if (choices[at] < 0 || choices[at] >= counts[at])
            {
                throw new ArgumentException($"choice {choices[at]} is not one of {counts[at]} options");
            }
        }

        var question = -1;
        var option = 0;
        var result = new StringBuilder();
        for (var index = 0; index < lines.Count; index++)
        {
            var raw = lines[index];
            var text = raw.TrimEnd('\r', '\n');
            if (index >= 2 && QuestionText(text) is not null)
            {
                question++;
                option = 0;
            }
            else if (index >= 2 && question >= 0 && BoxLine().IsMatch(text))
            {
                var at = raw.IndexOf('[') + 1;
                raw = string.Concat(raw.AsSpan(0, at), option == choices[question] ? "x" : " ", raw.AsSpan(at + 1));
                option++;
            }

            result.Append(raw);
        }

        return result.ToString();
    }

    /// <summary>Line 2 of the marker body (the sentence <c>ForgeMarkers.Render</c> writes) with white space collapsed, or empty.</summary>
    public static string MarkerSentence(Marker marker)
    {
        var lines = SplitLines(marker.Body, keepEnds: false);
        return lines.Count > 1 ? Collapse(lines[1]) : "";
    }

    /// <summary>The bullet lines after the sentence: the items of a <c>conflict</c> or <c>needs-label</c> marker.</summary>
    public static IReadOnlyList<string> MarkerItems(Marker marker) =>
        [.. SplitLines(marker.Body, keepEnds: false).Skip(2).Where(line => line.StartsWith("- ", StringComparison.Ordinal)).Select(line => line[2..])];

    public static string DecisionsText(IEnumerable<PromptQuestion> questions) =>
        string.Join("\n", questions.Select(question => $"{question.Question} Chosen: {question.Chosen}"));

    /// <summary>The round of one prompt: its <c>round</c> field when that is only digits, else zero.</summary>
    public static BigInteger Round(Marker marker) =>
        Field(marker, "round") is { Length: > 0 } value && value.All(char.IsAsciiDigit)
            ? BigInteger.Parse(value, CultureInfo.InvariantCulture)
            : BigInteger.Zero;

    /// <summary>The round a new prompt takes: one above the highest round of <paramref name="decisionMarkers"/>, every trusted
    /// decision prompt ever posted, live or ended.</summary>
    public static BigInteger NextRound(IEnumerable<Marker> decisionMarkers) =>
        1 + decisionMarkers.Select(Round).Aggregate(BigInteger.Zero, BigInteger.Max);

    /// <summary>Python's <c>" ".join(text.split())</c>: runs of Python white space become one space, the ends are cut.</summary>
    public static string Collapse(string text) =>
        string.Join(" ", SplitSpace(text));

    private static string? Field(Marker marker, string key) =>
        marker.Fields.Where(pair => pair.Key == key).Select(pair => pair.Value).FirstOrDefault();

    private static bool IsPythonSpace(char c) => char.IsWhiteSpace(c) || c is >= '\u001C' and <= '\u001F';

    private static List<string> SplitSpace(string text)
    {
        var words = new List<string>();
        var word = new StringBuilder();
        foreach (var c in text)
        {
            if (IsPythonSpace(c))
            {
                if (word.Length > 0)
                {
                    words.Add(word.ToString());
                    word.Clear();
                }
            }
            else
            {
                word.Append(c);
            }
        }

        if (word.Length > 0)
        {
            words.Add(word.ToString());
        }

        return words;
    }

    /// <summary>Python's <c>str.splitlines</c>: breaks at \n, \r, \r\n, \v, \f, U+001C to U+001E, U+0085, U+2028 and U+2029,
    /// no empty last line after a final break.</summary>
    private static List<string> SplitLines(string text, bool keepEnds)
    {
        var lines = new List<string>();
        var start = 0;
        var at = 0;
        while (at < text.Length)
        {
            var c = text[at];
            if (c is not ('\n' or '\r' or '\v' or '\f' or (>= '\u001C' and <= '\u001E') or '\u0085' or '\u2028' or '\u2029'))
            {
                at++;
                continue;
            }

            var end = at;
            at += c == '\r' && at + 1 < text.Length && text[at + 1] == '\n' ? 2 : 1;
            lines.Add(text[start..(keepEnds ? at : end)]);
            start = at;
        }

        if (start < text.Length)
        {
            lines.Add(text[start..]);
        }

        return lines;
    }
}
