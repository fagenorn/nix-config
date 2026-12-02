using global::System.Numerics;
using AgentTools.System;

namespace AgentTools.Claims;

/// <summary>The claim verbs of <c>agent_tools.claims.forge_claim</c> over <see cref="ForgeMarkers"/> and <see cref="Forge"/>:
/// one session at a time delivers a forge issue, every fact held in issue comments. A <see cref="ForgeError"/> is the
/// caller's to answer; every reading of the machine goes through <see cref="IClaimHost"/>.</summary>
public sealed class ForgeClaim(Forge forge, IClaimHost host)
{
    public const string ClaimKind = "claim";
    public const string OwnerActionKind = "owner-action";
    public const string Stopped = ClaimTakeover.StoppedField;

    private const string InProgress = "in-progress";
    private const string InProgressColor = "FBCA04";

    private static readonly string[] CallerKeys = [.. ClaimTakeover.IdentityKeys, .. ClaimTakeover.ProcessKeys];
    private static readonly string[] TookKeys = ["took", "tookbranch"];

    public async Task<ForgeClaimOutcome> RunAsync(ForgeClaimRequest request, CancellationToken cancellationToken) => request switch
    {
        RenewRequest renew => await RenewAsync(renew, cancellationToken),
        ReleaseRequest release => await ReleaseAsync(release, cancellationToken),
        ParkRequest park => await ParkAsync(park, cancellationToken),
        _ => throw new ArgumentException($"unknown forge-claim request {request.GetType().Name}", nameof(request)),
    };

    /// <summary>Ends the live <c>owner-action</c> markers naming <paramref name="claimId"/> (every one naming a claim when
    /// null) with <paramref name="reason"/> (D10). A marker with no <c>claim</c> field is never ended here. When none is
    /// live but those ended, the <c>owner-action</c> label goes. Returns the ids ended, ascending.</summary>
    public async Task<IReadOnlyList<BigInteger>> RetireOwnerActionsAsync(
        string slug,
        BigInteger issue,
        IReadOnlyList<Marker> markers,
        BigInteger? claimId,
        string reason,
        CancellationToken cancellationToken)
    {
        var live = LiveOwnerActions(markers);
        var named = live
            .Where(marker => Field(marker, "claim") is { } claim && (claimId is null || claim == claimId.ToString()))
            .Select(marker => marker.CommentId)
            .Order()
            .ToList();
        foreach (var id in named)
        {
            await ForgeMarkers.EndAsync(forge, slug, issue, id, reason, cancellationToken: cancellationToken);
        }

        if (named.Count > 0 && live.All(marker => named.Contains(marker.CommentId)))
        {
            await forge.RemoveLabelAsync(slug, issue, "owner-action", cancellationToken);
        }

        return named;
    }

    /// <summary>The newest claim of the issue when it is the holder's and an <c>end</c> marker with <paramref name="reason"/>
    /// ended it: the claim a retried <c>release</c> finishes (D9). An older claim of the holder is never one.</summary>
    public static Marker? LastRelease(IReadOnlyList<Marker> markers, BigInteger issue, string holder, string reason)
    {
        var newest = markers
            .Where(marker => marker.Kind == ClaimKind && Field(marker, "issue") == issue.ToString())
            .OrderByDescending(marker => marker.CommentId)
            .FirstOrDefault();
        if (newest is null || Field(newest, "holder") != holder)
        {
            return null;
        }

        var ended = markers.Any(marker => marker.Kind == ForgeMarkers.EndKind
            && Field(marker, "of") == newest.CommentId.ToString()
            && Field(marker, "reason") == reason);
        return ended ? newest : null;
    }

    /// <summary>Removes the <c>owner-action</c> label a retried release's retirement left behind: when the claim had an
    /// <c>owner-action</c> marker and none of the issue is live any more (D10).</summary>
    public async Task RetiredOwnerActionLabelAsync(
        string slug,
        BigInteger issue,
        IReadOnlyList<Marker> markers,
        BigInteger claimId,
        CancellationToken cancellationToken)
    {
        var named = markers.Any(marker => marker.Kind == OwnerActionKind && Field(marker, "claim") == claimId.ToString());
        if (named && LiveOwnerActions(markers).Count == 0)
        {
            await forge.RemoveLabelAsync(slug, issue, "owner-action", cancellationToken);
        }
    }

    /// <summary>Removes the <c>in-progress</c> label when no live claim remains, judged on <paramref name="markers"/> (a fresh
    /// listing when null). Returns whether it stays removed and the newest listing taken. The removal is not atomic with the
    /// listing that justified it, so a listing after it restores the label when a claim was acquired in between.</summary>
    public async Task<(bool Removed, IReadOnlyList<Marker> Markers)> SettleInProgressAsync(
        string slug,
        BigInteger issue,
        IReadOnlyList<Marker>? markers,
        CancellationToken cancellationToken)
    {
        var match = IssueMatch(issue);
        markers ??= await ForgeMarkers.ListMarkersAsync(forge, slug, issue, null, cancellationToken);
        if (ForgeMarkers.Contest(markers, ClaimKind, match).Count > 0)
        {
            return (false, markers);
        }

        await forge.RemoveLabelAsync(slug, issue, InProgress, cancellationToken);
        markers = await ForgeMarkers.ListMarkersAsync(forge, slug, issue, null, cancellationToken);
        if (ForgeMarkers.Contest(markers, ClaimKind, match).Count > 0)
        {
            await forge.EnsureLabelAsync(slug, InProgress, InProgressColor, cancellationToken);
            await forge.AddLabelAsync(slug, issue, InProgress, cancellationToken);
            return (false, markers);
        }

        return (true, markers);
    }

    private static ForgeClaimResult Result(
        ForgeClaimRequest request,
        string verdict,
        BigInteger? commentId = null,
        string? by = null,
        bool? labelRemoved = null) =>
        new(request.Command, request.Repo, request.Issue, request.Holder, verdict, commentId, by, labelRemoved);

    private static IReadOnlyList<KeyValuePair<string, string>> IssueMatch(BigInteger issue) =>
        [KeyValuePair.Create("issue", issue.ToString())];

    private static string? Field(Marker marker, string key) =>
        marker.Fields.Where(pair => pair.Key == key).Select(pair => pair.Value).FirstOrDefault();

    private static List<Marker> LiveOwnerActions(IReadOnlyList<Marker> markers) =>
        [.. markers.Where(marker => marker.Kind == OwnerActionKind && ForgeMarkers.IsLive(marker, markers))];

    // dict.update: an existing key keeps its place and takes the value, a new key appends.
    private static void Update(List<KeyValuePair<string, string>> fields, IEnumerable<KeyValuePair<string, string>> updates)
    {
        foreach (var update in updates)
        {
            var at = fields.FindIndex(pair => pair.Key == update.Key);
            if (at < 0)
            {
                fields.Add(update);
            }
            else
            {
                fields[at] = update;
            }
        }
    }

    // The fields naming the caller's session, sprint and the process that holds the holder's claim, each only when recorded.
    private IEnumerable<KeyValuePair<string, string>> CallerFields(IReadOnlyDictionary<string, string> identity, string holder)
    {
        var process = host.ProcessFields(holder);
        return
        [
            .. ClaimTakeover.IdentityKeys.Where(identity.ContainsKey).Select(key => KeyValuePair.Create(key, identity[key])),
            .. ClaimTakeover.ProcessKeys.Where(process.ContainsKey).Select(key => KeyValuePair.Create(key, process[key])),
        ];
    }

    private async Task<ForgeClaimOutcome> RenewAsync(RenewRequest request, CancellationToken cancellationToken)
    {
        var markers = await ForgeMarkers.ListMarkersAsync(forge, request.Repo, request.Issue, null, cancellationToken);
        var winner = ForgeMarkers.Contest(markers, ClaimKind, IssueMatch(request.Issue)).FirstOrDefault();
        if (winner is null || Field(winner, "holder") != request.Holder)
        {
            return new(Result(request, "not_held", null, winner is null ? null : Field(winner, "holder")), ForgeClaimExit.Contended);
        }

        var previous = Field(winner, "renewed") ?? "0";
        var count = previous.Length > 0 && previous.All(char.IsAsciiDigit) ? BigInteger.Parse(previous) : BigInteger.Zero;
        var updates = new List<KeyValuePair<string, string>> { KeyValuePair.Create("renewed", (count + 1).ToString()) };
        if (!string.IsNullOrEmpty(request.Branch))
        {
            updates.Add(KeyValuePair.Create("branch", request.Branch));
        }

        var identity = host.Identity();
        var same = ClaimTakeover.IdentityKeys.All(key => identity.TryGetValue(key, out var own) && own == Field(winner, key));
        var fields = winner.Fields.Where(pair => !CallerKeys.Contains(pair.Key) && !TookKeys.Contains(pair.Key) && pair.Key != Stopped).ToList();
        Update(fields, updates);
        Update(fields, CallerFields(identity, request.Holder));
        if (same)
        {
            Update(fields, TookKeys.Where(key => Field(winner, key) is not null).Select(key => KeyValuePair.Create(key, Field(winner, key)!)));
        }

        await ForgeMarkers.EditAsync(forge, request.Repo, winner.CommentId, ForgeMarkers.Rewritten(winner, fields), cancellationToken);
        var again = await ForgeMarkers.ListMarkersAsync(forge, request.Repo, request.Issue, null, cancellationToken);
        if (!again.Any(marker => marker.CommentId == winner.CommentId && ForgeMarkers.IsLive(marker, again)))
        {
            return new(Result(request, "not_held", winner.CommentId), ForgeClaimExit.Contended);
        }

        var retired = await RetireOwnerActionsAsync(request.Repo, request.Issue, again, winner.CommentId, "renewed", cancellationToken);
        if (retired.Count == 0)
        {
            await RetiredOwnerActionLabelAsync(request.Repo, request.Issue, again, winner.CommentId, cancellationToken); // a retried renew
        }

        return new(Result(request, "renewed", winner.CommentId), ForgeClaimExit.Ok);
    }

    private async Task<ForgeClaimOutcome> ParkAsync(ParkRequest request, CancellationToken cancellationToken)
    {
        var markers = await ForgeMarkers.ListMarkersAsync(forge, request.Repo, request.Issue, null, cancellationToken);
        var winner = ForgeMarkers.Contest(markers, ClaimKind, IssueMatch(request.Issue)).FirstOrDefault();
        if (winner is null || Field(winner, "holder") != request.Holder)
        {
            return new(Result(request, "not_held", null, winner is null ? null : Field(winner, "holder")), ForgeClaimExit.Contended);
        }

        var fields = winner.Fields.ToList();
        Update(fields, [KeyValuePair.Create(Stopped, request.Stop)]);
        await ForgeMarkers.EditAsync(forge, request.Repo, winner.CommentId, ForgeMarkers.Rewritten(winner, fields), cancellationToken);
        var again = await ForgeMarkers.ListMarkersAsync(forge, request.Repo, request.Issue, null, cancellationToken);
        if (!again.Any(marker => marker.CommentId == winner.CommentId && ForgeMarkers.IsLive(marker, again)))
        {
            return new(Result(request, "not_held", winner.CommentId), ForgeClaimExit.Contended);
        }

        return new(Result(request, "parked", winner.CommentId), ForgeClaimExit.Ok);
    }

    private async Task<ForgeClaimOutcome> ReleaseAsync(ReleaseRequest request, CancellationToken cancellationToken)
    {
        var markers = await ForgeMarkers.ListMarkersAsync(forge, request.Repo, request.Issue, null, cancellationToken);
        var mine = ForgeMarkers.Contest(markers, ClaimKind, IssueMatch(request.Issue))
            .Where(marker => Field(marker, "holder") == request.Holder)
            .ToList();
        Marker claim;
        if (mine.Count > 0)
        {
            claim = mine[0];
            await ForgeMarkers.EndAsync(forge, request.Repo, request.Issue, claim.CommentId, request.Reason, cancellationToken: cancellationToken);
        }
        else
        {
            var last = LastRelease(markers, request.Issue, request.Holder, request.Reason);
            if (last is null)
            {
                // Nothing of this holder's to end; a free issue still sheds a label an earlier release left behind, and a
                // live claim of anyone else keeps it.
                var (removed, _) = await SettleInProgressAsync(request.Repo, request.Issue, null, cancellationToken);
                return new(Result(request, "not_held", labelRemoved: removed), ForgeClaimExit.Contended);
            }

            claim = last;
        }

        if (mine.Count > 0 || Field(claim, "released") is null)
        {
            var edit = ForgeMarkers.WithFields(claim, [KeyValuePair.Create("released", request.Reason)]);
            await ForgeMarkers.EditAsync(forge, request.Repo, claim.CommentId, edit, cancellationToken);
        }

        var retired = await RetireOwnerActionsAsync(request.Repo, request.Issue, markers, claim.CommentId, "released", cancellationToken);
        if (retired.Count == 0 && mine.Count == 0)
        {
            await RetiredOwnerActionLabelAsync(request.Repo, request.Issue, markers, claim.CommentId, cancellationToken);
        }

        var (labelRemoved, _) = await SettleInProgressAsync(request.Repo, request.Issue, null, cancellationToken);
        return new(Result(request, "released", claim.CommentId, labelRemoved: labelRemoved), ForgeClaimExit.Ok);
    }
}
