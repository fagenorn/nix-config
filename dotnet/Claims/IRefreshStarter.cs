using AgentTools.System;
using Microsoft.Win32.SafeHandles;

namespace AgentTools.Claims;

/// <summary>How a statusline starts the detached refresh of one repository (python's <c>spawn_refresh</c>): the one seam
/// the statusline's tests replace with a recording fake.</summary>
public interface IRefreshStarter
{
    /// <summary>Starts <c>owner-actions</c> with <paramref name="arguments"/> (<c>refresh --repo &lt;slug&gt;</c>) detached, its
    /// output truncated into <paramref name="log"/>, and returns without waiting. The child inherits <paramref name="claim"/>,
    /// the descriptor holding the repository's claim lock, and finds its number in its environment: the lock is held
    /// without a gap from the statusline's claim to the child's end, however long the child takes to start.</summary>
    /// <exception cref="ProcessNotStarted">The child did not start.</exception>
    /// <exception cref="IOException">The log could not be written.</exception>
    /// <exception cref="UnauthorizedAccessException">The log could not be written.</exception>
    void Start(IReadOnlyList<string> arguments, string log, SafeFileHandle claim);
}

/// <summary>The production starter: the process runner's one detached self-start (issue decision Q6).</summary>
public sealed class DetachedRefreshStarter(ProcessRunner runner) : IRefreshStarter
{
    public void Start(IReadOnlyList<string> arguments, string log, SafeFileHandle claim)
    {
        Directory.CreateDirectory(Path.GetDirectoryName(Path.GetFullPath(log))!);
        _ = runner.StartDetached(
            ["owner-actions", .. arguments],
            log,
            new Dictionary<string, string>(),
            (OwnerActions.ClaimVariable, claim));
    }
}
