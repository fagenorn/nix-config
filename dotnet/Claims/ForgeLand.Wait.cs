using global::System.Numerics;
using global::System.Runtime.CompilerServices;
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

    /// <summary>How often the first in line reads the lock ref between two polls (<c>FAST_POLL</c>, D12).</summary>
    public static readonly TimeSpan FastPoll = TimeSpan.FromSeconds(20);

    /// <summary>How long a lock watched free is left to the waiter ahead before one that is not first tries it (<c>FREE_GRACE</c>, D12), in seconds.</summary>
    public const double FreeGrace = 60;

    /// <summary>The same for a lock seen closed (<c>CLOSED_GRACE</c>, a poll and a margin: the first in line sees it in a whole poll), in seconds.</summary>
    public const double ClosedGrace = 120 + 30;

    /// <summary><c>acquire --wait</c> (D4, D8): polls <see cref="AcquireOnceAsync"/> until it succeeds, the bound passes or polls
    /// keep failing. It runs once, never retried whole.</summary>
    private Task<LandOutcome> WaitAsync(LandRequest request, CancellationToken cancellationToken) =>
        new LandWait(this, forge, clock, request).RunAsync(cancellationToken);

    /// <summary>One wait and what it remembers between its polls: the idle watch and the beat it reads (D4, D11), the failed
    /// polls in a row (D8), the last attempt that found a holder and the pull requests it held the lock (D7), and the waiters'
    /// queue (D12) with the one read it makes a poll.</summary>
    private sealed class LandWait
    {
        private readonly ForgeLand land;
        private readonly Forge forge;
        private readonly ILandClock clock;
        private readonly LandRequest request;
        private readonly LandQueue queue;
        private readonly SortedSet<BigInteger> waitedOn = [];
        private readonly HashSet<BigInteger> noticed = []; // issue 1204: holders seen closed by a short read, which polled once for each
        private readonly string beatRef;
        private readonly StrongBox<string?> defaultBranch = new(); // D6: the default branch, read once a wait
        private bool watching;
        private string? watched;
        private double watchedAt;
        private bool beatRead;
        private string? beat;
        private AcquireOutcome? last;
        private string? cachedNode;
        private BigInteger pollPr;
        private string pollSha = "";
        private bool queueRead; // the poll's one read of the queue
        private double graceLeft; // seconds a poll held back by the queue has left of its grace; 0 for none
        private string? closedLock; // a lock seen closed with a waiter ahead
        private double closedAt;
        private IReadOnlyList<Waiter>? leases; // D13: the poll's one read of the leases; null when unread or failed
        private bool leasesRead;
        private IReadOnlyList<Waiter> taken = []; // the leases of the holder whose lapsed or bound lock was taken

        // The hidden `--bound` replaces the bound of the wait.
        private double Bound => request.Bound is { } seconds ? (double)seconds : ForgeLand.Bound;

        public LandWait(ForgeLand land, Forge forge, ILandClock clock, LandRequest request)
        {
            (this.land, this.forge, this.clock, this.request) = (land, forge, clock, request);
            beatRef = BeatRef(request.Branch);
            queue = new LandQueue(land, forge, clock, request.Repo, request.Branch, Node);
        }

        // D13: `--lease` writes the caller's lease after the wait has ended and left the queue, as the Python does.
        public async Task<LandOutcome> RunAsync(CancellationToken cancellationToken)
        {
            var won = await LoopAsync(cancellationToken);
            if (won.Exit != ForgeClaimExit.Ok || !request.Lease)
            {
                return won;
            }

            var lease = await land.LeaseAsync(request, Node, won.Result.Verdict, won.Result.LockSha!, won.Result.Pr!.Value, cancellationToken);
            return won with { Result = won.Result with { Extras = new Dictionary<string, object?>(won.Result.Extras!) { ["lease"] = lease } } };
        }

        private async Task<LandOutcome> LoopAsync(CancellationToken cancellationToken)
        {
            var keep = false; // D12: a land-contended answer leaves the registration to the next wait
            try
            {
                var start = clock.Now;
                var failures = 0;
                var first = false;
                while (true)
                {
                    var led = first;
                    first = false;
                    (queueRead, graceLeft) = (false, 0);
                    (leasesRead, leases) = (false, null);
                    AcquireOutcome? outcome = null;
                    try
                    {
                        var mine = await land.EligibleAsync(request, cancellationToken, defaultBranch);
                        if (mine.Count == 0)
                        {
                            return NoOpenPr();
                        }

                        var sha = mine[0].HeadSha;
                        mine = [.. mine.Where(pull => pull.HeadSha == sha)];
                        (pollPr, pollSha) = (mine.Min(pull => pull.Number), sha);
                        outcome = await land.AcquireOnceAsync(request.Repo, request.Branch, sha, mine, Node, null, cancellationToken, Seen, IdleAsync, BehindAsync, OverdueAsync, LiveAsync);
                        if (outcome is { Verdict: "held_by" } && outcome.LockSha == request.Sha && request.Sha != sha
                            && !await HeadedByAnotherAsync(mine.Select(pull => pull.Number).ToHashSet(), cancellationToken))
                        {
                            // D5: the release's own lock at the head it started from; release it, try again. D12: unqueued,
                            // so the lock just given up is not left free behind a waiter.
                            var failure = await ForgeMarkers.CasRefAsync(forge, request.Repo, await Node(cancellationToken), LockRef(request.Branch), request.Sha, ForgeMarkers.ZeroOid, cancellationToken);
                            outcome = await land.AcquireOnceAsync(request.Repo, request.Branch, sha, mine, Node, null, cancellationToken, Seen, IdleAsync, live: LiveAsync);
                            if (failure is not null && outcome.Verdict == "held_by" && outcome.LockSha == request.Sha)
                            {
                                throw new ForgeError(failure.Code, "compare-and-swap delete not applied and the lock is unchanged", failure.Transient);
                            }
                        }
                    }
                    catch (ForgeError error)
                    {
                        failures++;
                        outcome = null; // a poll that failed is not one that read the lock, whatever its first attempt saw
                        if (error.Code is not ("gh_failed" or "gh_timeout") || failures >= FailedPolls)
                        {
                            throw;
                        }

                        first = led && failures == 1; // issue 1018: one fast retry, then the 120-second rate (D8)
                    }

                    if (outcome is not null)
                    {
                        failures = 0;
                        if (outcome.Verdict is "acquired" or "already_held" or "moved")
                        {
                            if (outcome.TookOver is "lapsed" or "bound")
                            {
                                await land.DropLeasesAsync(request.Repo, Node, taken, cancellationToken);
                            }

                            try
                            {
                                await queue.GiveUpReturnAsync(cancellationToken);
                            }
                            catch (ForgeError)
                            {
                                // ADR-claims-013: it lapses by itself
                            }

                            return Result(outcome.Verdict, outcome, start, ForgeClaimExit.Ok);
                        }

                        await ConsultAsync(cancellationToken);
                        try
                        {
                            if (queue.Position is not null)
                            {
                                await queue.StayAsync(cancellationToken);
                            }
                        }
                        catch (ForgeError)
                        {
                            // D12: unregistered or unrefreshed, the wait goes on
                        }

                        first = queue.Position == 1;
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
                        keep = true;
                        return await ContendedAsync(start, cancellationToken);
                    }

                    var until = Math.Min(clock.Now + (graceLeft != 0 ? Math.Min(Poll.TotalSeconds, graceLeft) : Poll.TotalSeconds), start + Bound);
                    while (true)
                    {
                        // D12: the first in line reads the lock ref between two polls. A deadline that passed since the check above
                        // leaves nothing to sleep, and no poll starts after it: the poll at exactly the bound is the last one.
                        await clock.SleepAsync(TimeSpan.FromSeconds(Math.Max(0, Math.Min((first ? FastPoll : Poll).TotalSeconds, until - clock.Now))), cancellationToken);
                        if (!first || clock.Now >= until)
                        {
                            break;
                        }

                        try
                        {
                            var lockSha = await ForgeMarkers.ReadRefAsync(forge, request.Repo, LockRef(request.Branch), cancellationToken);
                            if (lockSha is null || lockSha != watched)
                            {
                                Seen(lockSha); // what the short read saw counts before the poll it calls: the holder may take the lock again first
                                break; // issue 1018: free is reason enough, also when the poll itself left it free
                            }

                            if (last is { LockSha: { } at, Pr: { } holder } && at == lockSha && !noticed.Contains(holder))
                            {
                                bool held;
                                try
                                {
                                    held = await ForgeMarkers.PullOpenAsync(forge, request.Repo, holder, cancellationToken);
                                }
                                catch (ForgeError)
                                {
                                    noticed.Add(holder); // issue 1204: a failed read is not asked again, and no poll
                                    continue;
                                }

                                if (!held)
                                {
                                    noticed.Add(holder); // issue 1204: a merge leaves the lock's oid as it was
                                    break;
                                }
                            }
                        }
                        catch (ForgeError)
                        {
                            if (failures > 0)
                            {
                                continue; // after a failed poll the polls keep their 120-second rate (D8)
                            }

                            break; // the poll that follows counts the failure
                        }
                    }

                    if (clock.Now - start > Bound)
                    {
                        keep = true;
                        return await ContendedAsync(start, cancellationToken);
                    }
                }
            }
            finally
            {
                if (!keep)
                {
                    await queue.LeaveAsync(cancellationToken);
                }
            }
        }

        // D12: the queue is read once a poll; a failed read leaves the poll unordered.
        private async Task ConsultAsync(CancellationToken cancellationToken)
        {
            if (queueRead)
            {
                return;
            }

            queueRead = true;
            try
            {
                await queue.LookAsync(pollPr, pollSha, cancellationToken);
            }
            catch (ForgeError)
            {
                queue.Lost();
            }
        }

        // D12: true while another waiter is first and the lock is still within its grace (nothing is written then).
        private async Task<bool> BehindAsync(string? lockSha, CancellationToken cancellationToken)
        {
            Seen(lockSha);
            await ConsultAsync(cancellationToken);
            if (queue.Ahead.Count == 0)
            {
                return false;
            }

            if (lockSha is null && queue.Returns.Count > 0)
            {
                graceLeft = (double)BigInteger.Max(1, queue.Returns.Values.Min()); // ADR-claims-013: no grace creates the lock a returning landing frees
                return true;
            }

            var (since, grace) = (watchedAt, FreeGrace);
            if (lockSha is not null)
            {
                if (closedLock != lockSha)
                {
                    (closedLock, closedAt) = (lockSha, clock.Now);
                }

                (since, grace) = (closedAt, ClosedGrace);
            }

            graceLeft = Math.Max(0, since + grace - clock.Now);
            return graceLeft > 0;
        }

        // D13: the leases of the branch, read once a poll so live and overdue agree; null when the read failed, which takes
        // nothing over in that poll.
        private async Task<IReadOnlyList<Waiter>?> ListedAsync(CancellationToken cancellationToken)
        {
            if (!leasesRead)
            {
                leasesRead = true;
                try
                {
                    leases = await land.ReadLeasesAsync(request.Repo, request.Branch, cancellationToken);
                }
                catch (ForgeError)
                {
                    leases = null;
                }
            }

            return leases;
        }

        // D13: lapsed or bound for a lock whose holder's lease ran out, asked only of the first in line by this poll's own queue
        // read; a read that fails takes nothing over.
        private async Task<string?> OverdueAsync(string lockSha, BigInteger? pr, CancellationToken cancellationToken)
        {
            await ConsultAsync(cancellationToken);
            if (queue.Position != 1 || pr is null || await ListedAsync(cancellationToken) is not { } listed)
            {
                return null;
            }

            if (LeaseAt(listed, lockSha, queue.Now) is not { } lease)
            {
                return null;
            }

            if (LeaseLate(lease, queue.Now) is { } late)
            {
                taken = [.. listed.Where(other => other.Oid == lockSha || other.Pr == lease.Pr)];
                return late;
            }

            var wake = (double)BigInteger.Max(1, BigInteger.Min(lease.Beat + LeaseLapse + 1, lease.Since + HoldBound) - queue.Now);
            graceLeft = graceLeft == 0 ? wake : Math.Min(graceLeft, wake);
            return null;
        }

        // D4, D13: true for a lock whose holder's lease at it still beats within its bound, which restarts the watch; a failed
        // read of the leases or of this poll's queue is true as well.
        private async Task<bool> LiveAsync(string lockSha, BigInteger? pr, CancellationToken cancellationToken)
        {
            if (pr is null)
            {
                return false;
            }

            if (await ListedAsync(cancellationToken) is not { } listed)
            {
                return true;
            }

            if (!listed.Any(lease => lease.Oid == lockSha))
            {
                return false;
            }

            await ConsultAsync(cancellationToken);
            if (queue.Position is null)
            {
                return true;
            }

            if (LeaseAt(listed, lockSha, queue.Now) is not { } lease || LeaseLate(lease, queue.Now) is not null)
            {
                return false;
            }

            watchedAt = clock.Now;
            return true;
        }

        // D5: an open pull request outside `mine` has its head at --sha, so it holds a lock there. Read as the eligibility
        // reads it: the commit lookup, then the open listing of the branch when the lookup lists no such head (issue 905).
        private async Task<bool> HeadedByAnotherAsync(ISet<BigInteger> mine, CancellationToken cancellationToken)
        {
            var heads = (await ForgeMarkers.CommitPullsAsync(forge, request.Repo, request.Sha, cancellationToken))
                .Where(pull => pull.State == "open" && pull.HeadSha == request.Sha)
                .ToList();
            IReadOnlyList<Pull> found = heads.Count > 0 ? heads : await ForgeMarkers.OpenPullsHeadedAsync(forge, request.Repo, request.Branch, request.Sha, cancellationToken);
            return found.Any(pull => !mine.Contains(pull.Number));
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

        private LandOutcome Result(string verdict, AcquireOutcome outcome, double start, int exit)
        {
            var extras = Extras(withSince: true);
            if (request.FollowHead)
            {
                extras["head_moved"] = pollSha != request.Sha; // D6: the lock was taken at a head other than --sha
            }

            return new(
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
                    Extras: extras),
                exit);
        }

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

        // The wait's own keys: the place in line the queue read (position null and ahead empty when it could not be read).
        private Dictionary<string, object?> Extras(bool withSince)
        {
            var extras = new Dictionary<string, object?>
            {
                ["waited_on"] = waitedOn.Select(number => (object?)number).ToList(),
                ["position"] = queue.Position,
                ["ahead"] = queue.Ahead.Select(number => (object?)number).ToList(),
            };
            if (withSince)
            {
                extras["since"] = queue.Key?.Since;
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
                        ["detail"] = !request.Release
                            ? $"no open pull request on {request.Branch} has head {request.Sha}"
                            : request.FollowHead
                                ? $"no open release pull request from {request.Branch} into the default branch"
                                : $"no open release pull request from {request.Branch} has head {request.Sha}",
                    }),
                ForgeClaimExit.Usage);
    }
}
