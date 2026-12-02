using global::System.Text;

namespace AgentTools.System;

public sealed class ForgeError(string code, string detail = "", bool transient = false) : Exception
{
    private const int DetailLimit = 240;

    public string Code { get; } = code;

    /// <summary>The detail cut to its first 240 Unicode scalar values.</summary>
    public string Detail { get; } = Cut(detail);

    /// <summary>Whether a retry may succeed: a <c>gh_timeout</c>, or a <c>gh_failed</c> whose stderr shows an HTTP 5xx or a connection failure.</summary>
    public bool Transient { get; } = transient;

    public override string Message => Detail.Length == 0 ? Code : $"{Code}: {Detail}";

    private static string Cut(string text)
    {
        if (text.Length <= DetailLimit)
        {
            return text;
        }

        var kept = new StringBuilder();
        var count = 0;
        foreach (var rune in text.EnumerateRunes())
        {
            if (count == DetailLimit)
            {
                break;
            }

            kept.Append(rune.ToString());
            count++;
        }

        return kept.ToString();
    }
}
