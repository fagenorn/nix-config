using global::System.Net;

namespace AgentTools.Claims;

/// <summary>The production host: the caller's identity from the environment and this host's short name, no process
/// fields, every session reading <see cref="SessionReading.Unreadable"/>, no worktree report and no worktree held, so a
/// claim is never taken over early and only a handover (host and sprint, no liveness) works.</summary>
public sealed class ClaimHost(Func<string, string?> environment) : IClaimHost
{
    private static readonly IReadOnlyDictionary<string, string> None = new Dictionary<string, string>();

    public ClaimHost()
        : this(Environment.GetEnvironmentVariable)
    {
    }

    public string ThisHost => Dns.GetHostName().Split('.', 2)[0];

    public IReadOnlyDictionary<string, string> Identity()
    {
        var identity = new Dictionary<string, string>();
        if (environment(ClaimTakeover.SessionEnv) is { } session && ClaimTakeover.IsSession(session))
        {
            identity["session"] = session;
        }

        if (environment(ClaimTakeover.SprintEnv) is { } sprint && ClaimTakeover.IsSprint(sprint))
        {
            identity["sprint"] = sprint;
        }

        return identity;
    }

    public IReadOnlyDictionary<string, string> ProcessFields(string? holder) => None;

    public SessionReading SessionReading(string? session, string caller, long? pid, string? start) => Claims.SessionReading.Unreadable;

    public WorktreeReport WorktreeReport(string slug, string? branch) => new(null, null);

    public bool WorktreeHeld(string? worktree, string caller) => false;
}
