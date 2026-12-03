using global::System.Text.RegularExpressions;

namespace AgentTools.Claims;

/// <summary>The pure rules of <c>agent_tools.claims.claim_takeover</c> over an <see cref="IClaimHost"/>: who the caller is,
/// whether a claim is one the caller may take over now (<see cref="Qualifies"/>) or was parked for it
/// (<see cref="HandoverEligible"/>), and whether a holder is a batch.</summary>
public static partial class ClaimTakeover
{
    public const string SessionEnv = "CLAUDE_CODE_SESSION_ID";
    public const string SprintEnv = "CONSOLE_SPRINT_ID";
    public const string StoppedField = "stopped";

    public static readonly IReadOnlyList<string> IdentityKeys = ["session", "sprint"];
    public static readonly IReadOnlyList<string> ProcessKeys = ["pid", "pstart"];

    public static bool IsSession(string text) => Session().IsMatch(text);

    public static bool IsSprint(string text) => Sprint().IsMatch(text);

    /// <summary>Whether <paramref name="holder"/> (<c>&lt;host&gt;/&lt;id&gt;</c>) names a batch rather than a session (<c>session-&lt;id&gt;</c>).</summary>
    public static bool IsBatch(string? holder)
    {
        var parts = (holder ?? "").Split('/', 2);
        return parts.Length == 2 && parts[1].Length > 0 && !parts[1].StartsWith("session-", StringComparison.Ordinal);
    }

    /// <summary>Whether <paramref name="claim"/> is one its run parked (<c>stopped</c>) on this host, in the caller's sprint.</summary>
    public static bool HandoverEligible(Marker claim, IClaimHost host)
    {
        var sprint = Field(claim, "sprint");
        if (Field(claim, StoppedField) is null || sprint is null || !IsSprint(sprint))
        {
            return false;
        }

        if (!host.Identity().TryGetValue("sprint", out var own) || own != sprint)
        {
            return false;
        }

        return HostOf(Field(claim, "holder")) == host.ThisHost;
    }

    /// <summary>Whether the caller may take <paramref name="claim"/> over now: same host and sprint, another session, holder
    /// gone. A claim that records no <c>pid</c> and names a session also needs <paramref name="idle"/> to hold, read last.</summary>
    public static bool Qualifies(Marker claim, IClaimHost host, Func<bool>? idle = null)
    {
        var session = Field(claim, "session");
        var sprint = Field(claim, "sprint");
        if (session is not null && !IsSession(session))
        {
            return false;
        }

        if (sprint is null || !IsSprint(sprint))
        {
            return false;
        }

        var holder = Field(claim, "holder");
        var batch = IsBatch(holder);
        var pid = Field(claim, "pid");
        var start = Field(claim, "pstart");
        if (pid is null && (session is null || start is not null))
        {
            return false;
        }

        if (session is null && !batch)
        {
            return false;
        }

        if (pid is not null && (!Pid().IsMatch(pid) || (start is not null && !Start().IsMatch(start))))
        {
            return false;
        }

        var identity = host.Identity();
        if (!IdentityKeys.All(identity.ContainsKey) || identity["sprint"] != sprint || identity["session"] == session)
        {
            return false;
        }

        if (HostOf(holder) != host.ThisHost)
        {
            return false;
        }

        long? process = null;
        if (pid is not null)
        {
            if (!long.TryParse(pid, out var parsed))
            {
                return false; // Python's reading of a pid that overflows is unreadable.
            }

            process = parsed;
        }

        var named = batch && pid is not null ? null : session;
        if (host.SessionReading(named, identity["session"], process, start) != SessionReading.Gone)
        {
            return false;
        }

        return pid is not null || (idle is not null && idle());
    }

    private static string? Field(Marker claim, string key) =>
        claim.Fields.Where(pair => pair.Key == key).Select(pair => pair.Value).FirstOrDefault();

    private static string HostOf(string? holder) => (holder ?? "").Split('/', 2)[0];

    [GeneratedRegex(@"\A[A-Za-z0-9][A-Za-z0-9._-]*\z", RegexOptions.CultureInvariant)]
    private static partial Regex Session();

    [GeneratedRegex(@"\A[0-9a-f]{16}\z", RegexOptions.CultureInvariant)]
    private static partial Regex Sprint();

    [GeneratedRegex(@"\A[1-9][0-9]*\z", RegexOptions.CultureInvariant)]
    private static partial Regex Pid();

    [GeneratedRegex(@"\A(?:0|[1-9][0-9]*)\z", RegexOptions.CultureInvariant)]
    private static partial Regex Start();
}
