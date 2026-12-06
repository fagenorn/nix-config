using global::System.Globalization;
using global::System.Numerics;
using AgentTools.System;

namespace AgentTools.Claims;

public sealed partial class ForgeLand
{
    /// <summary>How often a hold rewrites its lease's beat, in seconds (the Python's <c>LEASE_BEAT</c>).</summary>
    public const int LeaseBeat = 60;

    /// <summary>D13 <c>hold --detach</c> (the Python's <c>_detach</c>): beats once, as a <c>hold --seconds 0</c>. A lock not at <c>--sha</c>
    /// (<c>not_held</c>, exit 3) or no lease (<c>unleased</c>) is answered as it is and no beater starts; otherwise one
    /// <c>land hold --seconds N</c> beater starts (N is <c>--seconds</c>, else <see cref="HoldMax"/>) and the answer is <c>beating</c>.
    /// A start that fails throws out of the action, as the Python's uncaught <c>OSError</c> does: no <c>beating</c> is answered.</summary>
    private async Task<LandOutcome> DetachAsync(LandRequest request, CancellationToken cancellationToken)
    {
        var seconds = request.Seconds == 0 ? HoldMax : request.Seconds;
        var once = await HoldAsync(request with { Seconds = 0, Detach = false }, cancellationToken);
        if (once.Exit != ForgeClaimExit.Ok || once.Result.Verdict != "held")
        {
            return once;
        }

        var pid = await (processes ?? throw new ProcessNotStarted("forge-claim: no land processes to start a beater")).StartBeaterAsync(
        [
            "land", "hold", "--repo", request.Repo, "--branch", request.Branch, "--sha", request.Sha,
            "--seconds", seconds.ToString(CultureInfo.InvariantCulture),
        ], cancellationToken);
        return new(
            new LandResult(
                request.Action,
                request.Repo,
                request.Branch,
                request.Sha,
                "beating",
                once.Result.LockSha,
                once.Result.Pr,
                Extras: new Dictionary<string, object?>
                {
                    ["lease"] = once.Result.Extras!["lease"],
                    ["seconds"] = seconds,
                    ["pid"] = pid,
                }),
            ForgeClaimExit.Ok);
    }

    private async Task<LandOutcome> NotHeldAsync(LandRequest request, string? lockSha, CancellationToken cancellationToken)
    {
        var pr = await PrOfAsync(request.Repo, request.Branch, lockSha, cancellationToken);
        var by = await HolderAsync(request.Repo, pr, cancellationToken);
        return new(new LandResult(request.Action, request.Repo, request.Branch, request.Sha, "not_held", lockSha, pr, by), ForgeClaimExit.Contended);
    }

    /// <summary>Whether the <c>--owner</c> of a beater or keeper is gone. No process has a pid outside the range of an int, so such an
    /// owner is gone without ps being asked; a request with no owner, or no land processes (replay), has none gone.</summary>
    private async Task<bool> OwnerGoneAsync(LandRequest request, CancellationToken cancellationToken) =>
        request.Owner is { } owner
        && processes is not null
        && (owner < int.MinValue || owner > int.MaxValue || !await processes.OwnerAliveAsync((int)owner, request.OwnerStart, cancellationToken));

    /// <summary>D13: keeps the lease of the lock at <c>--sha</c> beating for <c>--seconds</c> (the Python's <c>_hold</c>). Before each
    /// read an owner that is gone ends the hold as <c>abandoned</c>, so a dead lander's lease lapses; a lock not at <c>--sha</c> is
    /// <c>not_held</c> (exit 3), which stops the beater; no trusted lease at the sha is <c>unleased</c> and nothing is written. After each
    /// lease write, even one that raised a <see cref="ForgeError"/>, the lock is read again: one that is no longer at <c>--sha</c> (a
    /// <c>release</c> ran between the first read and the write) has the leases at <c>--sha</c> deleted, a deletion that did not stick
    /// is tried once more, and the answer is <c>not_held</c> with the sha just read; a lease that still stands is a <c>gh_failed</c>
    /// error that names its ref. A lock still at <c>--sha</c> leaves the write's own error, if it raised one, to be thrown.</summary>
    private async Task<LandOutcome> HoldAsync(LandRequest request, CancellationToken cancellationToken)
    {
        var cached = new List<string>();
        async Task<string> Node(CancellationToken token)
        {
            if (cached.Count == 0)
            {
                cached.Add(await ForgeMarkers.RepoNodeIdAsync(forge, request.Repo, token));
            }

            return cached[0];
        }

        var start = clock.Now;
        while (true)
        {
            if (await OwnerGoneAsync(request, cancellationToken))
            {
                return new(new LandResult(request.Action, request.Repo, request.Branch, request.Sha, "abandoned", LockSha: request.Sha), ForgeClaimExit.Ok);
            }

            var lockSha = await ForgeMarkers.ReadRefAsync(forge, request.Repo, LockRef(request.Branch), cancellationToken);
            if (lockSha != request.Sha)
            {
                return await NotHeldAsync(request, lockSha, cancellationToken);
            }

            var now = new BigInteger((await forge.ServerNowAsync(cancellationToken)).ToUnixTimeSeconds());
            var mine = Trusted((await ReadLeasesAsync(request.Repo, request.Branch, cancellationToken)).Where(lease => lease.Oid == request.Sha), now);
            if (Effective(mine) is not { } prior)
            {
                return new(new LandResult(request.Action, request.Repo, request.Branch, request.Sha, "unleased", LockSha: lockSha), ForgeClaimExit.Ok);
            }

            BigInteger since = default, beat = default;
            ForgeError? refused = null;
            try
            {
                (since, beat) = await WriteLeaseAsync(
                    request.Repo, request.Branch, Node, prior.Pr, request.Sha, prior.Since, [.. mine.Where(lease => lease.Pr == prior.Pr)], now, null, cancellationToken);
            }
            catch (ForgeError error)
            {
                refused = error;
            }

            lockSha = await ForgeMarkers.ReadRefAsync(forge, request.Repo, LockRef(request.Branch), cancellationToken);
            if (lockSha != request.Sha) // a release took the lock after the read above, so the lease just written is deleted again
            {
                var stray = (await ReadLeasesAsync(request.Repo, request.Branch, cancellationToken)).Where(lease => lease.Oid == request.Sha).ToList();
                var left = await DropLeasesAsync(request.Repo, Node, stray, cancellationToken);
                if (left.Count > 0)
                {
                    left = await DropLeasesAsync(request.Repo, Node, left, cancellationToken);
                }

                return left.Count > 0 ? throw new ForgeError("gh_failed", $"{left[0].Ref} was not deleted") : await NotHeldAsync(request, lockSha, cancellationToken);
            }

            if (refused is not null)
            {
                throw refused;
            }

            var remaining = (double)request.Seconds - (clock.Now - start);
            if (remaining <= 0)
            {
                var heldS = new BigInteger((await forge.ServerNowAsync(cancellationToken)).ToUnixTimeSeconds()) - since;
                return new(
                    new LandResult(
                        request.Action,
                        request.Repo,
                        request.Branch,
                        request.Sha,
                        "held",
                        lockSha,
                        prior.Pr,
                        Extras: new Dictionary<string, object?>
                        {
                            ["lease"] = new Dictionary<string, object?> { ["since"] = since, ["beat"] = beat },
                            ["held_s"] = heldS,
                        }),
                    ForgeClaimExit.Ok);
            }

            await clock.SleepAsync(TimeSpan.FromSeconds(Math.Min(LeaseBeat, remaining)), cancellationToken);
        }
    }
}
