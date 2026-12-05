using global::System.Text.Json;

namespace AgentTools.Claims;

/// <summary>The production <see cref="ILandProcesses"/>. Under replay (<c>CLAIMS_PARITY_SPAWNED</c> names a file) it starts no
/// process: it appends the argv from <c>land</c> on as one JSON line, owner options included when <c>CLAIMS_PARITY_OWNER</c>
/// (<c>&lt;pid&gt; &lt;start time&gt;</c>) names an owner, and answers the pid 4242. Otherwise it starts nothing and answers null,
/// as the Python does when its spawn raises <see cref="IOException"/>: the registration lapses after <c>LEASE_LAPSE</c> instead.</summary>
public sealed class LandProcesses(Func<string, string?> environment) : ILandProcesses
{
    public const string SpawnedEnv = "CLAIMS_PARITY_SPAWNED";
    public const string OwnerEnv = "CLAIMS_PARITY_OWNER";
    public const int ReplayPid = 4242;

    public int? StartKeeper(IReadOnlyList<string> argv)
    {
        if (environment(SpawnedEnv) is not { Length: > 0 } spawned)
        {
            return null;
        }

        List<string> started = [.. argv];
        if (environment(OwnerEnv)?.Split(' ', 2) is [var pid, var start] && pid.Length > 0)
        {
            started.AddRange(["--owner", pid, "--owner-start", start]);
        }

        File.AppendAllText(spawned, JsonSerializer.Serialize(started) + "\n");
        return ReplayPid;
    }
}
