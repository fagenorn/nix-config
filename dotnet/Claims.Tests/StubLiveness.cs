namespace AgentTools.Claims.Tests;

/// <summary>A holder liveness with fixed answers. By default it proves nothing: the session reads unreadable, no process
/// fields name the holder and no session holds the worktree, which is what a host with no session registry answered.</summary>
public sealed record StubLiveness : IHolderLiveness
{
    public Claims.SessionReading Reading { get; init; } = Claims.SessionReading.Unreadable;

    public IReadOnlyDictionary<string, string> Fields { get; init; } = new Dictionary<string, string>();

    public bool Held { get; init; }

    Claims.SessionReading IHolderLiveness.SessionReading(string? session, string caller, long? pid, string? start) => Reading;

    public IReadOnlyDictionary<string, string> ProcessFields(string? holder) => Fields;

    public bool WorktreeHeld(string? worktree, string caller) => Held;
}
