using global::System.Text;

namespace AgentTools.System;

/// <summary>
/// Git's config syntax, decoded in-process (python/agent_tools/system/github_remote.py P1): quoting, escapes,
/// continuations, comments and case rules, because a pattern over the text accepts what git rejects and rejects what
/// git accepts. One tolerated exception to git: blanks just inside the brackets of a header (<c>[ remote "origin" ]</c>).
/// </summary>
internal static class GitConfig
{
    private const string Blank = " \t";

    /// <summary>One variable: lower-cased section, subsection (null for none), lower-cased key, and its value (null when valueless).</summary>
    internal readonly record struct Entry(string Section, string? Subsection, string Key, string? Value);

    /// <summary>The variables of <paramref name="text"/> in file order, read lazily. Throws <see cref="FormatException"/> on a malformed file.</summary>
    internal static IEnumerable<Entry> Entries(string text)
    {
        text = text.Replace("\r\n", "\n", StringComparison.Ordinal);
        var n = text.Length;
        var i = 0;
        string? section = null;
        string? sub = null;
        while (i < n)
        {
            var c = text[i];
            if (c is ' ' or '\t' or '\n')
            {
                i++;
            }
            else if (c is '#' or ';')
            {
                i = EndOfLine(text, i);
            }
            else if (c == '[')
            {
                (section, sub, i) = Header(text, i + 1);
            }
            else
            {
                var end = i;
                while (end < n && IsKeyChar(text[end], end == i))
                {
                    end++;
                }

                if (end == i || section is null)
                {
                    throw new FormatException("expected a variable name");
                }

                var key = text[i..end].ToLowerInvariant();
                i = end;
                while (i < n && Blank.Contains(text[i], StringComparison.Ordinal))
                {
                    i++;
                }

                if (i >= n || text[i] == '\n')
                {
                    yield return new Entry(section, sub, key, null);
                }
                else if (text[i] is '#' or ';')
                {
                    i = EndOfLine(text, i);
                    yield return new Entry(section, sub, key, null);
                }
                else if (text[i] == '=')
                {
                    string value;
                    (value, i) = Value(text, i + 1);
                    yield return new Entry(section, sub, key, value);
                }
                else
                {
                    throw new FormatException("expected `=` after a variable name");
                }
            }
        }
    }

    private static bool IsKeyChar(char c, bool first) =>
        c is >= 'A' and <= 'Z' or >= 'a' and <= 'z' || (!first && (c is >= '0' and <= '9' || c == '-'));

    private static bool IsSectionChar(char c) =>
        c is >= 'A' and <= 'Z' or >= 'a' and <= 'z' or >= '0' and <= '9' or '.' or '-';

    private static int EndOfLine(string text, int i)
    {
        while (i < text.Length && text[i] != '\n')
        {
            i++;
        }

        return i;
    }

    /// <summary>The header whose <c>[</c> sits at <c>text[i - 1]</c>: section, subsection and the index after <c>]</c>.</summary>
    private static (string Section, string? Subsection, int Next) Header(string text, int i)
    {
        var n = text.Length;
        while (i < n && Blank.Contains(text[i], StringComparison.Ordinal))
        {
            i++;
        }

        var start = i;
        while (i < n && IsSectionChar(text[i]))
        {
            i++;
        }

        if (i == start)
        {
            throw new FormatException("section header without a name");
        }

        var name = text[start..i];
        string? sub = null;
        while (i < n && Blank.Contains(text[i], StringComparison.Ordinal))
        {
            i++;
        }

        if (i < n && text[i] == '"')
        {
            i++;
            var chars = new StringBuilder();
            while (true)
            {
                if (i >= n || text[i] == '\n')
                {
                    throw new FormatException("unterminated subsection quote");
                }

                var c = text[i];
                if (c == '"')
                {
                    i++;
                    break;
                }

                if (c == '\\')
                {
                    i++;
                    if (i >= n || text[i] == '\n')
                    {
                        throw new FormatException("unterminated subsection escape");
                    }

                    c = text[i];
                }

                chars.Append(c);
                i++;
            }

            sub = chars.ToString();
        }
        else if (name.Contains('.', StringComparison.Ordinal))
        {
            var dot = name.IndexOf('.', StringComparison.Ordinal);
            sub = name[(dot + 1)..].ToLowerInvariant();
            name = name[..dot];
        }

        while (i < n && Blank.Contains(text[i], StringComparison.Ordinal))
        {
            i++;
        }

        if (i >= n || text[i] != ']')
        {
            throw new FormatException("unterminated section header");
        }

        return (name.ToLowerInvariant(), sub, i + 1);
    }

    /// <summary>The value starting at <c>text[i]</c> up to its unquoted end of line, and the index after it.</summary>
    private static (string Value, int Next) Value(string text, int i)
    {
        var n = text.Length;
        while (i < n && Blank.Contains(text[i], StringComparison.Ordinal))
        {
            i++;
        }

        var output = new StringBuilder();
        var keep = 0;
        var quoted = false;
        while (i < n)
        {
            var c = text[i];
            if (c == '\n')
            {
                break;
            }

            if (c == '"')
            {
                quoted = !quoted;
            }
            else if (c == '\\')
            {
                i++;
                if (i >= n)
                {
                    throw new FormatException("backslash at end of file");
                }

                var e = text[i];
                if (e == '\n')
                {
                    i++;
                    continue;
                }

                output.Append(e switch
                {
                    '"' => '"',
                    '\\' => '\\',
                    'n' => '\n',
                    't' => '\t',
                    'b' => '\b',
                    _ => throw new FormatException($"unknown escape \\{e}"),
                });
                keep = output.Length;
            }
            else if (!quoted && c is '#' or ';')
            {
                i = EndOfLine(text, i);
                break;
            }
            else
            {
                output.Append(c);
                if (quoted || !Blank.Contains(c, StringComparison.Ordinal))
                {
                    keep = output.Length;
                }
            }

            i++;
        }

        if (quoted)
        {
            throw new FormatException("unterminated quote");
        }

        return (output.ToString(0, keep), i);
    }
}
