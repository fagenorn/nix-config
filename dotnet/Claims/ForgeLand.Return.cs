using global::System.Globalization;
using global::System.Numerics;
using global::System.Text.RegularExpressions;
using AgentTools.System;

namespace AgentTools.Claims;

/// <summary>The place a landing keeps when it frees the lock to sync: the pull request and the <c>since</c> it asks again with.</summary>
public sealed record Place(BigInteger Since, BigInteger Pr);

public sealed partial class ForgeLand
{
    /// <summary>The return registrations and free times of a branch live under <c>refs/agent-locks/land-return/&lt;branch&gt;/</c>
    /// (ADR-claims-013): <c>&lt;since&gt;-&lt;pr&gt;-&lt;beat&gt;</c> and <c>freed-&lt;pr&gt;-&lt;time&gt;</c>.</summary>
    public const string ReturnPrefix = "refs/agent-locks/land-return/";

    public static string ReturnPrefixOf(string branch) => ReturnPrefix + branch + "/";

    /// <summary>ADR-claims-013: the return registrations of <paramref name="branch"/> as <c>(since, pr, beat)</c> and the free times
    /// beside them as <c>(0, pr, time)</c>, from one listing.</summary>
    public async Task<(IReadOnlyList<Waiter> Registrations, IReadOnlyList<Waiter> Freed)> ReadReturnsAsync(string slug, string branch, CancellationToken cancellationToken)
    {
        var prefix = ReturnPrefixOf(branch);
        List<Waiter> registrations = [];
        List<Waiter> freed = [];
        foreach (var (reference, oid) in await ForgeMarkers.MatchingRefsAsync(forge, slug, prefix, cancellationToken))
        {
            var name = reference[prefix.Length..];
            if (Named().Match(name) is { Success: true } match)
            {
                registrations.Add(new Waiter(Number(match, 1), Number(match, 2), Number(match, 3), reference, oid));
            }
            else if (FreedName().Match(name) is { Success: true } time)
            {
                freed.Add(new Waiter(0, Number(time, 1), Number(time, 2), reference, oid));
            }
        }

        return (registrations, freed);
    }

    /// <summary>ADR-claims-013: writes the return registration and its free time before the lock is deleted. Answers the place kept
    /// (null for none) and whether this call wrote it, so the caller starts the keeper. A lock not at <c>--sha</c> writes nothing and
    /// answers the registration already there, which is what makes a second <c>--keep-place</c> release change nothing; a failed
    /// write answers no place.</summary>
    private async Task<(Place? Place, bool Wrote)> KeepPlaceAsync(LandRequest request, string node, CancellationToken cancellationToken)
    {
        try
        {
            var open = (await EligibleAsync(request, cancellationToken)).Where(pull => pull.State == "open").Select(pull => pull.Number).ToList();
            if (open.Count == 0)
            {
                return (null, false);
            }

            var pr = open.Min();
            var now = new BigInteger((await forge.ServerNowAsync(cancellationToken)).ToUnixTimeSeconds());
            var (registrations, freed) = await ReadReturnsAsync(request.Repo, request.Branch, cancellationToken);
            var mine = Trusted(registrations.Where(lease => lease.Pr == pr), now);
            if (await ForgeMarkers.ReadRefAsync(forge, request.Repo, LockRef(request.Branch), cancellationToken) != request.Sha)
            {
                return (Effective(mine) is { } kept ? new Place(kept.Since, pr) : null, false);
            }

            var before = freed.Where(time => time.Pr == pr).ToList();
            var when = before.Count > 0 ? before.Min(time => time.Beat) : now;
            var name = string.Create(CultureInfo.InvariantCulture, $"{ReturnPrefixOf(request.Branch)}freed-{pr}-{when}");
            if (before.Count == 0 && !await ForgeMarkers.CreateRefAsync(forge, request.Repo, name, request.Sha, cancellationToken))
            {
                throw new ForgeError("gh_failed", $"free time {name} not created");
            }

            await WriteLeaseAsync(request.Repo, request.Branch, _ => Task.FromResult(node), pr, request.Sha, request.Since, mine, now, ReturnPrefixOf(request.Branch), cancellationToken);
            return (new Place(request.Since!.Value, pr), true);
        }
        catch (ForgeError)
        {
            return (null, false);
        }
    }

    /// <summary>Drops the return registration and the free time of <paramref name="pr"/>, written for a delete that left the lock.</summary>
    private async Task ForgetPlaceAsync(LandRequest request, string node, BigInteger pr, CancellationToken cancellationToken)
    {
        try
        {
            var (registrations, freed) = await ReadReturnsAsync(request.Repo, request.Branch, cancellationToken);
            await DropLeasesAsync(request.Repo, _ => Task.FromResult(node), registrations.Concat(freed).Where(lease => lease.Pr == pr), cancellationToken);
        }
        catch (ForgeError)
        {
        }
    }

    /// <summary><c>forget</c>: deletes the return registrations and free times of <c>--pr</c> and nothing else, once. The free time goes
    /// first and the registrations are read after it, so a beat a keeper wrote in between is deleted too (the Python's <c>_forget</c>).</summary>
    private async Task<LandOutcome> ForgetAsync(LandRequest request, CancellationToken cancellationToken)
    {
        var pr = request.Pr!.Value;
        var node = await ForgeMarkers.RepoNodeIdAsync(forge, request.Repo, cancellationToken);
        var (_, freed) = await ReadReturnsAsync(request.Repo, request.Branch, cancellationToken);
        var left = (await DropLeasesAsync(request.Repo, _ => Task.FromResult(node), freed.Where(time => time.Pr == pr), cancellationToken)).ToList();
        var (registrations, _) = await ReadReturnsAsync(request.Repo, request.Branch, cancellationToken);
        left.AddRange(await DropLeasesAsync(request.Repo, _ => Task.FromResult(node), registrations.Where(lease => lease.Pr == pr), cancellationToken));
        return left.Count > 0
            ? throw new ForgeError("gh_failed", $"{left[0].Ref} was not deleted")
            : new(new LandResult(request.Action, request.Repo, request.Branch, request.ShaShown, "forgotten", Pr: pr), ForgeClaimExit.Ok);
    }

    // `land keep` for the place, owned as `processes` names; null when nothing started (the registration lapses after LEASE_LAPSE).
    private async Task<int?> StartKeeperAsync(LandRequest request, Place place, CancellationToken cancellationToken)
    {
        IReadOnlyList<string> argv =
        [
            "land", "keep", "--repo", request.Repo, "--branch", request.Branch, "--sha", request.Sha,
            "--pr", place.Pr.ToString(CultureInfo.InvariantCulture), "--since", place.Since.ToString(CultureInfo.InvariantCulture),
            "--seconds", HoldBound.ToString(CultureInfo.InvariantCulture),
        ];
        try
        {
            return processes is null ? null : await processes.StartKeeperAsync(argv, request.FromStep, cancellationToken);
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException)
        {
            return null;
        }
    }

    [GeneratedRegex(@"\Afreed-([0-9]+)-([0-9]+)\z", RegexOptions.CultureInvariant)]
    private static partial Regex FreedName();
}
