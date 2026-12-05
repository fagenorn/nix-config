using global::System.Numerics;
using AgentTools.System;

namespace AgentTools.Claims;

public sealed partial class ForgeLand
{
    /// <summary>ADR-claims-013 <c>keep</c> (the Python's <c>_keep</c>): rewrites the beat of the return registration of <c>--pr</c> every
    /// <see cref="LeaseBeat"/> seconds for <c>--seconds</c>, until it or its free time is gone, or its owner is: a beat written after
    /// <c>land forget</c> took the free time is deleted again, and a deletion that does not stick is a <c>gh_failed</c> forge error.</summary>
    private async Task<LandOutcome> KeepAsync(LandRequest request, CancellationToken cancellationToken)
    {
        var pr = request.Pr!.Value;
        var prefix = ReturnPrefixOf(request.Branch);
        var cached = new List<string>();
        async Task<string> Node(CancellationToken token)
        {
            if (cached.Count == 0)
            {
                cached.Add(await ForgeMarkers.RepoNodeIdAsync(forge, request.Repo, token));
            }

            return cached[0];
        }

        LandOutcome Answer(string verdict, BigInteger? since = null) =>
            new(
                new LandResult(
                    request.Action,
                    request.Repo,
                    request.Branch,
                    request.Sha,
                    verdict,
                    Pr: pr,
                    Extras: since is { } kept ? new Dictionary<string, object?> { ["since"] = kept } : null),
                ForgeClaimExit.Ok);

        var start = clock.Now;
        while (true)
        {
            if (request.Owner is { } owner
                && processes is not null
                && !await processes.OwnerAliveAsync((int)owner, request.OwnerStart, cancellationToken))
            {
                return Answer("abandoned");
            }

            var now = new BigInteger((await forge.ServerNowAsync(cancellationToken)).ToUnixTimeSeconds());
            var (registrations, freed) = await ReadReturnsAsync(request.Repo, request.Branch, cancellationToken);
            var mine = Trusted(registrations.Where(lease => lease.Pr == pr && lease.Oid == request.Sha), now);
            if (mine.Count == 0 || !freed.Any(time => time.Pr == pr))
            {
                return Answer("ended");
            }

            var prior = Effective(mine)!;
            await WriteLeaseAsync(request.Repo, request.Branch, Node, pr, request.Sha, prior.Since, mine, now, prefix, cancellationToken);
            (registrations, freed) = await ReadReturnsAsync(request.Repo, request.Branch, cancellationToken);
            if (!freed.Any(time => time.Pr == pr)) // `land forget` took the free time after the read above
            {
                var left = await DropLeasesAsync(request.Repo, Node, registrations.Where(lease => lease.Pr == pr), cancellationToken);
                return left.Count > 0 ? throw new ForgeError("gh_failed", $"{left[0].Ref} was not deleted") : Answer("ended");
            }

            var remaining = (double)request.Seconds - (clock.Now - start);
            if (remaining <= 0)
            {
                return Answer("kept", prior.Since);
            }

            await clock.SleepAsync(TimeSpan.FromSeconds(Math.Min(LeaseBeat, remaining)), cancellationToken);
        }
    }
}
