using AgentTools.System;

namespace AgentTools.Claims;

/// <summary>How a statusline starts the detached refresh of one repository (python's <c>spawn_refresh</c>): the one seam
/// the statusline's tests replace with a recording fake.</summary>
public interface IRefreshStarter
{
    /// <summary>Starts <c>owner-actions</c> with <paramref name="arguments"/> (<c>refresh --repo &lt;slug&gt;</c>) detached, its
    /// output truncated into <paramref name="log"/>, and returns without waiting. The child finds <paramref name="claim"/>
    /// in its environment and takes that claim file's lock before it refreshes.</summary>
    /// <exception cref="ProcessNotStarted">The child did not start.</exception>
    /// <exception cref="IOException">The log could not be written.</exception>
    /// <exception cref="UnauthorizedAccessException">The log could not be written.</exception>
    void Start(IReadOnlyList<string> arguments, string log, string claim);
}

/// <summary>The production starter: the process runner's one detached self-start (issue decision Q6).</summary>
public sealed class DetachedRefreshStarter(ProcessRunner runner) : IRefreshStarter
{
    public void Start(IReadOnlyList<string> arguments, string log, string claim)
    {
        Directory.CreateDirectory(Path.GetDirectoryName(Path.GetFullPath(log))!);
        runner.StartDetached(
            ["owner-actions", .. arguments],
            log,
            new Dictionary<string, string> { [OwnerActions.ClaimVariable] = claim });
    }
}
