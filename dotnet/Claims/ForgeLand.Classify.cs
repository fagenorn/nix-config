using global::System.Numerics;
using AgentTools.System;

namespace AgentTools.Claims;

public sealed partial class ForgeLand
{
    /// <summary>D2: the kind of a lock at <paramref name="lockSha"/> against the pull requests <paramref name="theirs"/> that
    /// contain it, and the pull request to report. <c>held</c>: an open pull request outside <paramref name="mine"/> is headed
    /// at the lock, or the lock's holder cannot be told apart; <c>move</c>: every open container is the caller's own; <c>closed</c>:
    /// no open pull request is headed at it and a closed one is, or all of them are closed.</summary>
    public static (string Kind, BigInteger? Pr) Classify(string lockSha, IReadOnlyList<Pull> theirs, IReadOnlyCollection<BigInteger> mine)
    {
        var open = theirs.Where(pull => pull.State == "open").ToList();
        var heads = open.Where(pull => pull.HeadSha == lockSha && !mine.Contains(pull.Number)).Select(pull => pull.Number).ToList();
        if (heads.Count > 0)
        {
            return ("held", heads.Min());
        }

        if (mine.Count > 0 && open.Count > 0 && open.All(pull => mine.Contains(pull.Number)))
        {
            return ("move", open.Min(pull => pull.Number));
        }

        var closed = theirs.Where(pull => pull.State != "open").ToList();
        var closedHeads = closed.Where(pull => pull.HeadSha == lockSha).Select(pull => pull.Number).ToList();
        if (theirs.Count > 0 && !open.Any(pull => pull.HeadSha == lockSha) && (closed.Count == theirs.Count || closedHeads.Count > 0))
        {
            return ("closed", closedHeads.Count > 0 ? closedHeads.Max() : closed.Max(pull => pull.Number));
        }

        return ("held", open.Count > 0 ? open.Min(pull => pull.Number) : null);
    }

    /// <summary><see cref="Classify"/>, except that a lock contained in a pull request headed by <paramref name="branch"/>
    /// never moves (D5, ADR-claims-009): a lander's <c>moved</c> tells it that it kept the lock without a gap, which is false
    /// for a lock the branch itself advanced past, so such a lock answers <c>closed</c>.</summary>
    public static (string Kind, BigInteger? Pr) Kind(string lockSha, IReadOnlyList<Pull> theirs, IReadOnlyCollection<BigInteger> mine, string branch)
    {
        var (kind, pr) = Classify(lockSha, theirs, mine);
        var reached = theirs.Where(pull => FromBranch(pull, branch)).Select(pull => pull.Number).ToList();
        return kind == "move" && reached.Count > 0 ? ("closed", reached.Max()) : (kind, pr);
    }

    /// <summary>The pull requests that contain <paramref name="sha"/> and are on <paramref name="branch"/> or headed by it (D2,
    /// D5), plus the ones headed at it that the commit lookup did not list.
    /// The forge's commit lookup returns only open pull requests for a commit outside the default branch and only merged ones
    /// for a commit on it, so a holder it left out is found by its head sha instead, and only when no pull request already has
    /// that head (an open one ends the search; a closed one still leaves the open listing to read, since an open pull request with
    /// the same head is left out by the lookup): first among the open pull requests on the branch (a head on the default branch, issue 905), then among the
    /// closed ones (a squash-merged, rebase-merged or closed holder), then, when none is found there, among the pull requests
    /// headed by the branch, open ones included, because the lookup can leave an open release pull request out. Each listing is
    /// read only when the one before it found none. A fork's pull request is never counted.</summary>
    public async Task<IReadOnlyList<Pull>> OnBranchAsync(string slug, string sha, string branch, CancellationToken cancellationToken)
    {
        List<Pull> pulls =
        [
            .. (await ForgeMarkers.CommitPullsAsync(forge, slug, sha, cancellationToken))
                .Where(pull => pull.BaseRef == branch || FromBranch(pull, branch)),
        ];
        if (pulls.Any(pull => pull.HeadSha == sha && pull.State == "open"))
        {
            return pulls;
        }

        // A merged or closed pull request headed at the lock does not settle it: the lookup lists such a commit's merged pull
        // requests only, so an open one with the same head (a sync pull request) is left out and only the open listing finds it.
        var known = pulls.Select(pull => pull.Number).ToHashSet();
        List<Func<Task<IReadOnlyList<Pull>>>> listings = [() => ForgeMarkers.OpenPullsHeadedAsync(forge, slug, branch, sha, cancellationToken)];
        if (!pulls.Any(pull => pull.HeadSha == sha))
        {
            listings.Add(() => ForgeMarkers.ClosedPullsHeadedAsync(forge, slug, branch, sha, cancellationToken));
            listings.Add(() => ForgeMarkers.PullsFromAsync(forge, slug, branch, sha, cancellationToken));
        }
        foreach (var listing in listings)
        {
            var headed = (await listing()).Where(pull => !known.Contains(pull.Number)).ToList();
            if (headed.Count > 0)
            {
                return [.. pulls, .. headed];
            }
        }

        return pulls;
    }

    /// <summary>The pull request to report for a lock at <paramref name="lockSha"/>; null when there is none to name.</summary>
    public async Task<BigInteger?> PrOfAsync(string slug, string branch, string? lockSha, CancellationToken cancellationToken) =>
        lockSha is null ? null : Classify(lockSha, await OnBranchAsync(slug, lockSha, branch, cancellationToken), []).Pr;

    /// <summary>The <c>holder</c> of the claim winner on the first closing issue of <paramref name="pr"/> that has one (D2).</summary>
    public async Task<string?> HolderAsync(string slug, BigInteger? pr, CancellationToken cancellationToken)
    {
        if (pr is not { } number)
        {
            return null;
        }

        foreach (var issue in await ForgeMarkers.ClosingIssuesAsync(forge, slug, number, cancellationToken))
        {
            var markers = await ForgeMarkers.ListMarkersAsync(forge, slug, issue, null, cancellationToken);
            var winners = ForgeMarkers.Contest(markers, ForgeClaim.ClaimKind, [KeyValuePair.Create("issue", issue.ToString())]);
            if (winners.Count > 0)
            {
                return winners[0].Fields.Where(field => field.Key == "holder").Select(field => field.Value).FirstOrDefault();
            }
        }

        return null;
    }

    // `pull` is headed by `branch` itself, in the same repository, whatever its head sha.
    private static bool FromBranch(Pull pull, string branch) => pull.SameRepo && pull.HeadRef == branch;
}
