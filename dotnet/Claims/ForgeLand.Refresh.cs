using AgentTools.System;

namespace AgentTools.Claims;

public sealed partial class ForgeLand
{
    /// <summary>The beat refs of a branch: <c>refs/agent-locks/land-beat/&lt;branch&gt;</c> (D11).</summary>
    public const string BeatPrefix = "refs/agent-locks/land-beat/";

    public static string BeatRef(string branch) => BeatPrefix + branch;

    /// <summary><c>refresh</c> (D11): moves the beat one step, only while the lock is at <c>--sha</c>; otherwise <c>not_held</c>
    /// (exit 3) and nothing is written. An absent beat is created at <c>--sha</c>. A present one is swapped to the first parent of
    /// its value; a swap the forge refuses, as it did on a merge commit (issue 1132), is retried at <c>--sha</c> and then as a
    /// deletion, because the beat's value means nothing and only its change counts. A beat at <c>--sha</c> that had to be deleted
    /// is created at its parent, so the next refresh cannot repeat its value. Each write is read back. A beat left unchanged
    /// raises a <see cref="ForgeError"/> that names the next step first and then quotes the forge's reason. Runs once.</summary>
    private async Task<LandOutcome> RefreshAsync(LandRequest request, CancellationToken cancellationToken)
    {
        var lockSha = await ForgeMarkers.ReadRefAsync(forge, request.Repo, LockRef(request.Branch), cancellationToken);
        if (lockSha != request.Sha)
        {
            var pr = await PrOfAsync(request.Repo, request.Branch, lockSha, cancellationToken);
            var by = await HolderAsync(request.Repo, pr, cancellationToken);
            return new(new LandResult(request.Action, request.Repo, request.Branch, request.Sha, "not_held", lockSha, pr, by), ForgeClaimExit.Contended);
        }

        var reference = BeatRef(request.Branch);
        var beat = await ForgeMarkers.ReadRefAsync(forge, request.Repo, reference, cancellationToken);
        ForgeError? failure = null;
        string? after;
        if (beat is null)
        {
            failure = await ForgeMarkers.TryCreateRefAsync(forge, request.Repo, reference, request.Sha, cancellationToken);
            after = await ReadBackAsync(request.Repo, reference, beat, failure, cancellationToken);
        }
        else
        {
            var parent = await ForgeMarkers.CommitParentAsync(forge, request.Repo, beat, cancellationToken);
            after = beat;
            foreach (var step in new[] { parent ?? ForgeMarkers.ZeroOid, request.Sha, ForgeMarkers.ZeroOid }.Where(step => step != beat).Distinct())
            {
                failure = await ForgeMarkers.CasRefAsync(forge, request.Repo, await ForgeMarkers.RepoNodeIdAsync(forge, request.Repo, cancellationToken), reference, beat, step, cancellationToken);
                after = await ReadBackAsync(request.Repo, reference, beat, failure, cancellationToken);
                if (after != beat)
                {
                    break;
                }
            }

            if (after is null && parent is not null && beat == request.Sha
                && await ForgeMarkers.TryCreateRefAsync(forge, request.Repo, reference, parent, cancellationToken) is null)
            {
                after = await ForgeMarkers.ReadRefAsync(forge, request.Repo, reference, cancellationToken);
            }
        }

        if (after == beat)
        {
            // The guidance comes first: a ForgeError keeps only the first DetailLimit characters.
            throw new ForgeError(
                failure?.Code ?? "gh_failed",
                "the beat write was not applied. Run the refresh again; if it keeps failing, `forge-claim land release` the lock and acquire it again. "
                + $"The forge said: {failure?.Detail ?? "the forge did not apply it"}",
                failure is { Transient: true });
        }

        return new(
            new LandResult(request.Action, request.Repo, request.Branch, request.Sha, "refreshed", lockSha, Extras: new Dictionary<string, object?> { ["beat"] = after }),
            ForgeClaimExit.Ok);
    }

    // The ref after a write; an applied write whose read-back still shows `before` is waited out (issue 816).
    private async Task<string?> ReadBackAsync(string slug, string reference, string? before, ForgeError? failure, CancellationToken cancellationToken, Action<string?>? seen = null)
    {
        var after = await ForgeMarkers.ReadRefAsync(forge, slug, reference, cancellationToken);
        seen?.Invoke(after);
        for (var retry = 0; retry < ReadbackRetries; retry++)
        {
            if (failure is not null || after != before)
            {
                break;
            }

            await clock.SleepAsync(ReadbackDelay, cancellationToken);
            after = await ForgeMarkers.ReadRefAsync(forge, slug, reference, cancellationToken);
            seen?.Invoke(after);
        }

        return after;
    }
}
