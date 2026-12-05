using global::System.Text.Json;
using AgentTools.System;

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

    public int? StartKeeper(IReadOnlyList<string> argv, bool fromStep) =>
        environment(SpawnedEnv) is { Length: > 0 } spawned ? Replay(spawned, argv, fromStep) : null;

    /// <summary>The beater of a lease (<c>land hold</c>): under replay it is recorded as a keeper is; outside it nothing starts
    /// yet, so it throws <see cref="ProcessNotStarted"/>, as the Python's uncaught spawn error rises out of <c>_detach</c>.</summary>
    public int StartBeater(IReadOnlyList<string> argv) =>
        environment(SpawnedEnv) is { Length: > 0 } spawned
            ? Replay(spawned, argv, false)
            : throw new ProcessNotStarted("forge-claim: no beater can be started here");

    private int Replay(string spawned, IReadOnlyList<string> argv, bool fromStep)
    {
        List<string> started = [.. argv];
        if (environment(fromStep ? OwnerAboveEnv : OwnerEnv)?.Split(' ', 2) is [var pid, var start] && pid.Length > 0)
        {
            started.AddRange(["--owner", pid, "--owner-start", start]);
        }

        File.AppendAllText(spawned, JsonSerializer.Serialize(started) + "\n");
        return ReplayPid;
    }
}
