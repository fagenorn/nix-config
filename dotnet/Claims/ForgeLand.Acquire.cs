using global::System.Numerics;
using global::System.Runtime.CompilerServices;
using AgentTools.System;

namespace AgentTools.Claims;

/// <summary>What one acquire attempt found: <c>acquired</c> (with <c>took_over</c> <c>closed</c> for a closed lock taken over),
/// <c>already_held</c>, <c>moved</c>, <c>held_by</c> or <c>lost_to</c>, the sha the lock is at and the pull request to report.</summary>
public sealed record AcquireOutcome(string Verdict, string? LockSha, BigInteger? Pr, string? TookOver);

public sealed partial class ForgeLand
{
    /// <summary>One-shot <c>acquire</c> (D1, D5, D6): the pull request the caller acquires for must be open on the branch at
    /// <c>--sha</c>; a held lock is answered (exit 3) and never taken over.</summary>
    private async Task<LandOutcome> AcquireAsync(LandRequest request, LandAttempts? attempts, CancellationToken cancellationToken)
    {
        var mine = await EligibleAsync(request, cancellationToken);
        if (mine.Count == 0)
        {
            return new(
                new LandResult(
                    request.Action,
                    request.Repo,
                    request.Branch,
                    request.Sha,
                    "error",
                    Extras: new Dictionary<string, object?>
                    {
                        ["error"] = "no_open_pr",
                        ["detail"] = request.Release
                            ? $"no open release pull request from {request.Branch} has head {request.Sha}"
                            : $"no open pull request on {request.Branch} has head {request.Sha}",
                    }),
                ForgeClaimExit.Usage);
        }

        string? cached = null;
        async Task<string> Node(CancellationToken token) => cached ??= await ForgeMarkers.RepoNodeIdAsync(forge, request.Repo, token);

        var outcome = await AcquireOnceAsync(request.Repo, request.Branch, request.Sha, mine, Node, attempts, cancellationToken);
        if (outcome.Verdict is "acquired" or "already_held" or "moved")
        {
            Dictionary<string, object?>? extras = null;
            if (request.Lease)
            {
                extras = new() { ["lease"] = await LeaseAsync(request, Node, outcome.Verdict, outcome.LockSha!, outcome.Pr!.Value, cancellationToken) };
            }

            return new(
                new LandResult(request.Action, request.Repo, request.Branch, request.Sha, outcome.Verdict, outcome.LockSha, outcome.Pr, TookOver: outcome.TookOver, Extras: extras),
                ForgeClaimExit.Ok);
        }

        var by = await HolderAsync(request.Repo, outcome.Pr, cancellationToken);
        return new(
            new LandResult(request.Action, request.Repo, request.Branch, request.Sha, outcome.Verdict, outcome.LockSha, outcome.Pr, by),
            ForgeClaimExit.Contended);
    }

    // D6: an open pull request on the branch headed at --sha, from the commit lookup, else (a head on the default branch,
    // issue 905, which the commit lookup never lists) from the open listing of the branch. With --release (ADR-claims-009) it is
    // the open pull request headed by the branch itself at --sha in this repository and based on the default branch, which is
    // read once, into `defaultBranch` when a wait keeps one across its polls. With --follow-head (issue 901) it is the open
    // listing of the branch in place of the commit lookup, whatever the head sha: the release pull request's current head.
    private async Task<IReadOnlyList<Pull>> EligibleAsync(LandRequest request, CancellationToken cancellationToken, StrongBox<string?>? defaultBranch = null)
    {
        IReadOnlyList<Pull> releases;
        if (request.FollowHead)
        {
            releases = await ForgeMarkers.OpenPullsFromAsync(forge, request.Repo, request.Branch, cancellationToken);
        }
        else
        {
            var opened = (await ForgeMarkers.CommitPullsAsync(forge, request.Repo, request.Sha, cancellationToken))
                .Where(pull => pull.State == "open")
                .ToList();
            if (!request.Release)
            {
                var mine = opened.Where(pull => pull.BaseRef == request.Branch && pull.HeadSha == request.Sha).ToList();
                return mine.Count > 0 ? mine : await ForgeMarkers.OpenPullsHeadedAsync(forge, request.Repo, request.Branch, request.Sha, cancellationToken);
            }

            releases = [.. opened.Where(pull => pull.SameRepo && pull.HeadRef == request.Branch && pull.HeadSha == request.Sha)];
        }

        if (releases.Count == 0)
        {
            return releases;
        }

        defaultBranch ??= new();
        defaultBranch.Value ??= await ForgeMarkers.DefaultBranchAsync(forge, request.Repo, cancellationToken);
        return [.. releases.Where(pull => pull.BaseRef == defaultBranch.Value)];
    }

    /// <summary>One acquire attempt (D1, D2, D3, D5) for the pull requests <paramref name="mine"/>: it creates a free lock, answers
    /// one at its own sha, moves one whose every open container is the caller's and takes over a closed one by compare-and-swap
    /// through <paramref name="node"/>, the repository's node id. A lock held by another open pull request is
    /// <c>held_by</c>. After a swap it reads the lock back, repeating while the old sha still shows, and answers by what it
    /// finds there: its own sha is <c>moved</c> or <c>acquired</c> (the swap may have applied while reporting failure), a
    /// third sha is <c>lost_to</c>, and the lock unchanged after a reported failure raises that failure's own code. A waiter's
    /// <paramref name="seen"/> is told every sha the lock is read at (null for none), and its <paramref name="idle"/> is asked of a
    /// <c>held</c> lock (D4, D11): true takes it over, <c>took_over</c> <c>idle</c>.
    /// A waiter's <paramref name="behind"/> (D12) makes the attempt read the lock before it writes. It is asked with null before a
    /// free lock is created and with the lock before a closed one is taken over; true means another waiter is first, and nothing is
    /// written (<c>queued</c> for a free lock, <c>held_by</c> for a closed one). A lock at the caller's own sha or pull request never
    /// asks, and neither does an idle one. A first-in-line waiter's <paramref name="overdue"/> (D13) is asked with the lock and its
    /// holder's pull request of a <c>held</c> lock <paramref name="idle"/> did not take: <c>lapsed</c> or <c>bound</c> takes it over,
    /// null leaves it held. A waiter's <paramref name="live"/> is asked, with the same two arguments, of a <c>held</c> lock
    /// <paramref name="idle"/> would take: true, a holder's lease still beating within its bound, leaves it held and
    /// <paramref name="overdue"/> decides.</summary>
    public async Task<AcquireOutcome> AcquireOnceAsync(
        string slug,
        string branch,
        string sha,
        IReadOnlyList<Pull> mine,
        Func<CancellationToken, Task<string>> node,
        LandAttempts? attempts,
        CancellationToken cancellationToken,
        Action<string?>? seen = null,
        Func<string, CancellationToken, Task<bool>>? idle = null,
        Func<string?, CancellationToken, Task<bool>>? behind = null,
        Func<string, BigInteger?, CancellationToken, Task<string?>>? overdue = null,
        Func<string, BigInteger?, CancellationToken, Task<bool>>? live = null)
    {
        var reference = LockRef(branch);
        string? lockSha = null;
        if (behind is not null)
        {
            lockSha = await ForgeMarkers.ReadRefAsync(forge, slug, reference, cancellationToken);
            seen?.Invoke(lockSha);
            if (lockSha is null && await behind(null, cancellationToken))
            {
                return new("queued", null, null, null);
            }
        }

        for (var round = 0; round < CreateRounds && lockSha is null; round++)
        {
            attempts?.Wrote = true;
            if (await ForgeMarkers.CreateRefAsync(forge, slug, reference, sha, cancellationToken))
            {
                return new("acquired", sha, PickPr(mine), null);
            }

            attempts?.Wrote = false;
            lockSha = await ForgeMarkers.ReadRefAsync(forge, slug, reference, cancellationToken);
            seen?.Invoke(lockSha);
            if (lockSha is not null)
            {
                break;
            }
        }

        if (lockSha is null)
        {
            throw new ForgeError("gh_failed", "ref create refused while the ref is absent");
        }

        if (lockSha == sha)
        {
            return new(attempts is { Unsure: true } ? "acquired" : "already_held", sha, PickPr(mine), null);
        }

        var (kind, pr) = Kind(lockSha, await OnBranchAsync(slug, lockSha, branch, cancellationToken), [.. mine.Select(pull => pull.Number)], branch);
        if (kind == "held")
        {
            if (idle is not null && await idle(lockSha, cancellationToken) && (live is null || !await live(lockSha, pr, cancellationToken)))
            {
                kind = "idle";
            }
            else
            {
                var late = overdue is null ? null : await overdue(lockSha, pr, cancellationToken);
                if (late is null)
                {
                    return new("held_by", lockSha, pr, null);
                }

                kind = late;
            }
        }

        if (kind == "closed" && behind is not null && await behind(lockSha, cancellationToken))
        {
            return new("held_by", lockSha, pr, null);
        }

        attempts?.Wrote = true;
        var failure = await ForgeMarkers.CasRefAsync(forge, slug, await node(cancellationToken), reference, lockSha, sha, cancellationToken);
        var after = await ReadBackAsync(slug, reference, lockSha, failure, cancellationToken, seen); // an applied swap whose read-back still shows the old sha is waited out (issue 816)

        if (after == sha)
        {
            return kind == "move" ? new("moved", sha, PickPr(mine), null) : new("acquired", sha, PickPr(mine), kind);
        }

        if (after == lockSha && failure is not null)
        {
            throw new ForgeError(failure.Code, "compare-and-swap not applied and the lock is unchanged", failure.Transient);
        }

        return new("lost_to", after, await PrOfAsync(slug, branch, after, cancellationToken), null);
    }

    // The smallest open number, else the largest closed number, else null.
    private static BigInteger? PickPr(IReadOnlyList<Pull> pulls)
    {
        var open = pulls.Where(pull => pull.State == "open").Select(pull => pull.Number).ToList();
        return open.Count > 0 ? open.Min() : pulls.Count > 0 ? pulls.Max(pull => pull.Number) : null;
    }
}
