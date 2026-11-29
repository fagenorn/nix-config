namespace AgentTools.System;

/// <summary>The real <c>gh</c>; <paramref name="program"/> is the one that runs, <c>gh</c> on the PATH unless a test
/// names another.</summary>
public sealed class GhProcess(ProcessRunner runner, string program = "gh") : IGh
{
    public static IReadOnlyList<string> ClearedVariables { get; } = ["GITHUB_TOKEN", "GH_TOKEN"];

    public static TimeSpan Timeout { get; } = TimeSpan.FromSeconds(30);

    public Task<ProcessResult> RunAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken) =>
        runner.RunAsync(program, argv, ClearedVariables, Timeout, cancellationToken);
}
