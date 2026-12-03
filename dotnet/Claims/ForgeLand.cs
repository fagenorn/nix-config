namespace AgentTools.Claims;

/// <summary>What one land action answered: the result and the exit code the command prints it with.</summary>
public sealed record LandOutcome(LandResult Result, int Exit);

/// <summary>The cross-host land lock of <c>agent_tools.claims.forge_land_lock</c>. This skeleton answers the two usage
/// checks of <c>acquire</c> that need no forge; every action not built here is refused with a land-shaped usage line.</summary>
public sealed class ForgeLand
{
    /// <summary>The largest <c>hold --seconds</c> (the Python's <c>HOLD_MAX</c>).</summary>
    public const int HoldMax = 3000;

    /// <summary>What <c>land keep --seconds</c> defaults to (the Python's <c>HOLD_BOUND</c>).</summary>
    public const int HoldBound = 2400;

    public Task<LandOutcome> RunAsync(LandRequest request, CancellationToken cancellationToken)
    {
        cancellationToken.ThrowIfCancellationRequested();
        if (request.Action == "acquire")
        {
            if (request.FollowHead && !(request.Release && request.Wait))
            {
                return Task.FromResult(Usage(request, "--follow-head needs --release and --wait"));
            }

            if (request.Lease && request.Release)
            {
                return Task.FromResult(Usage(request, "--lease cannot be used with --release"));
            }
        }

        var what = request.Action == "acquire" && request.Wait ? "forge-claim land acquire --wait" : $"forge-claim land {request.Action}";
        return Task.FromResult(Usage(request, $"{what} is not available here"));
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
