using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;

namespace AgentTools.Claims;

/// <summary>Runs a program with every git repository selector cleared from its environment, so a hook's or a worktree's
/// <c>GIT_DIR</c> cannot point a read-only git command at another repository.</summary>
public static class RepositoryProgram
{
    private static readonly string[] RepositoryEnvironment =
    [
        "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_PREFIX", "GIT_IMPLICIT_WORK_TREE",
    ];

    private static readonly TimeSpan CommandTimeout = TimeSpan.FromSeconds(30);

    /// <summary>Runs <paramref name="program"/> with the arguments, no repository selector in its environment; its standard
    /// output when it exits 0 within thirty seconds, else null.</summary>
    public static string? Run(string program, IReadOnlyList<string> arguments)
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
