using global::System.Globalization;
using global::System.Numerics;
using global::System.Text;
using global::System.Text.Json;
using AgentTools.ProjectContract;

namespace AgentTools.Claims;

/// <summary>One owner-actions cache entry: the open issues and pull requests of <paramref name="Repo"/> that wait on
/// the owner (<paramref name="Count"/>, the earliest of them labelled at <paramref name="Oldest"/>, the server's own
/// string) and those answered and waiting (<paramref name="Answered"/>).</summary>
public sealed record OwnerActionsEntry(string Repo, BigInteger Count, string? Oldest, BigInteger Answered);

/// <summary>The owner-actions cache of python/agent_tools/claims/owner_actions.py (issue 624): one file per repository,
/// <c>&lt;state&gt;/owner-actions/&lt;owner&gt;/&lt;name&gt;.json</c> (P3), beside its claim <c>.refresh</c> and its log
/// <c>.log</c>. The entry's mtime is the age of its data, an entry that is not exactly the current shape reads as
/// absent so the next statusline schedules a refresh, and deleting it loses nothing.</summary>
public static partial class OwnerActions
{
    public const int SchemaVersion = 2;

    // Python's json.loads converts an integer through int(), which refuses more digits than this by default.
    private const int MaxIntegerDigits = 4300;

    private static readonly UTF8Encoding StrictUtf8 = new(false, true);

    /// <summary>The cache entry file of <paramref name="slug"/>.</summary>
    public static string CachePath(string slug)
    {
        var slash = slug.IndexOf('/', StringComparison.Ordinal);
        return $"{AgentPlatform.StateRoot()}/owner-actions/{slug[..slash]}/{slug[(slash + 1)..]}.json";
    }

    /// <summary>The claim file: its flock is the refresh in flight and its text the last attempt's time.</summary>
    public static string ClaimPath(string slug) => Sibling(slug, ".refresh");

    /// <summary>The log of the last started refresh's output.</summary>
    public static string LogPath(string slug) => Sibling(slug, ".log");

    private static string Sibling(string slug, string suffix)
    {
        var cache = CachePath(slug);
        return cache[..^".json".Length] + suffix;
    }

    /// <summary>The entry of <paramref name="slug"/> when it parses and has exactly the current shape, else null.</summary>
    public static OwnerActionsEntry? ReadEntry(string slug)
    {
        string text;
        try
        {
            text = StrictUtf8.GetString(File.ReadAllBytes(CachePath(slug)));
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException or DecoderFallbackException)
        {
            return null;
        }

        if (text.StartsWith('﻿'))
        {
            return null;
        }

        try
        {
            using var document = JsonDocument.Parse(text);
            return Shaped(document.RootElement, slug);
        }
        catch (Exception e) when (e is JsonException or InvalidOperationException or FormatException)
        {
            return null;
        }
    }

    private static OwnerActionsEntry? Shaped(JsonElement root, string slug)
    {
        if (root.ValueKind != JsonValueKind.Object)
        {
            return null;
        }

        // A repeated key keeps its last value, as Python's dict does.
        var members = new Dictionary<string, JsonElement>(StringComparer.Ordinal);
        foreach (var property in root.EnumerateObject())
        {
            members[property.Name] = property.Value;
        }

        if (members.Count != 5
            || !members.TryGetValue("schema_version", out var version)
            || !members.TryGetValue("repo", out var repo)
            || !members.TryGetValue("count", out var count)
            || !members.TryGetValue("oldest", out var oldest)
            || !members.TryGetValue("answered", out var answered))
        {
            return null;
        }

        if (Integer(version) != SchemaVersion
            || repo.ValueKind != JsonValueKind.String || repo.GetString() != slug
            || Integer(count) is not { Sign: >= 0 } counted
            || Integer(answered) is not { Sign: >= 0 } waiting)
        {
            return null;
        }

        string? when = null;
        if (oldest.ValueKind == JsonValueKind.String)
        {
            when = oldest.GetString()!;
            if (Instant(when) is null)
            {
                return null;
            }
        }
        else if (oldest.ValueKind != JsonValueKind.Null)
        {
            return null;
        }

        return new OwnerActionsEntry(slug, counted, when, waiting);
    }

    /// <summary>The value when <paramref name="element"/> is a JSON integer (a bool or a float is not one), else null.</summary>
    private static BigInteger? Integer(JsonElement element)
    {
        if (element.ValueKind != JsonValueKind.Number)
        {
            return null;
        }

        var raw = element.GetRawText();
        var digits = raw.StartsWith('-') ? raw.Length - 1 : raw.Length;
        return raw.All(c => c is '-' or (>= '0' and <= '9')) && digits <= MaxIntegerDigits
            ? BigInteger.Parse(raw, CultureInfo.InvariantCulture)
            : null;
    }

    /// <summary>Writes the entry of <paramref name="slug"/> atomically, as the bytes of Python's
    /// <c>json.dumps(entry, sort_keys=True)</c> and a newline.</summary>
    public static void WriteEntry(string slug, BigInteger count, string? oldest, BigInteger answered = default)
    {
        var line = string.Create(
            CultureInfo.InvariantCulture,
            $"{{\"answered\": {answered}, \"count\": {count}, \"oldest\": {(oldest is null ? "null" : PythonJson.Quote(oldest))}, \"repo\": {PythonJson.Quote(slug)}, \"schema_version\": {SchemaVersion}}}\n");
        AgentPlatform.WriteAtomically(CachePath(slug), Encoding.UTF8.GetBytes(line));
    }

    /// <summary>The status-line text of an entry, without a newline; empty when there is nothing to say. Days are
    /// rounded down and never negative.</summary>
    public static string Render(OwnerActionsEntry? entry, double now)
    {
        if (entry is null)
        {
            return "";
        }

        var parts = new List<string>();
        if (entry.Count > 0)
        {
            if (entry.Oldest is null)
            {
                parts.Add($"owner {entry.Count}");
            }
            else
            {
                var days = Math.Max(0, FloorDivide(now - Instant(entry.Oldest)!.Value, 86400));
                parts.Add($"owner {entry.Count} (oldest {days.ToString("0", CultureInfo.InvariantCulture)}d)");
            }
        }

        if (entry.Answered > 0)
        {
            parts.Add($"answered {entry.Answered}");
        }

        return string.Join(", ", parts);
    }

    /// <summary>Python's <c>a // b</c> for floats and a positive <paramref name="b"/>.</summary>
    private static double FloorDivide(double a, double b)
    {
        var mod = a % b;
        var div = (a - mod) / b;
        if (mod != 0 && mod < 0)
        {
            div -= 1;
        }

        var floored = Math.Floor(div);
        return div - floored > 0.5 ? floored + 1 : floored;
    }

    /// <summary>The Unix time of an ISO 8601 instant with an offset, <c>Z</c> included, as Python's
    /// <c>datetime.fromisoformat(text).timestamp()</c> gives it; null for text Python refuses or without an offset.</summary>
    internal static double? Instant(string text) => IsoInstant.Parse(text);

    /// <summary>Python 3.13's <c>datetime.fromisoformat</c>, as its C parser reads text (a separator of any one character,
    /// basic or extended dates and times, week dates, fractions of any length, an offset or <c>Z</c>), reduced to the
    /// Unix time of the instant. Text without an offset is refused, as the cache requires one.</summary>
    private static class IsoInstant
    {
        private const long EpochTicks = 621_355_968_000_000_000;

        private sealed class Refused : Exception;

        /// <summary>The text as code points with the terminating zero C reads past its end.</summary>
        private sealed class Source(int[] points)
        {
            public int Length => points.Length - 1;

            public int this[int index] => index < points.Length ? points[index] : 0;
        }

        internal static double? Parse(string text)
        {
            try
            {
                return Instant(text);
            }
            catch (Refused)
            {
                return null;
            }
        }

        private static double Instant(string text)
        {
            var points = new List<int>();
            for (var i = 0; i < text.Length; i++)
            {
                if (char.IsHighSurrogate(text[i]) && i + 1 < text.Length && char.IsLowSurrogate(text[i + 1]))
                {
                    points.Add(char.ConvertToUtf32(text[i], text[i + 1]));
                    i++;
                }
                else if (char.IsSurrogate(text[i]))
                {
                    throw new Refused();
                }
                else
                {
                    points.Add(text[i]);
                }
            }

            points.Add(0);
            var s = new Source([.. points]);
            var length = s.Length;
            if (length < 7)
            {
                throw new Refused();
            }

            var at = Separator(s, length);
            var (year, month, day) = Date(s, at);
            if (length <= at)
            {
                throw new Refused();
            }

            var (hour, minute, second, micro, offsetSeconds, offsetMicro, zoned) = Time(s, at + 1, length);
            if (!zoned)
            {
                throw new Refused();
            }

            if (hour > 23 || minute > 59 || second > 59 || year is < 1 or > 9999 || month is < 1 or > 12
                || day < 1 || day > DateTime.DaysInMonth(year, month))
            {
                throw new Refused();
            }

            var days = (new DateTime(year, month, day, 0, 0, 0, DateTimeKind.Utc).Ticks - EpochTicks) / TimeSpan.TicksPerDay;
            var micros = (((days * 86400) + (hour * 3600L) + (minute * 60L) + second - offsetSeconds) * 1_000_000) + micro - offsetMicro;
            return Seconds(micros);
        }

        /// <summary>The seconds of a count of microseconds, correctly rounded as Python's integer true division is.</summary>
        private static double Seconds(long micros)
        {
            var sign = micros < 0 ? "-" : "";
            var magnitude = Math.Abs(micros);
            return double.Parse($"{sign}{magnitude / 1_000_000}.{magnitude % 1_000_000:D6}", CultureInfo.InvariantCulture);
        }

        private static bool Digit(int c) => c is >= '0' and <= '9';

        /// <summary>Where the date ends and the separator stands, from the layouts the date can take.</summary>
        private static int Separator(Source s, int length)
        {
            if (length == 7)
            {
                return 7;
            }

            if (s[4] == '-')
            {
                if (s[5] != 'W')
                {
                    return 10;
                }

                if (length < 8)
                {
                    throw new Refused();
                }

                if (length > 8 && s[8] == '-')
                {
                    if (length == 9)
                    {
                        throw new Refused();
                    }

                    return length > 10 && Digit(s[10]) ? 8 : 10;
                }

                return 8;
            }

            if (s[4] != 'W')
            {
                return 8;
            }

            var index = 7;
            while (index < length && Digit(s[index]))
            {
                index++;
            }

            return index < 9 ? index : (index % 2 == 0 ? 7 : 8);
        }

        private static int Digits(Source s, ref int at, int count)
        {
            var value = 0;
            for (var i = 0; i < count; i++)
            {
                if (!Digit(s[at]))
                {
                    throw new Refused();
                }

                value = (value * 10) + (s[at] - '0');
                at++;
            }

            return value;
        }

        private static (int Year, int Month, int Day) Date(Source s, int end)
        {
            var at = 0;
            var year = Digits(s, ref at, 4);
            var dashed = s[at] == '-';
            if (dashed)
            {
                at++;
            }

            if (s[at] == 'W')
            {
                at++;
                var week = Digits(s, ref at, 2);
                var weekday = 1;
                if (at < end)
                {
                    if (dashed && s[at++] != '-')
                    {
                        throw new Refused();
                    }

                    weekday = Digits(s, ref at, 1);
                }

                return IsoToDate(year, week, weekday);
            }

            var month = Digits(s, ref at, 2);
            if (dashed && s[at++] != '-')
            {
                throw new Refused();
            }

            return (year, month, Digits(s, ref at, 2));
        }

        private static (int Year, int Month, int Day) IsoToDate(int year, int week, int weekday)
        {
            if (year is < 1 or > 9999)
            {
                throw new Refused();
            }

            if (week is <= 0 or >= 53)
            {
                var first = (int)new DateTime(year, 1, 1).DayOfWeek;
                first = (first + 6) % 7;
                if (week != 53 || !(first == 3 || (first == 2 && DateTime.IsLeapYear(year))))
                {
                    throw new Refused();
                }
            }

            if (weekday is <= 0 or >= 8)
            {
                throw new Refused();
            }

            var january4 = new DateTime(year, 1, 4);
            var monday = january4.AddDays(-(((int)january4.DayOfWeek + 6) % 7));
            var days = ((week - 1) * 7) + weekday - 1;
            if (days > (DateTime.MaxValue - monday).Days)
            {
                throw new Refused(); // a date past year 9999, which Python's datetime refuses too
            }

            var date = monday.AddDays(days);
            return (date.Year, date.Month, date.Day);
        }

        /// <summary>The time part at <paramref name="start"/> up to <paramref name="end"/>, with its offset when it has one.</summary>
        private static (int Hour, int Minute, int Second, int Micro, int OffsetSeconds, int OffsetMicro, bool Zoned) Time(Source s, int start, int end)
        {
            var zone = start;
            while (zone < end && s[zone] is not ('Z' or '+' or '-'))
            {
                zone++;
            }

            var (hour, minute, second, micro, more) = Clock(s, start, zone);
            if (zone == end)
            {
                if (more)
                {
                    throw new Refused();
                }

                return (hour, minute, second, micro, 0, 0, false);
            }

            if (s[zone] == 'Z')
            {
                return s[zone + 1] != 0
                    ? throw new Refused()
                    : (hour, minute, second, micro, 0, 0, true);
            }

            var sign = s[zone] == '-' ? -1 : 1;
            var (h, m, sec, usec, trailing) = Clock(s, zone + 1, end);
            if (trailing)
            {
                throw new Refused();
            }

            var seconds = sign * ((h * 3600) + (m * 60) + sec);

            // An offset of whole seconds zero is UTC, whatever fraction was written after it.
            var microseconds = seconds == 0 ? 0 : sign * usec;
            if (Math.Abs(((long)seconds * 1_000_000) + microseconds) >= 86_400_000_000)
            {
                throw new Refused();
            }

            return (hour, minute, second, micro, seconds, microseconds, true);
        }

        /// <summary><c>HH[:?MM[:?SS[.fraction]]]</c>; <c>More</c> is whether text follows what was read.</summary>
        private static (int Hour, int Minute, int Second, int Micro, bool More) Clock(Source s, int start, int end)
        {
            var at = start;
            var values = new int[3];
            var separated = true;
            for (var i = 0; i < 3; i++)
            {
                values[i] = Digits(s, ref at, 2);
                var c = s[at++];
                if (i == 0)
                {
                    separated = c == ':';
                }

                if (at >= end)
                {
                    return (values[0], values[1], values[2], 0, c != 0);
                }

                if (separated && c == ':')
                {
                    continue;
                }

                if (c is '.' or ',')
                {
                    break;
                }

                if (!separated)
                {
                    at--;
                }
                else
                {
                    throw new Refused();
                }
            }

            var remaining = end - at;
            var take = remaining >= 6 ? 6 : remaining;
            if (take == 0)
            {
                throw new Refused();
            }

            var micro = Digits(s, ref at, take);
            if (take < 6)
            {
                micro *= (int)Math.Pow(10, 6 - take);
            }

            while (Digit(s[at]))
            {
                at++;
            }

            return (values[0], values[1], values[2], micro, s[at] != 0);
        }
    }
}
