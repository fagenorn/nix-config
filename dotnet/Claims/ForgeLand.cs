using AgentTools.System;

namespace AgentTools.Claims;

/// <summary>What one land action answered: the result and the exit code the command prints it with.</summary>
public sealed record LandOutcome(LandResult Result, int Exit);

/// <summary>The cross-host land lock of <c>agent_tools.claims.forge_land_lock</c>. It answers <c>status</c> and the two usage
/// checks of <c>acquire</c> that need no forge; every action not built here is refused with a land-shaped usage line. A
/// <see cref="ForgeError"/> is the caller's to answer.</summary>
public sealed partial class ForgeLand(Forge forge)
{
    /// <summary>The lock ref of a branch: <c>refs/agent-locks/land/&lt;branch&gt;</c>.</summary>
    public const string LockPrefix = "refs/agent-locks/land/";

    /// <summary>The largest <c>hold --seconds</c> (the Python's <c>HOLD_MAX</c>).</summary>
    public const int HoldMax = 3000;

    /// <summary>What <c>land keep --seconds</c> defaults to (the Python's <c>HOLD_BOUND</c>).</summary>
    public const int HoldBound = 2400;

    public static string LockRef(string branch) => LockPrefix + branch;

    public async Task<LandOutcome> RunAsync(LandRequest request, CancellationToken cancellationToken)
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
        }

        if (request.Action == "status")
        {
            return await StatusAsync(request, cancellationToken);
        }

        var what = request.Action == "acquire" && request.Wait ? "forge-claim land acquire --wait" : $"forge-claim land {request.Action}";
        return Usage(request, $"{what} is not available here");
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
