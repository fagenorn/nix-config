using AgentTools.System;

namespace AgentTools.Claims;

/// <summary>What one land action answered: the result and the exit code the command prints it with.</summary>
public sealed record LandOutcome(LandResult Result, int Exit);

/// <summary>The cross-host land lock of the removed Python <c>forge_land_lock</c>. It answers <c>status</c>, the one-shot
/// <c>acquire</c> (with <c>--release</c>, ADR-claims-009, and the <c>--lease</c> write, D13; with <c>--wait</c>, D4, D12 and D13, and with <c>--release --wait</c> and <c>--follow-head</c>, issue 901), <c>release</c> (with <c>--keep-place --since</c>, ADR-claims-013, which starts its keeper through <see cref="ILandProcesses"/>), <c>refresh</c> (D11), <c>hold</c> (D13, the beater of a lease, with <c>--detach</c> its start), <c>keep</c> (ADR-claims-013, the keeper of a return registration), <c>forget</c> (the return registrations and free times of one pull request) and the usage checks of <c>acquire</c> that need no forge; every action not built here is refused with a
/// land-shaped usage line. A <see cref="ForgeError"/> is the caller's to answer.</summary>
public sealed partial class ForgeLand(Forge forge, ILandClock clock, ILandProcesses? processes = null)
{

    /// <summary>The lock ref of a branch: <c>refs/agent-locks/land/&lt;branch&gt;</c>.</summary>
    public const string LockPrefix = "refs/agent-locks/land/";

    /// <summary>The largest <c>hold --seconds</c> (the Python's <c>HOLD_MAX</c>).</summary>
    public const int HoldMax = 3000;

    /// <summary>What <c>land keep --seconds</c> defaults to (the Python's <c>HOLD_BOUND</c>).</summary>
    public const int HoldBound = 2400;

    /// <summary>How many times an acquire creates a free lock before it gives up (the Python's <c>CREATE_ROUNDS</c>).</summary>
    public const int CreateRounds = 3;

    /// <summary>How many times a swap's read-back is repeated while it shows the old sha (<c>READBACK_RETRIES</c>).</summary>
    public const int ReadbackRetries = 3;

    /// <summary>The wait between two read-backs (<c>READBACK_DELAY</c>, one second).</summary>
    public static readonly TimeSpan ReadbackDelay = TimeSpan.FromSeconds(1);

    /// <summary>How often a wait polls (the Python's <c>POLL</c>).</summary>
    public static readonly TimeSpan Poll = TimeSpan.FromSeconds(120);

    public static string LockRef(string branch) => LockPrefix + branch;

    public async Task<LandOutcome> RunAsync(LandRequest request, CancellationToken cancellationToken, LandAttempts? attempts = null)
    {
        cancellationToken.ThrowIfCancellationRequested();
        if (request.Action == "acquire")
        {
            if (request.FollowHead && !(request.Release && request.Wait))
            {
                return Usage(request, "--follow-head needs --release and --wait");
            }

            if (request.Lease && request.Release)
            {
                return Usage(request, "--lease cannot be used with --release");
            }

            if (request.Bound is not null && !request.Wait)
            {
                return Usage(request, "--bound needs --wait");
            }

            if (request.Tries is not null && request.Wait)
            {
                return Usage(request, "--tries cannot be used with --wait");
            }
        }

        if (request.Action == "forget")
        {
            return await ForgetAsync(request, cancellationToken);
        }

        if (request.Action == "status")
        {
            return await StatusAsync(request, cancellationToken);
        }

        if (request.Action == "acquire" && !request.Wait)
        {
            return await AcquireAsync(request, attempts, cancellationToken);
        }

        if (request.Action == "acquire" && request.Wait)
        {
            return await WaitAsync(request, cancellationToken);
        }

        if (request.Action == "release")
        {
            return await ReleaseAsync(request, attempts, cancellationToken);
        }

        if (request.Action == "refresh")
        {
            return await RefreshAsync(request, cancellationToken);
        }

        if (request.Action == "hold")
        {
            return request.Detach ? await DetachAsync(request, cancellationToken) : await HoldAsync(request, cancellationToken);
        }

        if (request.Action == "keep")
        {
            return await KeepAsync(request, cancellationToken);
        }

        return Usage(request, $"forge-claim land {request.Action} is not available here");
    }

    /// <summary>What holds the lock: free, held_by an open pull request (or one nobody is found for) or stale (closed). It
    /// reads the lock ref and the pull requests and writes nothing.</summary>
    private async Task<LandOutcome> StatusAsync(LandRequest request, CancellationToken cancellationToken)
    {
        var lockSha = await ForgeMarkers.ReadRefAsync(forge, request.Repo, LockRef(request.Branch), cancellationToken);
        if (lockSha is null)
        {
            return new(new LandResult(request.Action, request.Repo, request.Branch, request.Sha, "free"), ForgeClaimExit.Ok);
        }

        var (kind, pr) = Classify(lockSha, await OnBranchAsync(request.Repo, lockSha, request.Branch, cancellationToken), []);
        var by = await HolderAsync(request.Repo, pr, cancellationToken);
        return new(
            new LandResult(request.Action, request.Repo, request.Branch, request.Sha, kind == "closed" ? "stale" : "held_by", lockSha, pr, by),
            ForgeClaimExit.Ok);
    }

    private static LandOutcome Usage(LandRequest request, string detail) =>
        new(
            new LandResult(
                request.Action,
                request.Repo,
                request.Branch,
                request.Sha,
                "error",
                Extras: new Dictionary<string, object?> { ["error"] = "usage", ["detail"] = detail }),
            ForgeClaimExit.Usage);
}
