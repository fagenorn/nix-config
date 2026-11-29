using global::System.Globalization;
using global::System.Numerics;
using global::System.Text;
using global::System.Text.Json;

namespace AgentTools.Claims;

/// <summary>Python's <c>repr</c> of a string or a decoded JSON value, as forge-issue's messages print them.</summary>
public static class PythonRepr
{
    public static string Of(string? s)
    {
        if (s is null)
        {
            return "None";
        }

        var quote = s.Contains('\'') && !s.Contains('"') ? '"' : '\'';
        var text = new StringBuilder().Append(quote);
        for (var i = 0; i < s.Length;)
        {
            if (Rune.DecodeFromUtf16(s.AsSpan(i), out var rune, out var used) == global::System.Buffers.OperationStatus.Done)
            {
                Escape(text, rune, quote);
                i += used;
            }
            else
            {
                // A lone surrogate, as Python spells it.
                text.Append(CultureInfo.InvariantCulture, $"\\u{(int)s[i]:x4}");
                i++;
            }
        }

        return text.Append(quote).ToString();
    }

    public static string Of(JsonElement? e) => e switch
    {
        null => "None",
        { ValueKind: JsonValueKind.Null } => "None",
        { ValueKind: JsonValueKind.True } => "True",
        { ValueKind: JsonValueKind.False } => "False",
        { ValueKind: JsonValueKind.String } text => Of(JsonText.String(text)),
        { ValueKind: JsonValueKind.Number } number => Number(number.GetRawText()),
        { ValueKind: JsonValueKind.Array } array => "[" + string.Join(", ", array.EnumerateArray().Select(item => Of(item))) + "]",
        { ValueKind: JsonValueKind.Object } obj => "{" + string.Join(", ", obj.EnumerateObject().Select(member => Of(member.Name) + ": " + Of(member.Value))) + "}",
        _ => throw new ArgumentException($"unknown JSON value kind {e.Value.ValueKind}", nameof(e)),
    };

    private static string Number(string raw)
    {
        if (raw.IndexOfAny(['.', 'e', 'E']) < 0)
        {
            return BigInteger.Parse(raw, CultureInfo.InvariantCulture).ToString(CultureInfo.InvariantCulture);
        }

        var text = double.Parse(raw, NumberStyles.Float, CultureInfo.InvariantCulture).ToString("R", CultureInfo.InvariantCulture).Replace('E', 'e');
        return text.Contains('.') || text.Contains('e') ? text : text + ".0";
    }

    private static void Escape(StringBuilder text, Rune rune, char quote)
    {
        switch (rune.Value)
        {
            case '\\':
                text.Append("\\\\");
                return;
            case '\t':
                text.Append("\\t");
                return;
            case '\n':
                text.Append("\\n");
                return;
            case '\r':
                text.Append("\\r");
                return;
        }

        if (rune.Value == quote)
        {
            text.Append('\\').Append(quote);
        }
        else if (IsPrintable(rune))
        {
            text.Append(rune.ToString());
        }
        else if (rune.Value <= 0xFF)
        {
            text.Append(CultureInfo.InvariantCulture, $"\\x{rune.Value:x2}");
        }
        else if (rune.Value <= 0xFFFF)
        {
            text.Append(CultureInfo.InvariantCulture, $"\\u{rune.Value:x4}");
        }
        else
        {
            text.Append(CultureInfo.InvariantCulture, $"\\U{rune.Value:x8}");
        }
    }

    private static bool IsPrintable(Rune rune) => Rune.GetUnicodeCategory(rune) switch
    {
        UnicodeCategory.Control or UnicodeCategory.Format or UnicodeCategory.Surrogate or UnicodeCategory.PrivateUse
            or UnicodeCategory.OtherNotAssigned or UnicodeCategory.LineSeparator or UnicodeCategory.ParagraphSeparator => false,
        UnicodeCategory.SpaceSeparator => rune.Value == ' ',
        _ => true,
    };
}
