namespace AgentTools.Claims;

/// <summary>The three readings <c>claim_takeover</c> takes of the session registry and the process file system: whether a
/// holding session still runs, which process holds a claim and whether another session may run in a worktree. Claims owns the
/// question and the host that composes it supplies the answer. Every reading that fails is unreadable, never an exception.</summary>
public interface IHolderLiveness
{
    /// <summary>Whether <paramref name="session"/> (or the process <paramref name="pid"/>, started at <paramref name="start"/>)
    /// is gone, running or unreadable, read by <paramref name="caller"/>; never throws.</summary>
    SessionReading SessionReading(string? session, string caller, long? pid, string? start);

    /// <summary>The claim fields <c>pid</c> and <c>pstart</c> naming the process that holds <paramref name="holder"/>'s claim;
    /// empty when it cannot be named.</summary>
    IReadOnlyDictionary<string, string> ProcessFields(string? holder);

    /// <summary>Whether a session other than <paramref name="caller"/> may run in <paramref name="worktree"/>.</summary>
    bool WorktreeHeld(string? worktree, string caller);
}
