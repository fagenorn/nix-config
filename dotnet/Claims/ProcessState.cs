namespace AgentTools.Claims;

/// <summary>Whether a process exists: a missing one is provably gone, any other answer may be running.</summary>
public enum ProcessState
{
    Alive,
    Missing,
}
