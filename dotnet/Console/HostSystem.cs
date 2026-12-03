using global::System.Diagnostics;
using AgentTools.Claims;

namespace AgentTools.Console;

/// <summary>Whether a process exists: a missing one is provably gone, any other answer may be running.</summary>
public enum ProcessState
{
    Alive,
    Missing,
}

/// <summary>Everything the production <see cref="ClaimHost"/> reads of the machine outside the environment: the home directory,
/// the process file system and machine id, a process probe, this process's id and a program run (its standard output
/// when it exits 0, else null). Tests point it at a directory tree and a script.</summary>
public sealed record HostSystem
{
    public string Home { get; init; } = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);

    public string Proc { get; init; } = "/proc";

    public string MachineId { get; init; } = "/etc/machine-id";

    /// <summary>Whether the registry operation (<c>scandir</c>, <c>stat</c> or <c>open</c>) on the path is refused; the answer is
    /// false everywhere but in a test, which denies a path that no file mode can deny a privileged process.</summary>
    public Func<string, string, bool> Denied { get; init; } = (_, _) => false;

    /// <summary>Probes a process id; throws for an answer that proves neither.</summary>
    public Func<int, ProcessState> Probe { get; init; } = Probing;

    /// <summary>This process's id; its ancestors are read from it.</summary>
    public int OwnPid { get; init; } = Environment.ProcessId;

    /// <summary>Runs <c>program</c> with the arguments, no repository selector in its environment (<see cref="RepositoryProgram"/>);
    /// its standard output when it exits 0 within thirty seconds, else null.</summary>
    public Func<string, IReadOnlyList<string>, string?> Run { get; init; } = RepositoryProgram.Run;

    private static ProcessState Probing(int pid)
    {
        try
        {
            using var process = Process.GetProcessById(pid);
            return ProcessState.Alive;
        }
        catch (ArgumentException)
        {
            return ProcessState.Missing;
        }
    }
}
