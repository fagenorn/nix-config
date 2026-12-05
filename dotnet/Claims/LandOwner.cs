using global::System.Globalization;
using AgentTools.System;

namespace AgentTools.Claims;

/// <summary>Runs <c>ps</c> with the given arguments, waiting at most the given time; production binds it to
/// <see cref="PsOnPath"/>. It throws <see cref="ProcessNotStarted"/> when ps did not start.</summary>
public delegate Task<ProcessResult> PsRunner(IReadOnlyList<string> arguments, TimeSpan timeout, CancellationToken cancellationToken);

/// <summary>
/// The session that runs a land step, found through <c>ps -o ppid=,lstart=,comm= -p &lt;pid&gt;</c> and checked through the process
/// <paramref name="probe"/> (python's <c>kill(pid, 0)</c>) and then ps (python's <c>_proc</c>, <c>find_owner</c> and <c>owner_alive</c>): a beater or keeper ends as
/// abandoned when its owner is gone, so a dead lander's lease lapses instead of being beaten on.
/// </summary>
public sealed class LandOwner(PsRunner ps, Func<int, ProcessState>? probe = null)
{
    /// <summary>The ancestors looked through for an owner that is not a shell.</summary>
    public const int OwnerDepth = 16;

    private static readonly TimeSpan PsTimeout = TimeSpan.FromSeconds(10);

    private static readonly HashSet<string> Shells = ["sh", "bash", "zsh", "dash", "ksh", "fish", "csh", "tcsh"];

    /// <summary>The production <see cref="PsRunner"/>: <c>ps</c> found on PATH, as the Python's <c>_proc</c> runs it. A fixed directory
    /// would leave a host that keeps ps elsewhere (NixOS has no <c>/bin/ps</c>) with a ps that never starts, and every owner would count as alive.</summary>
    public static PsRunner PsOnPath(ProcessRunner runner) =>
        (arguments, timeout, token) => runner.RunAsync("ps", arguments, [], timeout, token);

    private enum Reading
    {
        Line,
        Gone,
        Unknown,
    }

    /// <summary>
    /// The pid and start time of the nearest ancestor of this process that is not a shell (the session that runs the step), or
    /// null when there is none to be found. <paramref name="above"/> ancestors that are not shells are passed over first: a
    /// child that a short-lived step process runs (<c>landing</c>, <c>release --from-step</c>) names the session above that
    /// step, which ends when the child's answer is read. The walk starts at this process's own ps line, whose parent is the
    /// first ancestor looked at.
    /// </summary>
    public async Task<(int Pid, string Start)?> FindOwnerAsync(int above, CancellationToken cancellationToken)
    {
        if (await ReadAsync(Environment.ProcessId, cancellationToken) is not (Reading.Line, { } own))
        {
            return null;
        }

        var pid = own.Parent;
        for (var depth = 0; depth < OwnerDepth; depth++)
        {
            if (pid <= 1 || await ReadAsync(pid, cancellationToken) is not (Reading.Line, { } info))
            {
                return null;
            }

            if (!Shells.Contains(Path.GetFileName(info.Command).TrimStart('-')))
            {
                if (above <= 0)
                {
                    return (pid, info.Start);
                }

                above--;
            }

            pid = info.Parent;
        }

        return null;
    }

    /// <summary>
    /// Whether the process <paramref name="pid"/> that started at <paramref name="start"/> still runs; a pid another process now
    /// has is not it. A pid the probe finds missing is gone whatever ps would say; otherwise only ps exiting 1 with no line says it is
    /// gone: a ps that did not start, timed out or failed otherwise says nothing, and the owner counts as alive, as does one given no
    /// start time.
    /// </summary>
    public async Task<bool> AliveAsync(int pid, string? start, CancellationToken cancellationToken)
    {
        if (probe?.Invoke(pid) == ProcessState.Missing)
        {
            return false;
        }

        var reading = await ReadAsync(pid, cancellationToken);
        return reading.State switch
        {
            Reading.Gone => false,
            Reading.Line => start is null || reading.Line!.Start == start,
            _ => true,
        };
    }

    private async Task<(Reading State, ProcLine? Line)> ReadAsync(int pid, CancellationToken cancellationToken)
    {
        ProcessResult done;
        try
        {
            done = await ps(["-o", "ppid=,lstart=,comm=", "-p", pid.ToString(CultureInfo.InvariantCulture)], PsTimeout, cancellationToken);
        }
        catch (ProcessNotStarted)
        {
            return (Reading.Unknown, null);
        }

        if (done.TimedOut)
        {
            return (Reading.Unknown, null);
        }

        var words = done.Stdout.Split((char[]?)null, StringSplitOptions.RemoveEmptyEntries);
        if (done.ExitCode == 1 && words.Length == 0)
        {
            return (Reading.Gone, null);
        }

        if (done.ExitCode != 0 || words.Length < 7 || !int.TryParse(words[0], NumberStyles.None, CultureInfo.InvariantCulture, out var parent))
        {
            return (Reading.Unknown, null);
        }

        return (Reading.Line, new ProcLine(parent, string.Join(' ', words[1..6]), string.Join(' ', words[6..])));
    }

    private sealed record ProcLine(int Parent, string Start, string Command);
}
