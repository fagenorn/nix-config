using global::System.Diagnostics;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;

namespace AgentTools.Claims;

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
    private static readonly string[] RepositoryEnvironment =
    [
        "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_PREFIX", "GIT_IMPLICIT_WORK_TREE",
    ];

    private static readonly TimeSpan CommandTimeout = TimeSpan.FromSeconds(30);

    public string Home { get; init; } = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);

    public string Proc { get; init; } = "/proc";

    public string MachineId { get; init; } = "/etc/machine-id";

    /// <summary>Probes a process id; throws for an answer that proves neither.</summary>
    public Func<int, ProcessState> Probe { get; init; } = Probing;

    /// <summary>This process's id; its ancestors are read from it.</summary>
    public int OwnPid { get; init; } = Environment.ProcessId;

    /// <summary>Runs <c>program</c> with the arguments, no repository selector in its environment; its standard output when
    /// it exits 0 within thirty seconds, else null.</summary>
    public Func<string, IReadOnlyList<string>, string?> Run { get; init; } = Running;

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

    private static string? Running(string program, IReadOnlyList<string> arguments)
    {
        try
        {
            var result = new ProcessRunner(NullLogger<ProcessRunner>.Instance)
                .RunAsync(program, arguments, RepositoryEnvironment, CommandTimeout, CancellationToken.None)
                .GetAwaiter()
                .GetResult();
            return result.ExitCode == 0 && !result.TimedOut ? result.Stdout : null;
        }
        catch (ProcessNotStarted)
        {
            return null;
        }
    }
}
