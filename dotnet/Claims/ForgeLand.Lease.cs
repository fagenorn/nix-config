using global::System.Globalization;
using global::System.Numerics;
using global::System.Text.RegularExpressions;
using AgentTools.System;

namespace AgentTools.Claims;

/// <summary>A lease, as its ref names it: <c>&lt;since&gt;-&lt;pr&gt;-&lt;beat&gt;</c> (D12, D13), the ref and the sha it points at.</summary>
public sealed record Waiter(BigInteger Since, BigInteger Pr, BigInteger Beat, string Ref, string Oid);

public sealed partial class ForgeLand
{
    /// <summary>The lease refs of a branch live under <c>refs/agent-locks/land-lease/&lt;branch&gt;/</c> (D13).</summary>
    public const string LeasePrefix = "refs/agent-locks/land-lease/";

    /// <summary>A lease whose beat is this far behind the forge's clock has lapsed (<c>LEASE_LAPSE</c>).</summary>
    public const int LeaseLapse = 180;

    /// <summary>A lease whose since or beat is this far ahead of the forge's clock is not trusted (<c>QUEUE_SKEW</c>).</summary>
    public const int QueueSkew = 60;

    /// <summary>The waiters' registrations of a branch live under <c>refs/agent-locks/land-wait/&lt;branch&gt;/</c> (D12).</summary>
    public const string WaitPrefix = "refs/agent-locks/land-wait/";

    /// <summary>A registration whose beat is this far behind the forge's clock is dead (<c>QUEUE_LIVE</c>, three polls and a margin).</summary>
    public const int QueueLive = (3 * 120) + 30;

    /// <summary>A registration is rewritten at most this often, in seconds (<c>QUEUE_REFRESH</c>, half a poll).</summary>
    public const int QueueRefresh = 120 / 2;

    public static string LeasePrefixOf(string branch) => LeasePrefix + branch + "/";

    public static string WaitPrefixOf(string branch) => WaitPrefix + branch + "/";

    /// <summary>D13: every lease of <paramref name="branch"/> in the forge, as it is named.</summary>
    public Task<IReadOnlyList<Waiter>> ReadLeasesAsync(string slug, string branch, CancellationToken cancellationToken) =>
        ReadNamedAsync(slug, LeasePrefixOf(branch), cancellationToken);

    /// <summary>D12: every waiter's registration of <paramref name="branch"/> in the forge, as it is named.</summary>
    internal Task<IReadOnlyList<Waiter>> ReadWaitersAsync(string slug, string branch, CancellationToken cancellationToken) =>
        ReadNamedAsync(slug, WaitPrefixOf(branch), cancellationToken);

    // The refs under `prefix` named <since>-<pr>-<beat>; any other name is left out.
    private async Task<IReadOnlyList<Waiter>> ReadNamedAsync(string slug, string prefix, CancellationToken cancellationToken)
    {
        var found = new List<Waiter>();
        foreach (var (reference, oid) in await ForgeMarkers.MatchingRefsAsync(forge, slug, prefix, cancellationToken))
        {
            if (Named().Match(reference[prefix.Length..]) is { Success: true } match)
            {
                found.Add(new Waiter(Number(match, 1), Number(match, 2), Number(match, 3), reference, oid));
            }
        }

        return found;
    }

    /// <summary>D13: the leases whose since and beat the forge's clock <paramref name="now"/> does not contradict.</summary>
    public static IReadOnlyList<Waiter> Trusted(IEnumerable<Waiter> leases, BigInteger now) =>
        [.. leases.Where(lease => BigInteger.Max(lease.Since, lease.Beat) <= now + QueueSkew)];

    /// <summary>D13: the lease that counts, the one with the largest since, beat and ref name; null for none.</summary>
    public static Waiter? Effective(IEnumerable<Waiter> leases)
    {
        Waiter? best = null;
        foreach (var lease in leases)
        {
            if (best is null || Compare(lease, best) > 0)
            {
                best = lease;
            }
        }

        return best;
    }

    /// <summary>D13: the effective lease among the trusted ones at <paramref name="lockSha"/>, whichever pull request owns it, which is
    /// the one <c>hold</c> renews, so a waiter and <c>hold</c> always read the same lease; null for none.</summary>
    public static Waiter? LeaseAt(IEnumerable<Waiter> leases, string lockSha, BigInteger now) =>
        Effective(Trusted(leases.Where(lease => lease.Oid == lockSha), now));

    /// <summary>D13: <c>lapsed</c> when the lease's beat is more than <see cref="LeaseLapse"/> behind the forge's clock
    /// <paramref name="now"/>, else <c>bound</c> when its since is <see cref="HoldBound"/> old, else null.</summary>
    public static string? LeaseLate(Waiter lease, BigInteger now) =>
        now - lease.Beat > LeaseLapse ? "lapsed" : now - lease.Since >= HoldBound ? "bound" : null;

    /// <summary>D13: deletes leases by compare-and-swap and returns those still there. An applied deletion reads nothing back;
    /// one that failed or raised is read back, and the lease is returned when its ref is there or the read fails. It never raises.</summary>
    public async Task<IReadOnlyList<Waiter>> DropLeasesAsync(
        string slug,
        Func<CancellationToken, Task<string>> node,
        IEnumerable<Waiter> leases,
        CancellationToken cancellationToken)
    {
        var left = new List<Waiter>();
        foreach (var lease in leases)
        {
            try
            {
                if (await ForgeMarkers.CasRefAsync(forge, slug, await node(cancellationToken), lease.Ref, lease.Oid, ForgeMarkers.ZeroOid, cancellationToken) is null)
                {
                    continue;
                }
            }
            catch (ForgeError)
            {
            }

            try
            {
                if (await ForgeMarkers.ReadRefAsync(forge, slug, lease.Ref, cancellationToken) is null)
                {
                    continue;
                }
            }
            catch (ForgeError)
            {
            }

            left.Add(lease);
        }

        return left;
    }

    /// <summary>D13: a lease of <paramref name="pr"/> at <paramref name="sha"/> whose beat is <paramref name="now"/>, in place of
    /// <paramref name="old"/>, the pull request's leases as they were read; a null <paramref name="since"/> starts the hold at
    /// <paramref name="now"/>. With a <paramref name="prefix"/> it writes a return registration there instead (ADR-claims-013),
    /// named the same way. A refused create or a replaced lease that stays is a <see cref="ForgeError"/>.</summary>
    public async Task<(BigInteger Since, BigInteger Beat)> WriteLeaseAsync(
        string slug,
        string branch,
        Func<CancellationToken, Task<string>> node,
        BigInteger pr,
        string sha,
        BigInteger? since,
        IReadOnlyList<Waiter> old,
        BigInteger now,
        string? prefix,
        CancellationToken cancellationToken)
    {
        var started = since ?? now;
        var name = string.Create(CultureInfo.InvariantCulture, $"{prefix ?? LeasePrefixOf(branch)}{started}-{pr}-{now}");
        if (!old.Any(lease => lease.Ref == name && lease.Oid == sha)
            && !await ForgeMarkers.CreateRefAsync(forge, slug, name, sha, cancellationToken))
        {
            throw new ForgeError("gh_failed", $"lease {name} not created");
        }

        var left = await DropLeasesAsync(slug, node, old.Where(lease => lease.Ref != name), cancellationToken);
        return left.Count > 0
            ? throw new ForgeError("gh_failed", $"lease {name} written, {left.Count} it replaces left")
            : (started, now);
    }

    /// <summary>D13: writes the lease of a holding answer and returns it, or null when the write failed. A lock that has moved on
    /// once the leases are listed writes nothing, so the successor's lease is never pruned. One that moves after the write has
    /// the lease written deleted again, a deletion that did not stick is tried once more, and this runs whether or not the write
    /// was confirmed.</summary>
    private async Task<IReadOnlyDictionary<string, object?>?> LeaseAsync(
        LandRequest request,
        Func<CancellationToken, Task<string>> node,
        string verdict,
        string sha,
        BigInteger pr,
        CancellationToken cancellationToken)
    {
        var reference = LockRef(request.Branch);
        Waiter? written = null;
        (BigInteger Since, BigInteger Beat)? lease = null;
        try
        {
            var now = new BigInteger((await forge.ServerNowAsync(cancellationToken)).ToUnixTimeSeconds());
            var old = (await ReadLeasesAsync(request.Repo, request.Branch, cancellationToken)).Where(lease => lease.Pr == pr).ToList();
            if (await ForgeMarkers.ReadRefAsync(forge, request.Repo, reference, cancellationToken) == sha)
            {
                BigInteger? since = verdict != "acquired" ? Effective(Trusted(old, now))?.Since : null;
                var name = string.Create(CultureInfo.InvariantCulture, $"{LeasePrefixOf(request.Branch)}{since ?? now}-{pr}-{now}");
                written = new Waiter(since ?? now, pr, now, name, sha);
                lease = await WriteLeaseAsync(request.Repo, request.Branch, node, pr, sha, since, old, now, null, cancellationToken);
            }
        }
        catch (ForgeError)
        {
        }

        if (written is null)
        {
            return null;
        }

        bool moved;
        try
        {
            moved = await ForgeMarkers.ReadRefAsync(forge, request.Repo, reference, cancellationToken) != sha;
        }
        catch (ForgeError)
        {
            return null;
        }

        if (moved)
        {
            if ((await DropLeasesAsync(request.Repo, node, [written], cancellationToken)).Count > 0)
            {
                await DropLeasesAsync(request.Repo, node, [written], cancellationToken);
            }

            return null;
        }

        return lease is { } kept ? new Dictionary<string, object?> { ["since"] = kept.Since, ["beat"] = kept.Beat } : null;
    }

    private static int Compare(Waiter left, Waiter right)
    {
        var order = left.Since.CompareTo(right.Since);
        order = order != 0 ? order : left.Beat.CompareTo(right.Beat);
        return order != 0 ? order : string.CompareOrdinal(left.Ref, right.Ref);
    }

    private static BigInteger Number(Match match, int group) => BigInteger.Parse(match.Groups[group].Value, CultureInfo.InvariantCulture);

    [GeneratedRegex(@"\A([0-9]+)-([0-9]+)-([0-9]+)\z", RegexOptions.CultureInvariant)]
    private static partial Regex Named();
}
