using Verdict = AgentTools.Claims.SessionReading;

namespace AgentTools.Claims.Tests;

/// <summary>A holder liveness that answers what it is set to; by default it proves nothing: the session reads unreadable,
/// no process is named and no worktree is held.</summary>
internal class StubLiveness : IHolderLiveness
{
    public Verdict Session { get; init; } = Verdict.Unreadable;

    public IReadOnlyDictionary<string, string> Fields { get; init; } = new Dictionary<string, string>();

    public bool Held { get; init; }

    public virtual SessionReading SessionReading(string? session, string caller, long? pid, string? start) => Session;

    public virtual IReadOnlyDictionary<string, string> ProcessFields(string? holder) => Fields;

    public virtual bool WorktreeHeld(string? worktree, string caller) => Held;
}
