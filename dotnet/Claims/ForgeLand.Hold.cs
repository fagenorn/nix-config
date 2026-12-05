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

        var pid = (processes ?? throw new ProcessNotStarted("forge-claim: no land processes to start a beater")).StartBeater(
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
    /// <c>not_held</c> (exit 3), which stops the beater; no trusted lease at the sha is <c>unleased</c> and nothing is written.</summary>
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

            var (since, beat) = await WriteLeaseAsync(
                request.Repo, request.Branch, Node, prior.Pr, request.Sha, prior.Since, [.. mine.Where(lease => lease.Pr == prior.Pr)], now, null, cancellationToken);
            // A release that ran between the read above and the write has deleted the lock and the lease it saw: the beat just written
            // is a lease no lock backs, which would lapse on its own only after LeaseLapse, so it is taken back, as `LeaseAsync` does.
            var written = new Waiter(since, prior.Pr, beat, string.Create(CultureInfo.InvariantCulture, $"{LeasePrefixOf(request.Branch)}{since}-{prior.Pr}-{beat}"), request.Sha);
            var movedTo = await ForgeMarkers.ReadRefAsync(forge, request.Repo, LockRef(request.Branch), cancellationToken);
            if (movedTo != request.Sha)
            {
                if ((await DropLeasesAsync(request.Repo, Node, [written], cancellationToken)).Count > 0)
                {
                    await DropLeasesAsync(request.Repo, Node, [written], cancellationToken);
                }

                return await NotHeldAsync(request, movedTo, cancellationToken);
            }

            var left = (double)request.Seconds - (clock.Now - start);
            if (left <= 0)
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

            await clock.SleepAsync(TimeSpan.FromSeconds(Math.Min(LeaseBeat, left)), cancellationToken);
        }
    }
}
