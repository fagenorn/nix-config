using global::System.Text.Json;

namespace AgentTools.Claims;

/// <summary>The production <see cref="ILandProcesses"/>. Under replay (<c>CLAIMS_PARITY_SPAWNED</c> names a file) it starts no
/// process: it appends the argv from <c>land</c> on as one JSON line, owner options included when <c>CLAIMS_PARITY_OWNER</c>
/// (<c>&lt;pid&gt; &lt;start time&gt;</c>) names an owner (<c>CLAIMS_PARITY_OWNER_ABOVE</c> for a keeper started from a step),
/// and answers the pid 4242. Otherwise it starts nothing and answers null,
/// as the Python does when its spawn raises <see cref="IOException"/>: the registration lapses after <c>LEASE_LAPSE</c> instead.</summary>
public sealed class LandProcesses(Func<string, string?> environment, PsRunner? ps = null) : ILandProcesses
{
    public const string SpawnedEnv = "CLAIMS_PARITY_SPAWNED";
    public const string OwnerEnv = "CLAIMS_PARITY_OWNER";
    public const string OwnerAboveEnv = "CLAIMS_PARITY_OWNER_ABOVE";
    public const int ReplayPid = 4242;

    /// <summary>Whether the owner still runs, read through ps; with no ps given (replay) every owner is alive.</summary>
    public Task<bool> OwnerAliveAsync(int pid, string? start, CancellationToken cancellationToken) =>
        ps is null ? Task.FromResult(true) : new LandOwner(ps).AliveAsync(pid, start, cancellationToken);

    public int? StartKeeper(IReadOnlyList<string> argv, bool fromStep)
    {
        if (environment(SpawnedEnv) is not { Length: > 0 } spawned)
        {
            return null;
        }

        List<string> started = [.. argv];
        if (environment(fromStep ? OwnerAboveEnv : OwnerEnv)?.Split(' ', 2) is [var pid, var start] && pid.Length > 0)
        {
            started.AddRange(["--owner", pid, "--owner-start", start]);
        }

        File.AppendAllText(spawned, JsonSerializer.Serialize(started) + "\n");
        return ReplayPid;
    }
}
