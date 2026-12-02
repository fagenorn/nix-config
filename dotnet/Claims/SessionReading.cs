namespace AgentTools.Claims;

/// <summary>What a host can prove of a claim's holding session: <see cref="Gone"/> only when it provably no longer runs,
/// <see cref="Running"/> when it may, <see cref="Unreadable"/> (the default value, so an unset reading proves nothing) when the host cannot tell.</summary>
public enum SessionReading
{
    Unreadable,
    Gone,
    Running,
}
