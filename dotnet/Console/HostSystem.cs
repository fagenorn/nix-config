using global::System.Diagnostics;
using AgentTools.Claims;
using Microsoft.Win32.SafeHandles;

namespace AgentTools.Console;

/// <summary>Everything the production <see cref="SessionRegistry"/> reads of the machine outside the environment: the home directory,
/// the process file system and machine id, a process probe, this process's id and a program run (its standard output
/// when it exits 0, else null). Tests point it at a directory tree and a script.</summary>
public sealed record HostSystem
{
    public string Home { get; init; } = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);

    public string Proc { get; init; } = "/proc";

    public string MachineId { get; init; } = "/etc/machine-id";

    /// <summary>Probes a process id; throws for an answer that proves neither.</summary>
    public Func<int, ProcessState> Probe { get; init; } = Probing;

    /// <summary>This process's id; its ancestors are read from it.</summary>
    public int OwnPid { get; init; } = Environment.ProcessId;

    /// <summary>Runs <c>program</c> with the arguments, no repository selector in its environment; its standard output when
    /// it exits 0 within thirty seconds, else null.</summary>
    public Func<string, IReadOnlyList<string>, string?> Run { get; init; } = RepositoryProgram.Run;

    /// <summary>The entries (full paths) of a directory; throws when it is missing or unreadable.</summary>
    public Func<string, IEnumerable<string>> Entries { get; init; } = Directory.EnumerateFileSystemEntries;

    /// <summary>The attributes of a path; throws when it is missing or unreadable.</summary>
    public Func<string, FileAttributes> Attributes { get; init; } = File.GetAttributes;

    /// <summary>Opens a registry record for reading; null for a name that vanished, an exception for anything but a readable
    /// regular file.</summary>
    public Func<string, SafeFileHandle?> OpenRecord { get; init; } = RegistryRecord.Open;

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
