using AgentTools.System;

namespace AgentTools.Claims;

/// <summary>The one way a land action starts a background process of its own: the keeper of a kept place (ADR-claims-013), and the check of a beater's owner.</summary>
public interface ILandProcesses
{
    /// <summary>Starts <c>forge-claim land keep</c> for <paramref name="argv"/> (from <c>land</c> on, no owner options) and
    /// answers its pid, or null when nothing started. With <paramref name="fromStep"/> the keeper's owner is the session
    /// above the step that runs the caller, not the step. A cancelled <paramref name="cancellationToken"/> starts nothing and throws
    /// <see cref="OperationCanceledException"/>.</summary>
    Task<int?> StartKeeperAsync(IReadOnlyList<string> argv, bool fromStep, CancellationToken cancellationToken);

    /// <summary>Whether the owner <paramref name="pid"/> that started at <paramref name="start"/> still runs, as <see cref="LandOwner.AliveAsync"/>
    /// reads it; a beater ends as abandoned once its owner is gone.</summary>
    Task<bool> OwnerAliveAsync(int pid, string? start, CancellationToken cancellationToken);

    /// <summary>Starts <c>forge-claim</c> with <paramref name="argv"/> (<c>land hold</c> from <c>land</c> on, no owner options) as the
    /// beater of a lease, owned by the session that runs the caller, and answers its pid. It never answers null: it throws
    /// <see cref="ProcessNotStarted"/> or <see cref="IOException"/> when nothing started, which the caller does not catch.</summary>
    Task<int> StartBeaterAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken);
}
