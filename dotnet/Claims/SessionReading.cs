namespace AgentTools.Claims;

/// <summary>What a host can prove of a claim's holding session: <see cref="Gone"/> only when it provably no longer runs,
/// <see cref="Running"/> when it may, <see cref="Unreadable"/> when the host cannot tell.</summary>
public enum SessionReading
{
    Gone,
    Running,
    Unreadable,
}
