using global::System.Numerics;
using AgentTools.System;

namespace AgentTools.Claims;

public sealed partial class ForgeLand
{
    /// <summary>How long a lock may stay at one oid, unrefreshed, before a waiter takes it over as idle (the Python's <c>IDLE_AFTER</c>), in seconds.</summary>
    public const double IdleAfter = 2700;

    /// <summary>How long a wait lasts before it answers <c>land-contended</c> (<c>BOUND</c>), in seconds.</summary>
    public const double Bound = 3000;

    /// <summary>How many polls in a row may fail before the wait raises the failure (<c>FAILED_POLLS</c>, D8).</summary>
    public const int FailedPolls = 3;

    /// <summary><c>acquire --wait</c> (D4, D8): polls <see cref="AcquireOnceAsync"/> until it succeeds, the bound passes or polls
    /// keep failing. It runs once, never retried whole.</summary>
    private Task<LandOutcome> WaitAsync(LandRequest request, CancellationToken cancellationToken) =>
        new LandWait(this, forge, clock, request).RunAsync(cancellationToken);

    /// <summary>One wait and what it remembers between its polls: the idle watch and the beat it reads (D4, D11), the failed
    /// polls in a row (D8), the last attempt that found a holder and the pull requests it held the lock (D7).</summary>
    private sealed class LandWait(ForgeLand land, Forge forge, ILandClock clock, LandRequest request)
    {
        private readonly SortedSet<BigInteger> waitedOn = [];
        private readonly string beatRef = BeatRef(request.Branch);
        private bool watching;
        private string? watched;
        private double watchedAt;
        private bool beatRead;
        private string? beat;
        private AcquireOutcome? last;
        private string? cachedNode;

        public async Task<LandOutcome> RunAsync(CancellationToken cancellationToken)
        {
            var start = clock.Now;
            var failures = 0;
            while (true)
            {
                AcquireOutcome? outcome = null;
                try
                {
                    var mine = await land.EligibleAsync(request, cancellationToken);
                    if (mine.Count == 0)
                    {
                        return NoOpenPr();
                    }

                    var sha = mine[0].HeadSha;
                    mine = [.. mine.Where(pull => pull.HeadSha == sha)];
                    outcome = await land.AcquireOnceAsync(request.Repo, request.Branch, sha, mine, Node, null, cancellationToken, Seen, IdleAsync);
                }
                catch (ForgeError error)
                {
                    failures++;
                    if (error.Code is not ("gh_failed" or "gh_timeout") || failures >= FailedPolls)
                    {
                        throw;
                    }
                }

                if (outcome is not null)
                {
                    failures = 0;
                    if (outcome.Verdict is "acquired" or "already_held" or "moved")
                    {
                        return Result(outcome.Verdict, outcome, start, ForgeClaimExit.Ok);
                    }

                    if (outcome.LockSha is not null)
                    {
                        last = outcome;
                    }

                    if (outcome.Pr is { } holder)
                    {
                        waitedOn.Add(holder);
                    }
                }

                if (clock.Now - start >= Bound)
                {
                    return await ContendedAsync(start, cancellationToken);
                }

                // A deadline that passed since the check above leaves nothing to sleep, and no poll starts after it: the poll at
                // exactly the bound is the last one.
                var until = Math.Min(clock.Now + Poll.TotalSeconds, start + Bound);
                await clock.SleepAsync(TimeSpan.FromSeconds(Math.Max(0, Math.Min(Poll.TotalSeconds, until - clock.Now))), cancellationToken);
                if (clock.Now - start > Bound)
                {
                    return await ContendedAsync(start, cancellationToken);
                }
            }
        }

        private async Task<string> Node(CancellationToken cancellationToken) =>
            cachedNode ??= await ForgeMarkers.RepoNodeIdAsync(forge, request.Repo, cancellationToken);

        // The watch restarts whenever the lock is seen at an oid other than the last one seen, absent included.
        private void Seen(string? oid)
        {
            if (!watching || watched != oid)
            {
                (watching, watched, watchedAt) = (true, oid, clock.Now);
            }
        }

        // D4, D11: a held lock is idle once it stayed at one oid for IDLE_AFTER, and a beat that changed since the last read
        // (the holder refreshed its lock) restarts the watch.
        private async Task<bool> IdleAsync(string lockSha, CancellationToken cancellationToken)
        {
            Seen(lockSha);
            var now = await ForgeMarkers.ReadRefAsync(forge, request.Repo, beatRef, cancellationToken);
            if (beatRead && beat != now)
            {
                watchedAt = clock.Now;
            }

            (beatRead, beat) = (true, now);
            return clock.Now - watchedAt >= IdleAfter;
        }

        private LandOutcome Result(string verdict, AcquireOutcome outcome, double start, int exit) =>
            new(
                new LandResult(
                    request.Action,
                    request.Repo,
                    request.Branch,
                    request.Sha,
                    verdict,
                    outcome.LockSha,
                    outcome.Pr,
                    TookOver: outcome.TookOver,
                    WaitedS: (int)(clock.Now - start),
                    Extras: Extras(withSince: true)),
                exit);

        private async Task<LandOutcome> ContendedAsync(double start, CancellationToken cancellationToken)
        {
            var by = last is null ? null : await land.HolderAsync(request.Repo, last.Pr, cancellationToken);
            return new(
                new LandResult(
                    request.Action,
                    request.Repo,
                    request.Branch,
                    request.Sha,
                    "land-contended",
                    last?.LockSha,
                    last?.Pr,
                    by,
                    WaitedS: (int)(clock.Now - start),
                    Extras: Extras(withSince: false)),
                ForgeClaimExit.Contended);
        }

        // The wait's own keys: no queue yet, so no place in line (position null, ahead empty, since null).
        private Dictionary<string, object?> Extras(bool withSince)
        {
            var extras = new Dictionary<string, object?>
            {
                ["waited_on"] = waitedOn.Select(number => (object?)number).ToList(),
                ["position"] = null,
                ["ahead"] = new List<object?>(),
            };
            if (withSince)
            {
                extras["since"] = null;
            }

            return extras;
        }

        private LandOutcome NoOpenPr() =>
            new(
                new LandResult(
                    request.Action,
                    request.Repo,
                    request.Branch,
                    request.Sha,
                    "error",
                    Extras: new Dictionary<string, object?>
                    {
                        ["error"] = "no_open_pr",
                        ["detail"] = $"no open pull request on {request.Branch} has head {request.Sha}",
                    }),
                ForgeClaimExit.Usage);
    }
}
