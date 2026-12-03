using AgentTools.System;

namespace AgentTools.Claims;

public sealed partial class ForgeLand
{
    /// <summary><c>release</c> (D1): deletes the lock by compare-and-swap at <c>--sha</c>, sent with no read before it, then reads
    /// the lock back and answers by what it finds. The leases at the released sha go with the lock, and a drop that fails is
    /// ignored. A lock gone, or one another caller took after a swap the forge reported applied, is <c>released</c>; one still at
    /// <c>--sha</c> raises the swap's own code (not transient when the swap reported success); one at another sha is
    /// <c>not_held</c> (exit 3). With <c>--keep-place --since</c> the place is kept before the delete (ADR-claims-013), forgotten when
    /// the delete left the lock, and the answer adds <c>place</c> and the keeper's <c>pid</c>. A retry carries nothing: it sends the delete again and classifies by the re-read.</summary>
    private async Task<LandOutcome> ReleaseAsync(LandRequest request, CancellationToken cancellationToken)
    {
        var keeping = request.KeepPlace;
        if (keeping != (request.Since is not null))
        {
            return Usage(request, "--keep-place and --since go together");
        }

        var reference = LockRef(request.Branch);
        var node = await ForgeMarkers.RepoNodeIdAsync(forge, request.Repo, cancellationToken);
        var (place, wrote) = keeping ? await KeepPlaceAsync(request, node, cancellationToken) : (null, false);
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
            if (wrote && place is not null)
            {
                await ForgetPlaceAsync(request, node, place.Pr, cancellationToken);
            }

            throw new ForgeError(
                failure?.Code ?? "gh_failed",
                "compare-and-swap delete left the lock at the caller's sha",
                failure is { Transient: true });
        }

        if (after is null || failure is null)
        {
            Dictionary<string, object?>? extras = keeping
                ? new()
                {
                    ["place"] = place is null ? null : new Dictionary<string, object?> { ["since"] = place.Since, ["pr"] = place.Pr },
                    ["pid"] = wrote && place is not null ? StartKeeper(request, place) : null,
                }
                : null;
            return new(new LandResult(request.Action, request.Repo, request.Branch, request.Sha, "released", Extras: extras), ForgeClaimExit.Ok);
        }

        var pr = await PrOfAsync(request.Repo, request.Branch, after, cancellationToken);
        var by = await HolderAsync(request.Repo, pr, cancellationToken);
        return new(new LandResult(request.Action, request.Repo, request.Branch, request.Sha, "not_held", after, pr, by), ForgeClaimExit.Contended);
    }
}
