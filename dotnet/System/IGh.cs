namespace AgentTools.System;

public interface IGh
{
    /// <summary>Runs <c>gh</c> with <paramref name="argv"/>, which starts after the program name.</summary>
    Task<ProcessResult> RunAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken);
}
