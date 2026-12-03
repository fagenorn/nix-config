namespace AgentTools.Claims;

/// <summary>The claimed worktree's path and its uncommitted paths, each null when the host cannot report it.</summary>
public sealed record WorktreeReport(string? Worktree, IReadOnlyList<string>? Uncommitted);

/// <summary>Every reading forge-claim takes of the machine it runs on (as <c>claim_takeover</c>): who the caller is, the
/// process that holds a claim, whether a holding session still runs, this host's name and the claimed worktree.</summary>
public interface IClaimHost
{
    /// <summary>This host's short name.</summary>
    string ThisHost { get; }

    /// <summary>The caller's <c>session</c> and <c>sprint</c> ids, each only when it fits its pattern.</summary>
    IReadOnlyDictionary<string, string> Identity();

    /// <summary>The claim fields <c>pid</c> and <c>pstart</c> naming the process that holds the claim; empty when it cannot be named.</summary>
    IReadOnlyDictionary<string, string> ProcessFields(string? holder);

    /// <summary>Whether <paramref name="session"/> (or the process <paramref name="pid"/>, started at <paramref name="start"/>)
    /// is gone, running or unreadable, read by <paramref name="caller"/>; never throws.</summary>
    SessionReading SessionReading(string? session, string caller, long? pid, string? start);

    WorktreeReport WorktreeReport(string slug, string? branch);

    /// <summary>Whether a session other than <paramref name="caller"/> may run in <paramref name="worktree"/>.</summary>
    bool WorktreeHeld(string? worktree, string caller);
}
