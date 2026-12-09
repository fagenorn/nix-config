using global::System.Text.Json;
using AgentTools.System;

namespace AgentTools.Claims;

/// <summary>Starts the tool itself with <paramref name="arguments"/> detached and answers the child's pid; production binds it to
/// <see cref="ProcessRunner.StartDetached"/> with its streams in <c>/dev/null</c>, as the Python's DEVNULL streams. It throws
/// <see cref="ProcessNotStarted"/> or <see cref="IOException"/> when nothing started.</summary>
public delegate int DetachedStart(IReadOnlyList<string> arguments);

/// <summary>The production <see cref="ILandProcesses"/>. Under replay (<c>CLAIMS_PARITY_SPAWNED</c> names a file) it starts no
/// process: it appends the argv from <c>land</c> on as one JSON line, owner options included when <c>CLAIMS_PARITY_OWNER</c>
/// (<c>&lt;pid&gt; &lt;start time&gt;</c>) names an owner (<c>CLAIMS_PARITY_OWNER_ABOVE</c> for a keeper started from a step),
/// and answers the pid 4242. Otherwise it finds the owner through <paramref name="ps"/> and starts <c>forge-claim</c> with the argv
/// and <c>--owner P --owner-start S</c> through <paramref name="start"/> (python's <c>_spawn</c>). A keeper whose start fails answers
/// null, as the Python does when its spawn raises <see cref="IOException"/>: the registration lapses after <c>LEASE_LAPSE</c> instead.
/// A beater's failed start is thrown, as the Python's <c>spawn_beater</c> lets it rise. An owner pid that <paramref name="probe"/> finds missing is
/// gone even when ps cannot be run.</summary>
public sealed class LandProcesses(Func<string, string?> environment, PsRunner? ps = null, DetachedStart? start = null, Func<int, ProcessState>? probe = null) : ILandProcesses
{
    public const string SpawnedEnv = "CLAIMS_PARITY_SPAWNED";
    public const string OwnerEnv = "CLAIMS_PARITY_OWNER";
    public const string OwnerAboveEnv = "CLAIMS_PARITY_OWNER_ABOVE";
    public const int ReplayPid = 4242;

    /// <summary>Whether the owner still runs, read through the probe and ps; with no ps given (replay) every owner is alive.</summary>
    public Task<bool> OwnerAliveAsync(int pid, string? start, CancellationToken cancellationToken) =>
        ps is null ? Task.FromResult(true) : new LandOwner(ps, probe).AliveAsync(pid, start, cancellationToken);

    public async Task<int?> StartKeeperAsync(IReadOnlyList<string> argv, bool fromStep, CancellationToken cancellationToken)
    {
        if (environment(SpawnedEnv) is { Length: > 0 } spawned)
        {
            return await ReplayAsync(spawned, argv, fromStep, cancellationToken);
        }

        try
        {
            return await StartAsync(argv, fromStep ? 1 : 0, cancellationToken);
        }
        catch (Exception error) when (error is ProcessNotStarted or IOException)
        {
            return null;
        }
    }

    /// <summary>The beater of a lease (<c>land hold</c>), owned by the session that runs the caller. A start that fails is thrown:
    /// the Python's uncaught spawn error rises out of <c>_detach</c>.</summary>
    public async Task<int> StartBeaterAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken) =>
        environment(SpawnedEnv) is { Length: > 0 } spawned ? await ReplayAsync(spawned, argv, false, cancellationToken) : await StartAsync(argv, 0, cancellationToken);

    private async Task<int> StartAsync(IReadOnlyList<string> argv, int above, CancellationToken cancellationToken)
    {
        var started = start ?? throw new ProcessNotStarted("forge-claim: no process can be started here");
        List<string> arguments = ["forge-claim", .. argv];
        // The owner is found at most once, here, and awaited: the lookup is a few ps runs, and nothing blocks a caller's thread on them.
        if (ps is not null
            && await new LandOwner(ps).FindOwnerAsync(above, cancellationToken) is var (pid, since))
        {
            arguments.AddRange(["--owner", pid.ToString(global::System.Globalization.CultureInfo.InvariantCulture), "--owner-start", since]);
        }

        cancellationToken.ThrowIfCancellationRequested(); // a command cancelled while ps ran starts nothing
        return started(arguments);
    }

    private async Task<int> ReplayAsync(string spawned, IReadOnlyList<string> argv, bool fromStep, CancellationToken cancellationToken)
    {
        List<string> started = [.. argv];
        if (environment(fromStep ? OwnerAboveEnv : OwnerEnv)?.Split(' ', 2) is [var pid, var start] && pid.Length > 0)
        {
            started.AddRange(["--owner", pid, "--owner-start", start]);
        }

        await File.AppendAllTextAsync(spawned, JsonSerializer.Serialize(started) + "\n", cancellationToken);
        return ReplayPid;
    }
}
