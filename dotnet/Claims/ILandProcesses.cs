namespace AgentTools.Claims;

/// <summary>The one way a land action starts a background process of its own: the keeper of a kept place (ADR-claims-013).</summary>
public interface ILandProcesses
{
    /// <summary>Starts <c>forge-claim land keep</c> for <paramref name="argv"/>, the argument vector from <c>land</c> on, owner
    /// options excluded, and answers the pid it runs as; null when nothing was started.</summary>
    int? StartKeeper(IReadOnlyList<string> argv);
}
