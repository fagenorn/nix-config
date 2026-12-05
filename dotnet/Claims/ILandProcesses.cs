namespace AgentTools.Claims;

/// <summary>The one way a land action starts a background process of its own: the keeper of a kept place (ADR-claims-013), and the check of a beater's owner.</summary>
public interface ILandProcesses
{
    /// <summary>Starts <c>forge-claim land keep</c> for <paramref name="argv"/> (from <c>land</c> on, no owner options) and
    /// answers its pid, or null when nothing started. With <paramref name="fromStep"/> the keeper's owner is the session
    /// above the step that runs the caller, not the step.</summary>
    int? StartKeeper(IReadOnlyList<string> argv, bool fromStep);

    /// <summary>Whether the owner <paramref name="pid"/> that started at <paramref name="start"/> still runs, as <see cref="LandOwner.AliveAsync"/>
    /// reads it; a beater ends as abandoned once its owner is gone.</summary>
    Task<bool> OwnerAliveAsync(int pid, string? start, CancellationToken cancellationToken);
}
