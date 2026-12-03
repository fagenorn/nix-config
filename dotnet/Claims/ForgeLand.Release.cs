using AgentTools.System;

namespace AgentTools.Claims;

public sealed partial class ForgeLand
{
    /// <summary><c>release</c> (D1): deletes the lock by compare-and-swap at <c>--sha</c>, sent with no read before it, then reads
    /// the lock back and answers by what it finds. The leases at the released sha go with the lock, and a drop that fails is
    /// ignored. A lock gone, or one another caller took after a swap the forge reported applied, is <c>released</c>; one still at
    /// <c>--sha</c> raises the swap's own code (not transient when the swap reported success); one at another sha is
    /// <c>not_held</c> (exit 3). A retry carries nothing: it sends the delete again and classifies by the re-read.</summary>
    private async Task<LandOutcome> ReleaseAsync(LandRequest request, CancellationToken cancellationToken)
    {
        var reference = LockRef(request.Branch);
        var node = await ForgeMarkers.RepoNodeIdAsync(forge, request.Repo, cancellationToken);
        var failure = await ForgeMarkers.CasRefAsync(forge, request.Repo, node, reference, request.Sha, ForgeMarkers.ZeroOid, cancellationToken);
        var after = await ForgeMarkers.ReadRefAsync(forge, request.Repo, reference, cancellationToken);
        try
        {
            var leases = (await ReadLeasesAsync(request.Repo, request.Branch, cancellationToken)).Where(lease => lease.Oid == request.Sha);
            await DropLeasesAsync(request.Repo, _ => Task.FromResult(node), leases, cancellationToken);
        }
        catch (ForgeError)
        {
        }

        if (after == request.Sha)
        {
            throw new ForgeError(
                failure?.Code ?? "gh_failed",
                "compare-and-swap delete left the lock at the caller's sha",
                failure is { Transient: true });
        }

        if (after is null || failure is null)
        {
            return new(new LandResult(request.Action, request.Repo, request.Branch, request.Sha, "released"), ForgeClaimExit.Ok);
        }

        var pr = await PrOfAsync(request.Repo, request.Branch, after, cancellationToken);
        var by = await HolderAsync(request.Repo, pr, cancellationToken);
        return new(new LandResult(request.Action, request.Repo, request.Branch, request.Sha, "not_held", after, pr, by), ForgeClaimExit.Contended);
    }
}
