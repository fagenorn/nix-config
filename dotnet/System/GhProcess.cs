namespace AgentTools.System;

public sealed class GhProcess(ProcessRunner runner) : IGh
{
    public static IReadOnlyList<string> ClearedVariables { get; } = ["GITHUB_TOKEN", "GH_TOKEN"];

    public static TimeSpan Timeout { get; } = TimeSpan.FromSeconds(30);

    public Task<ProcessResult> RunAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken) =>
        runner.RunAsync("gh", argv, ClearedVariables, Timeout, cancellationToken);
}
