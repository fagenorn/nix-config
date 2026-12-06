using global::System.Globalization;
using global::System.Numerics;
using global::System.Text.RegularExpressions;
using AgentTools.System;

namespace AgentTools.Claims;

/// <summary>The claim verbs of <c>agent_tools.claims.forge_claim</c> over <see cref="ForgeMarkers"/> and <see cref="Forge"/>:
/// one session at a time delivers a forge issue, every fact held in issue comments. A <see cref="ForgeError"/> is the
/// caller's to answer; every reading of the machine goes through <see cref="IClaimHost"/>.</summary>
public sealed partial class ForgeClaim(Forge forge, IClaimHost host)
{
    /// <summary>The forge this claim runs against, shared with the land lock of the same command.</summary>
    public Forge Forge => forge;

    public const string ClaimKind = "claim";
    public const string OwnerActionKind = "owner-action";
    public const string Stopped = ClaimTakeover.StoppedField;

    public const string ReleaseBox = "Release this claim";

    /// <summary>A claim is stale once this long has passed since its latest activity, by the server's clock.</summary>
    public static readonly TimeSpan StaleAfter = TimeSpan.FromHours(24);

    /// <summary>A claim is abandoned once this long has passed since its latest activity, by the server's clock: the next
    /// <c>status</c> or <c>acquire</c> of another holder releases it (D6).</summary>
    public static readonly TimeSpan AbandonedAfter = TimeSpan.FromHours(72);

    /// <summary>The reason of the <c>end</c> marker of an abandoned claim, and the value of its <c>released</c> field.</summary>
    public const string AbandonedReason = "abandoned";

    /// <summary>The reason a stale claim's own prompt is ended with: a stale claim asks nobody (D6, D10).</summary>
    public const string WithdrawnReason = "withdrawn";

    public const string TakeoverReason = "holder-gone";
    public const string HandoverReason = "handover";

    private const string InProgress = "in-progress";
    private const string InProgressColor = "FBCA04";
    private const string OwnerActionLabel = "owner-action";
    private const string OwnerActionColor = "D93F0B";

    private static readonly string[] CallerKeys = [.. ClaimTakeover.IdentityKeys, .. ClaimTakeover.ProcessKeys];
    private const string NoBranch = "-";

    private static readonly string[] TookKeys = ["took", "tookbranch"];

    public async Task<ForgeClaimOutcome> RunAsync(ForgeClaimRequest request, CancellationToken cancellationToken) => request switch
    {
        RenewRequest renew => await RenewAsync(renew, cancellationToken),
        ReleaseRequest release => await ReleaseAsync(release, cancellationToken),
        ParkRequest park => await ParkAsync(park, cancellationToken),
        StatusRequest status => await StatusAsync(status, cancellationToken),
        AcquireRequest acquire => await AcquireAsync(acquire, cancellationToken),
        _ => throw new ArgumentException($"unknown forge-claim request {request.GetType().Name}", nameof(request)),
    };

    /// <summary>One <c>owner-action</c> verb (<see cref="OwnerAction"/>): the decision, conflict and needs-label markers a batch posts for the owner.</summary>
    public Task<OwnerActionOutcome> RunOwnerActionAsync(OwnerActionRequest request, CancellationToken cancellationToken) =>
        new OwnerAction(forge).RunAsync(request, cancellationToken);

    /// <summary>Ends the live <c>owner-action</c> markers naming <paramref name="claimId"/> (every one naming a claim when
    /// null, only those in <paramref name="only"/> when given) with <paramref name="reason"/> (D10). A marker with no
    /// <c>claim</c> field is never ended here. When none is live but those ended, the <c>owner-action</c> label goes, and with
    /// <paramref name="only"/> a new listing puts it back when a prompt posted meanwhile is live. Returns the ids ended, ascending.</summary>
    public async Task<IReadOnlyList<BigInteger>> RetireOwnerActionsAsync(
        string slug,
        BigInteger issue,
        IReadOnlyList<Marker> markers,
        BigInteger? claimId,
        string reason,
        CancellationToken cancellationToken,
        IReadOnlyCollection<BigInteger>? only = null)
    {
        var live = LiveOwnerActions(markers);
        var named = live
            .Where(marker => Field(marker, "claim") is { } claim
                && (claimId is null || claim == claimId.ToString())
                && (only is null || only.Contains(marker.CommentId)))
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
            if (only is not null)
            {
                var again = await ForgeMarkers.ListMarkersAsync(forge, slug, issue, null, cancellationToken);
                if (LiveOwnerActions(again).Count > 0)
                {
                    await forge.EnsureLabelAsync(slug, OwnerActionLabel, OwnerActionColor, cancellationToken);
                    await forge.AddLabelAsync(slug, issue, OwnerActionLabel, cancellationToken);
                }
            }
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

    /// <summary>The time of the claim's latest activity: its <c>updated_at</c> and, only when it records a branch, that
    /// branch's last push and the newest <c>updated_at</c> of its pull requests (D4).</summary>
    public async Task<DateTimeOffset> ActivityAtAsync(string slug, Marker claim, CancellationToken cancellationToken) =>
        new[] { claim.UpdatedAt }.Concat(await BranchActivityAsync(slug, claim, cancellationToken)).Max();

    public static bool IsStale(DateTimeOffset activity, DateTimeOffset now) => now - activity >= StaleAfter;

    public static bool IsAbandoned(DateTimeOffset activity, DateTimeOffset now) => now - activity >= AbandonedAfter;

    /// <summary>Ends <paramref name="claim"/>, judged abandoned, when a fresh listing still shows it live with the body and
    /// <c>updated_at</c> it was judged at; the <c>end</c> (reason <c>abandoned</c>) is the commit point and
    /// <see cref="FinishAbandonedAsync"/> does the rest. True when this call ended the claim.</summary>
    public async Task<bool> ReleaseAbandonedAsync(string slug, BigInteger issue, Marker claim, CancellationToken cancellationToken)
    {
        var markers = await ForgeMarkers.ListMarkersAsync(forge, slug, issue, null, cancellationToken);
        var fresh = markers.FirstOrDefault(marker => marker.CommentId == claim.CommentId);
        if (fresh is null || !ForgeMarkers.IsLive(fresh, markers) || !Unchanged(fresh, claim))
        {
            return false;
        }

        await ForgeMarkers.EndAsync(forge, slug, issue, claim.CommentId, AbandonedReason, cancellationToken: cancellationToken);
        await FinishAbandonedAsync(slug, issue, await ForgeMarkers.ListMarkersAsync(forge, slug, issue, null, cancellationToken), cancellationToken);
        return true;
    }

    /// <summary>Finishes the release of every claim of the issue an <c>end</c> marker ended as abandoned and that carries no
    /// <c>released</c> field (an earlier try stopped after the <c>end</c>): its prompts are ended, <c>in-progress</c> is settled
    /// (a claim acquired since keeps it) and <c>released=abandoned</c> is written last, as the completion mark. Returns the claim
    /// ids finished, ascending, and a fresh listing when it finished any (else <paramref name="markers"/>).</summary>
    public async Task<(IReadOnlyList<BigInteger> Finished, IReadOnlyList<Marker> Markers)> FinishAbandonedAsync(
        string slug,
        BigInteger issue,
        IReadOnlyList<Marker> markers,
        CancellationToken cancellationToken)
    {
        static HashSet<BigInteger> Abandoned(IEnumerable<Marker> from) => from
            .Where(marker => marker.Kind == ForgeMarkers.EndKind
                && Field(marker, "reason") == AbandonedReason
                && Field(marker, "of") is { Length: > 0 } of
                && of.All(char.IsAsciiDigit))
            .Select(marker => BigInteger.Parse(Field(marker, "of")!, CultureInfo.InvariantCulture))
            .ToHashSet();

        var abandoned = Abandoned(markers);
        var pending = markers
            .Where(marker => marker.Kind == ClaimKind
                && Field(marker, "issue") == issue.ToString()
                && abandoned.Contains(marker.CommentId)
                && Field(marker, "released") is null)
            .OrderBy(marker => marker.CommentId)
            .ToList();
        if (pending.Count > 0)
        {
            // The end alone can be deleted, but the edit below cannot be undone: only an end of a trusted author is finished,
            // judged on one trusted listing taken when there is a claim to finish.
            var trusted = (await ForgeMarkers.ListMarkersAsync(forge, slug, issue, OwnerActionPrompt.Trusted, cancellationToken))
                .Select(marker => marker.CommentId)
                .ToHashSet();
            var byTrusted = Abandoned(markers.Where(marker => trusted.Contains(marker.CommentId)));
            pending = [.. pending.Where(marker => byTrusted.Contains(marker.CommentId))];
        }

        foreach (var claim in pending)
        {
            if ((await RetireOwnerActionsAsync(slug, issue, markers, claim.CommentId, "released", cancellationToken)).Count == 0)
            {
                await RetiredOwnerActionLabelAsync(slug, issue, markers, claim.CommentId, cancellationToken); // a retried release
            }

            await SettleInProgressAsync(slug, issue, null, cancellationToken);
            await ForgeMarkers.EditAsync(forge, slug, claim.CommentId, ForgeMarkers.WithFields(claim, [KeyValuePair.Create("released", AbandonedReason)]), cancellationToken);
        }

        if (pending.Count == 0)
        {
            return ([], markers);
        }

        return ([.. pending.Select(marker => marker.CommentId)], await ForgeMarkers.ListMarkersAsync(forge, slug, issue, null, cancellationToken));
    }

    // A stale claim asks nobody: ends every live stale-claim prompt posted before (D6, D10), the winner's `withdrawn`, another
    // claim's as RetireObsoleteAsync words it.
    private async Task WithdrawPromptsAsync(string slug, BigInteger issue, IReadOnlyList<Marker> markers, BigInteger winnerId, CancellationToken cancellationToken)
    {
        var gone = await RetireObsoleteAsync(slug, issue, markers, winnerId, cancellationToken);
        var rest = markers.Where(marker => !gone.Contains(marker.CommentId)).ToList();
        if ((await RetireOwnerActionsAsync(slug, issue, rest, winnerId, WithdrawnReason, cancellationToken)).Count == 0)
        {
            await RetiredOwnerActionLabelAsync(slug, issue, rest, winnerId, cancellationToken); // a retried withdrawal: its prompt is ended already
        }
    }

    private async Task<IReadOnlyList<DateTimeOffset>> BranchActivityAsync(string slug, Marker claim, CancellationToken cancellationToken)
    {
        if (Field(claim, "branch") is not { Length: > 0 } branch)
        {
            return [];
        }

        var push = await ForgeMarkers.LatestPushAsync(forge, slug, branch, cancellationToken);
        var pull = await ForgeMarkers.LatestPrEventAsync(forge, slug, branch, cancellationToken);
        return [.. new[] { push, pull }.OfType<DateTimeOffset>()];
    }

    private static ForgeClaimResult Result(
        ForgeClaimRequest request,
        string verdict,
        BigInteger? commentId = null,
        string? by = null,
        bool? labelRemoved = null,
        StatusReport? status = null,
        AcquireReport? acquire = null) =>
        new(request.Command, request.Repo, request.Issue, request.Holder, verdict, commentId, by, labelRemoved, status, acquire);

    // The release box, ticked, on a line after the marker's own (the box's text is all the line holds).
    [GeneratedRegex(@"\A[\s\x1c-\x1f]*[-*] \[[xX]\] Release this claim[\s\x1c-\x1f]*\z", RegexOptions.CultureInvariant)]
    private static partial Regex TickedBox();

    private static bool Ticked(Marker marker) => ForgeMarkers.Lines(marker.Body).Skip(1).Any(line => TickedBox().IsMatch(line));

    private static Marker? ClaimNamed(IReadOnlyList<Marker> markers, Marker ownerAction) =>
        markers.FirstOrDefault(marker => marker.Kind == ClaimKind && marker.CommentId.ToString() == Field(ownerAction, "claim"));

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

    /// <summary>Honours the ticked release boxes of the issue's live stale-claim <c>owner-action</c> markers (D6). Returns
    /// the markers to continue with (a fresh listing when anything was ended) and the claim ids released, ascending. The
    /// server clock is read at most once, and only when a ticked box exists.</summary>
    public async Task<(IReadOnlyList<Marker> Markers, IReadOnlyList<BigInteger> Released)> HonourTicksAsync(
        string slug,
        BigInteger issue,
        IReadOnlyList<Marker> markers,
        CancellationToken cancellationToken)
    {
        var ticked = LiveOwnerActions(markers)
            .Where(marker => Field(marker, "issue") == issue.ToString() && Field(marker, "reason") == "stale-claim" && Ticked(marker))
            .ToList();
        if (ticked.Count == 0)
        {
            return (markers, []);
        }

        DateTimeOffset? now = null;
        var released = new List<BigInteger>();

        // The named claim, the verdict and the branch activity judged. `early` is the claim as an earlier listing showed it
        // and its branch activity, read before `snapshot` was taken, so only the `updated_at` comparison follows `snapshot`.
        async Task<(Marker? Claim, string Verdict, IReadOnlyList<DateTimeOffset> Moments)> Judge(
            Marker ownerAction,
            IReadOnlyList<Marker> snapshot,
            (Marker Claim, IReadOnlyList<DateTimeOffset> Moments)? early = null)
        {
            var claim = ClaimNamed(snapshot, ownerAction);
            if (claim is null || released.Contains(claim.CommentId) || !ForgeMarkers.IsLive(claim, snapshot))
            {
                return (claim, "released", []);
            }

            now ??= await forge.ServerNowAsync(cancellationToken);
            IReadOnlyList<DateTimeOffset> moments;
            if (early is null)
            {
                moments = await BranchActivityAsync(slug, claim, cancellationToken);
            }
            else if (Field(claim, "branch") != Field(early.Value.Claim, "branch"))
            {
                return (claim, "renewed", []); // only a renewal since the earlier listing changes the branch
            }
            else
            {
                moments = early.Value.Moments;
            }

            var latest = new[] { claim.UpdatedAt }.Concat(moments).Max();
            return (claim, IsStale(latest, now.Value) ? "stale" : "renewed", moments);
        }

        static Marker? StillTicked(Marker ownerAction, IReadOnlyList<Marker> snapshot) =>
            LiveOwnerActions(snapshot).FirstOrDefault(marker => marker.CommentId == ownerAction.CommentId && Ticked(marker));

        foreach (var marker in ticked)
        {
            var current = StillTicked(marker, markers);
            if (current is null)
            {
                continue; // ended, or unticked, since the listing this loop started from
            }

            var (claim, verdict, moments) = await Judge(current, markers);
            if (verdict == "released"
                && claim is not null
                && !released.Contains(claim.CommentId)
                && FirstEnd(markers, claim.CommentId) is { } ended
                && Field(ended, "reason") == "owner-action")
            {
                // An earlier try ended the claim for this box and lost the rest (or its reply): finish that release, so the
                // claim reads released and the in-progress label is settled with the others.
                if (Field(claim, "released") is null)
                {
                    await ForgeMarkers.EditAsync(forge, slug, claim.CommentId, ForgeMarkers.WithFields(claim, [KeyValuePair.Create("released", "owner-action")]), cancellationToken);
                }

                await ForgeMarkers.EndAsync(forge, slug, issue, current.CommentId, "released", cancellationToken: cancellationToken);
                released.Add(claim.CommentId);
                continue;
            }

            if (verdict == "stale")
            {
                // The snapshot can be old: a renewal ends the box and moves the claim. The branch activity was read after
                // that snapshot; judge once more, on it and a fresh listing, immediately before the irreversible end of the
                // claim, so no forge read sits between that listing and the end.
                var early = (claim!, moments);
                markers = await ForgeMarkers.ListMarkersAsync(forge, slug, issue, null, cancellationToken);
                current = StillTicked(current, markers);
                if (current is null)
                {
                    continue;
                }

                (claim, verdict, _) = await Judge(current, markers, early);
            }

            if (verdict == "stale")
            {
                await ForgeMarkers.EndAsync(forge, slug, issue, claim!.CommentId, "owner-action", cancellationToken: cancellationToken);
                var edit = ForgeMarkers.WithFields(claim, [KeyValuePair.Create("released", "owner-action")]);
                await ForgeMarkers.EditAsync(forge, slug, claim.CommentId, edit, cancellationToken);
                await ForgeMarkers.EndAsync(forge, slug, issue, current.CommentId, "released", cancellationToken: cancellationToken);
                released.Add(claim.CommentId);
            }
            else
            {
                await ForgeMarkers.EndAsync(forge, slug, issue, current.CommentId, verdict, cancellationToken: cancellationToken);
            }
        }

        var again = await ForgeMarkers.ListMarkersAsync(forge, slug, issue, null, cancellationToken);
        if (released.Count > 0)
        {
            // Like release: a claim acquired between `again` and the removal gets its label back.
            (_, again) = await SettleInProgressAsync(slug, issue, again, cancellationToken);
        }

        if (LiveOwnerActions(again).Count == 0)
        {
            await forge.RemoveLabelAsync(slug, issue, OwnerActionLabel, cancellationToken);
        }

        return (again, [.. released.Order()]);
    }

    /// <summary>Ends every live stale-claim <c>owner-action</c> of the issue naming a claim other than <paramref name="keep"/>
    /// (D10). An <c>owner-action</c> of any other reason (a verify-pending prompt, say) is never ended here but still counts
    /// as live, and a marker with no <c>claim</c> field is never ended and still counts as live for the label. The reason is
    /// <c>renewed</c> when that claim is live in <paramref name="markers"/>, else <c>released</c>. When at least one was ended
    /// and no live <c>owner-action</c> of any reason remains, the label goes. Returns the ended ids, ascending.</summary>
    public async Task<IReadOnlyList<BigInteger>> RetireObsoleteAsync(
        string slug,
        BigInteger issue,
        IReadOnlyList<Marker> markers,
        BigInteger? keep,
        CancellationToken cancellationToken)
    {
        var live = LiveOwnerActions(markers);
        var kept = keep?.ToString();
        var obsolete = live
            .Where(marker => Field(marker, "reason") == "stale-claim" && Field(marker, "claim") is { } claim && claim != kept)
            .ToList();
        foreach (var marker in obsolete)
        {
            var claimLive = markers.Any(claim => claim.Kind == ClaimKind
                && claim.CommentId.ToString() == Field(marker, "claim")
                && ForgeMarkers.IsLive(claim, markers));
            await ForgeMarkers.EndAsync(forge, slug, issue, marker.CommentId, claimLive ? "renewed" : "released", cancellationToken: cancellationToken);
        }

        if (obsolete.Count > 0 && obsolete.Count == live.Count)
        {
            await forge.RemoveLabelAsync(slug, issue, OwnerActionLabel, cancellationToken);
        }

        return [.. obsolete.Select(marker => marker.CommentId).Order()];
    }

    // What a claim that records no process needs read from the forge before the caller's final listing: whether it is stale
    // (branch activity and server time, read now) and its worktree; null for any other.
    private async Task<(bool Stale, string? Worktree)?> ReadIdleAsync(string slug, Marker claim, WorktreeReport report, CancellationToken cancellationToken)
    {
        if (Field(claim, "pid") is not null)
        {
            return null;
        }

        return (IsStale(await ActivityAtAsync(slug, claim, cancellationToken), await forge.ServerNowAsync(cancellationToken)), report.Worktree);
    }

    // claim_takeover.qualifies, with the proof a claim that records no process also needs: 24 hours unrenewed (`read`, taken
    // before the final listing, else read now) and no live session in its worktree (read locally, last). The host's own
    // readings come first and the forge reads last, so a claim the host does not read gone costs none; a claim that records
    // a process needs neither.
    private async Task<bool> QualifiesAsync(string slug, Marker claim, CancellationToken cancellationToken, (bool Stale, string? Worktree)? read = null)
    {
        if (!ClaimTakeover.Qualifies(claim, host, () => true))
        {
            return false;
        }

        if (Field(claim, "pid") is not null)
        {
            return true;
        }

        var (stale, worktree) = read ?? await ReadIdleAsync(slug, claim, host.WorktreeReport(slug, Field(claim, "branch")), cancellationToken) ?? (false, null);
        var caller = host.Identity().GetValueOrDefault("session", "");
        return stale && !host.WorktreeHeld(worktree, caller);
    }

    private async Task MarkInProgressAsync(string slug, BigInteger issue, CancellationToken cancellationToken)
    {
        await forge.EnsureLabelAsync(slug, InProgress, InProgressColor, cancellationToken);
        await forge.AddLabelAsync(slug, issue, InProgress, cancellationToken);
    }

    private async Task<ForgeClaimOutcome> AcquireAsync(AcquireRequest request, CancellationToken cancellationToken)
    {
        var listed = await ForgeMarkers.ListMarkersAsync(forge, request.Repo, request.Issue, null, cancellationToken);
        var (honoured, freed) = await HonourTicksAsync(request.Repo, request.Issue, listed, cancellationToken);
        var (finished, markers) = await FinishAbandonedAsync(request.Repo, request.Issue, honoured, cancellationToken);
        return await AcquireFromAsync(request, markers, freed, finished, true, cancellationToken);
    }

    // `acquire` from `markers`. Where it would answer `held_by` it reads the server clock and, when the winner's own `updated_at`
    // is 72 hours old, its activity: an abandoned winner is released and the verb runs once more from a new listing, which judges
    // abandonment no more (`mayRelease`).
    private async Task<ForgeClaimOutcome> AcquireFromAsync(
        AcquireRequest request,
        IReadOnlyList<Marker> markers,
        IReadOnlyList<BigInteger> freed,
        IReadOnlyList<BigInteger> abandoned,
        bool mayRelease,
        CancellationToken cancellationToken)
    {
        var match = IssueMatch(request.Issue);
        var winner = ForgeMarkers.Contest(markers, ClaimKind, match).FirstOrDefault();
        TakeoverReport? takeover = null;
        if (winner is { } found)
        {
            var another = Field(found, "holder") != request.Holder;
            if (another && ClaimTakeover.HandoverEligible(found, host))
            {
                (winner, takeover, markers) = await HandOverAsync(request, found, match, cancellationToken);
            }
            else if (another && await QualifiesAsync(request.Repo, found, cancellationToken))
            {
                (winner, takeover, markers) = await TakeOverAsync(request, found, match, cancellationToken);
            }
            else if (!another)
            {
                (winner, takeover, markers) = await OwnTakeoverAsync(request, markers, found, match, cancellationToken);
            }
        }

        if (winner is null)
        {
            takeover ??= await ResumeTakeoverAsync(request, markers, cancellationToken);
            var written = await ForgeMarkers.WriteAsync(
                forge,
                request.Repo,
                request.Issue,
                ClaimKind,
                ClaimFields(request, takeover),
                $"Claimed by {request.Holder}.",
                match,
                cancellationToken: cancellationToken);
            if (written.Won)
            {
                await MarkInProgressAsync(request.Repo, request.Issue, cancellationToken);
                return new(Result(request, "acquired", written.OwnId, acquire: new(freed, abandoned, takeover)), ForgeClaimExit.Ok);
            }

            winner = written.Winner;
            if (winner is not null && Field(winner, "holder") == request.Holder)
            {
                if (takeover is not null && !RecordsTakeover(winner, takeover))
                {
                    takeover = null;
                }

                return new(Result(request, "already_held", winner.CommentId, acquire: new(freed, abandoned, takeover)), ForgeClaimExit.Ok);
            }

            return new(Result(request, "lost_to", winner?.CommentId, winner is null ? null : Field(winner, "holder"), acquire: new(freed, abandoned, null)), ForgeClaimExit.Contended);
        }

        if (Field(winner, "holder") == request.Holder)
        {
            await MarkInProgressAsync(request.Repo, request.Issue, cancellationToken);
            return new(Result(request, "already_held", winner.CommentId, acquire: new(freed, abandoned, takeover)), ForgeClaimExit.Ok);
        }

        if (mayRelease)
        {
            var now = await forge.ServerNowAsync(cancellationToken);
            if (now - winner.UpdatedAt >= AbandonedAfter && IsAbandoned(await ActivityAtAsync(request.Repo, winner, cancellationToken), now))
            {
                var released = await ReleaseAbandonedAsync(request.Repo, request.Issue, winner, cancellationToken);
                var again = await ForgeMarkers.ListMarkersAsync(forge, request.Repo, request.Issue, null, cancellationToken);
                return await AcquireFromAsync(request, again, freed, released ? [.. abandoned, winner.CommentId] : abandoned, false, cancellationToken);
            }
        }

        return new(Result(request, "held_by", winner.CommentId, Field(winner, "holder"), acquire: new(freed, abandoned, null)), ForgeClaimExit.Contended);
    }

    // Whether `claim` records this caller's session and sprint and the taken claim, as this caller's own would.
    private bool RecordsTakeover(Marker claim, TakeoverReport takeover)
    {
        var identity = host.Identity();
        return ClaimTakeover.IdentityKeys.All(key => Field(claim, key) == identity.GetValueOrDefault(key))
            && Field(claim, "took") == takeover.Claim.ToString();
    }

    private static bool Unchanged(Marker a, Marker b) => a.CommentId == b.CommentId && a.Body == b.Body && a.UpdatedAt == b.UpdatedAt;

    // The `end` marker of lowest comment id naming the claim.
    private static Marker? FirstEnd(IReadOnlyList<Marker> markers, BigInteger claimId) =>
        markers
            .Where(marker => marker.Kind == ForgeMarkers.EndKind && Field(marker, "of") == claimId.ToString())
            .OrderBy(marker => marker.CommentId)
            .FirstOrDefault();

    private static TakeoverReport ReportOf(Marker claim, WorktreeReport report, string? branch, string reason) =>
        new(claim.CommentId, Field(claim, "holder"), branch, report.Worktree, report.Uncommitted, reason == HandoverReason ? reason : null);

    // The branch the takeover found on `former`; an in-place one (`former` is `claim`) kept it in `tookbranch`.
    private static string? TakenBranch(Marker former, Marker claim)
    {
        var recorded = ReferenceEquals(former, claim) ? Field(claim, "tookbranch") : null;
        return recorded is not null ? (recorded == NoBranch ? null : recorded) : Field(former, "branch");
    }

    // The steps after the takeover's (or handover's) `end`; each is idempotent.
    private async Task<TakeoverReport> FinishTakeoverAsync(
        AcquireRequest request,
        IReadOnlyList<Marker> markers,
        Marker claim,
        WorktreeReport report,
        string reason,
        CancellationToken cancellationToken)
    {
        if (Field(claim, "released") is null)
        {
            await ForgeMarkers.EditAsync(forge, request.Repo, claim.CommentId, ForgeMarkers.WithFields(claim, [KeyValuePair.Create("released", reason)]), cancellationToken);
        }

        var retired = await RetireOwnerActionsAsync(request.Repo, request.Issue, markers, claim.CommentId, "released", cancellationToken);
        if (retired.Count == 0)
        {
            await RetiredOwnerActionLabelAsync(request.Repo, request.Issue, markers, claim.CommentId, cancellationToken);
        }

        return ReportOf(claim, report, Field(claim, "branch"), reason);
    }

    private async Task<(Marker? Winner, TakeoverReport? Takeover, IReadOnlyList<Marker> Markers)> TakeOverAsync(
        AcquireRequest request,
        Marker winner,
        IReadOnlyList<KeyValuePair<string, string>> match,
        CancellationToken cancellationToken)
    {
        // Nothing reads the forge between the fresh listing and the end.
        var report = host.WorktreeReport(request.Repo, Field(winner, "branch"));
        var read = await ReadIdleAsync(request.Repo, winner, report, cancellationToken);
        var markers = await ForgeMarkers.ListMarkersAsync(forge, request.Repo, request.Issue, null, cancellationToken);
        var fresh = ForgeMarkers.Contest(markers, ClaimKind, match).FirstOrDefault();
        if (fresh is null || !Unchanged(fresh, winner) || !await QualifiesAsync(request.Repo, fresh, cancellationToken, read))
        {
            return (fresh, null, markers);
        }

        var identity = host.Identity();
        request.Invocation.TakeoverReports[fresh.CommentId] = report;
        var endId = await ForgeMarkers.EndAsync(
            forge,
            request.Repo,
            request.Issue,
            fresh.CommentId,
            TakeoverReason,
            [KeyValuePair.Create("successor", identity["session"]), KeyValuePair.Create("sprint", identity["sprint"])],
            cancellationToken);
        var again = await ForgeMarkers.ListMarkersAsync(forge, request.Repo, request.Issue, null, cancellationToken);
        if (FirstEnd(again, fresh.CommentId) is not { } first || first.CommentId != endId)
        {
            return (ForgeMarkers.Contest(again, ClaimKind, match).FirstOrDefault(), null, again);
        }

        return (null, await FinishTakeoverAsync(request, again, fresh, report, TakeoverReason, cancellationToken), again);
    }

    private async Task<(Marker? Winner, TakeoverReport? Takeover, IReadOnlyList<Marker> Markers)> HandOverAsync(
        AcquireRequest request,
        Marker winner,
        IReadOnlyList<KeyValuePair<string, string>> match,
        CancellationToken cancellationToken)
    {
        // Nothing reads the forge between the fresh listing and the end.
        var report = host.WorktreeReport(request.Repo, Field(winner, "branch"));
        var markers = await ForgeMarkers.ListMarkersAsync(forge, request.Repo, request.Issue, null, cancellationToken);
        var fresh = ForgeMarkers.Contest(markers, ClaimKind, match).FirstOrDefault();
        if (fresh is null || !Unchanged(fresh, winner) || !ClaimTakeover.HandoverEligible(fresh, host))
        {
            return (fresh, null, markers);
        }

        var identity = host.Identity();
        request.Invocation.TakeoverReports[fresh.CommentId] = report;
        var endId = await ForgeMarkers.EndAsync(
            forge,
            request.Repo,
            request.Issue,
            fresh.CommentId,
            HandoverReason,
            [KeyValuePair.Create("successor", request.Holder), KeyValuePair.Create("sprint", identity["sprint"])],
            cancellationToken);
        var again = await ForgeMarkers.ListMarkersAsync(forge, request.Repo, request.Issue, null, cancellationToken);
        if (FirstEnd(again, fresh.CommentId) is not { } first || first.CommentId != endId)
        {
            return (ForgeMarkers.Contest(again, ClaimKind, match).FirstOrDefault(), null, again);
        }

        return (null, await FinishTakeoverAsync(request, again, fresh, report, HandoverReason, cancellationToken), again);
    }

    private static Marker? NewestClaim(IReadOnlyList<Marker> markers, BigInteger issue) =>
        markers
            .Where(marker => marker.Kind == ClaimKind && Field(marker, "issue") == issue.ToString())
            .OrderByDescending(marker => marker.CommentId)
            .FirstOrDefault();

    // The issue's newest claim when its first `end` is a takeover by this session and sprint.
    private static Marker? InterruptedTakeover(IReadOnlyList<Marker> markers, BigInteger issue, IReadOnlyDictionary<string, string> identity)
    {
        if (!identity.TryGetValue("session", out var session) || !identity.TryGetValue("sprint", out var sprint) || NewestClaim(markers, issue) is not { } newest)
        {
            return null;
        }

        return FirstEnd(markers, newest.CommentId) is { } first
            && Field(first, "reason") == TakeoverReason
            && Field(first, "successor") == session
            && Field(first, "sprint") == sprint
            ? newest
            : null;
    }

    // The issue's newest claim when its first `end` is a handover to this holder in this sprint.
    private static Marker? InterruptedHandover(IReadOnlyList<Marker> markers, BigInteger issue, string holder, IReadOnlyDictionary<string, string> identity)
    {
        if (NewestClaim(markers, issue) is not { } newest || !identity.TryGetValue("sprint", out var sprint))
        {
            return null;
        }

        return FirstEnd(markers, newest.CommentId) is { } first
            && Field(first, "reason") == HandoverReason
            && Field(first, "successor") == holder
            && Field(first, "sprint") == sprint
            ? newest
            : null;
    }

    private async Task<TakeoverReport?> ResumeTakeoverAsync(AcquireRequest request, IReadOnlyList<Marker> markers, CancellationToken cancellationToken)
    {
        var identity = host.Identity();
        var reason = TakeoverReason;
        var claim = InterruptedTakeover(markers, request.Issue, identity);
        if (claim is null)
        {
            claim = InterruptedHandover(markers, request.Issue, request.Holder, identity);
            reason = HandoverReason;
        }

        if (claim is null)
        {
            return null;
        }

        var report = request.Invocation.TakeoverReports.GetValueOrDefault(claim.CommentId) ?? host.WorktreeReport(request.Repo, Field(claim, "branch"));
        return await FinishTakeoverAsync(request, markers, claim, report, reason, cancellationToken);
    }

    // The winner to go on with, the report (null unless the caller's claim records a takeover) and the newest listing, for a
    // claim of the caller's own holder.
    private async Task<(Marker? Winner, TakeoverReport? Takeover, IReadOnlyList<Marker> Markers)> OwnTakeoverAsync(
        AcquireRequest request,
        IReadOnlyList<Marker> markers,
        Marker winner,
        IReadOnlyList<KeyValuePair<string, string>> match,
        CancellationToken cancellationToken)
    {
        var identity = host.Identity();
        if (!identity.TryGetValue("session", out var session))
        {
            return (winner, null, markers);
        }

        if (Field(winner, "session") == session && identity.TryGetValue("sprint", out var sprint) && Field(winner, "sprint") == sprint)
        {
            if (Field(winner, "took") is not { } took)
            {
                return (winner, null, markers);
            }

            var former = took == winner.CommentId.ToString()
                ? winner
                : markers.FirstOrDefault(marker => marker.Kind == ClaimKind && marker.CommentId.ToString() == took);
            if (former is null)
            {
                return (winner, null, markers);
            }

            var branch = TakenBranch(former, winner);
            var known = request.Invocation.TakeoverReports.GetValueOrDefault(former.CommentId) ?? host.WorktreeReport(request.Repo, branch);
            if (ReferenceEquals(former, winner)
                && request.Invocation.HandoffPrompts.GetValueOrDefault(winner.CommentId) is { Count: > 0 } ids
                && (await RetireOwnerActionsAsync(request.Repo, request.Issue, markers, winner.CommentId, "renewed", cancellationToken, ids)).Count == 0)
            {
                await RetiredOwnerActionLabelAsync(request.Repo, request.Issue, markers, winner.CommentId, cancellationToken);
            }

            // A claim taken in place was never ended; a replaced one was ended `handover` or `holder-gone`, and the first end says which.
            var reason = !ReferenceEquals(former, winner) && FirstEnd(markers, former.CommentId) is { } ended && Field(ended, "reason") == HandoverReason
                ? HandoverReason
                : TakeoverReason;
            return (winner, ReportOf(former, known, branch, reason), markers);
        }

        if (!await QualifiesAsync(request.Repo, winner, cancellationToken))
        {
            return (winner, null, markers);
        }

        var report = host.WorktreeReport(request.Repo, Field(winner, "branch"));
        var read = await ReadIdleAsync(request.Repo, winner, report, cancellationToken);
        var freshMarkers = await ForgeMarkers.ListMarkersAsync(forge, request.Repo, request.Issue, null, cancellationToken);
        var fresh = ForgeMarkers.Contest(freshMarkers, ClaimKind, match).FirstOrDefault();
        if (fresh is null || !Unchanged(fresh, winner) || !await QualifiesAsync(request.Repo, fresh, cancellationToken, read))
        {
            return (fresh, null, freshMarkers);
        }

        IReadOnlyList<BigInteger> prompts =
        [
            .. freshMarkers
                .Where(marker => marker.Kind == OwnerActionKind
                    && Field(marker, "claim") == fresh.CommentId.ToString()
                    && ForgeMarkers.IsLive(marker, freshMarkers))
                .Select(marker => marker.CommentId),
        ];
        request.Invocation.TakeoverReports[fresh.CommentId] = report;
        request.Invocation.HandoffPrompts[fresh.CommentId] = prompts;
        var fields = fresh.Fields.Where(pair => !CallerKeys.Contains(pair.Key)).ToList();
        Update(fields, CallerFields(identity, request.Holder));
        Update(fields, [KeyValuePair.Create("took", fresh.CommentId.ToString()), KeyValuePair.Create("tookbranch", Field(fresh, "branch") is { Length: > 0 } had ? had : NoBranch)]);
        await ForgeMarkers.EditAsync(forge, request.Repo, fresh.CommentId, ForgeMarkers.Rewritten(fresh, fields), cancellationToken);
        var again = await ForgeMarkers.ListMarkersAsync(forge, request.Repo, request.Issue, null, cancellationToken);
        var now = ForgeMarkers.Contest(again, ClaimKind, match).FirstOrDefault();
        if (now is null
            || now.CommentId != fresh.CommentId
            || Field(now, "session") != identity["session"]
            || Field(now, "sprint") != identity.GetValueOrDefault("sprint")
            || Field(now, "took") != fresh.CommentId.ToString())
        {
            return (now, null, again);
        }

        if (prompts.Count > 0 && (await RetireOwnerActionsAsync(request.Repo, request.Issue, again, fresh.CommentId, "renewed", cancellationToken, prompts)).Count == 0)
        {
            await RetiredOwnerActionLabelAsync(request.Repo, request.Issue, again, fresh.CommentId, cancellationToken);
        }

        return (now, ReportOf(fresh, report, Field(fresh, "branch"), TakeoverReason), again);
    }

    private List<KeyValuePair<string, string>> ClaimFields(AcquireRequest request, TakeoverReport? takeover)
    {
        List<KeyValuePair<string, string>> fields = [KeyValuePair.Create("issue", request.Issue.ToString()), KeyValuePair.Create("holder", request.Holder)];
        var branch = !string.IsNullOrEmpty(request.Branch) ? request.Branch : takeover?.Branch;
        if (!string.IsNullOrEmpty(branch))
        {
            fields.Add(KeyValuePair.Create("branch", branch));
        }

        Update(fields, CallerFields(host.Identity(), request.Holder));
        if (takeover is not null)
        {
            fields.Add(KeyValuePair.Create("took", takeover.Claim.ToString()));
        }

        return fields;
    }

    private async Task<ForgeClaimOutcome> StatusAsync(StatusRequest request, CancellationToken cancellationToken)
    {
        var listed = await ForgeMarkers.ListMarkersAsync(forge, request.Repo, request.Issue, null, cancellationToken);
        var (honoured, freed) = await HonourTicksAsync(request.Repo, request.Issue, listed, cancellationToken);
        var (abandoned, markers) = await FinishAbandonedAsync(request.Repo, request.Issue, honoured, cancellationToken);
        var mayRelease = true;
        while (true)
        {
            var held = ForgeMarkers.Contest(markers, ClaimKind, IssueMatch(request.Issue));
            var report = new StatusReport(freed, null, abandoned);
            if (held.Count == 0)
            {
                await RetireObsoleteAsync(request.Repo, request.Issue, markers, null, cancellationToken);
                return new(Result(request, "free", status: report), ForgeClaimExit.Ok);
            }

            var winner = held[0];
            var holder = Field(winner, "holder");
            var activity = await ActivityAtAsync(request.Repo, winner, cancellationToken);
            var now = await forge.ServerNowAsync(cancellationToken);
            var mine = holder == request.Holder;
            if (mayRelease && !mine && IsAbandoned(activity, now))
            {
                if (await ReleaseAbandonedAsync(request.Repo, request.Issue, winner, cancellationToken))
                {
                    abandoned = [.. abandoned, winner.CommentId];
                }

                markers = await ForgeMarkers.ListMarkersAsync(forge, request.Repo, request.Issue, null, cancellationToken);
                mayRelease = false;
                continue;
            }

            report = report with { ActivityAt = activity.UtcDateTime.ToString("yyyy-MM-dd'T'HH:mm:ss'Z'", CultureInfo.InvariantCulture) };
            if (!mine && await QualifiesAsync(request.Repo, winner, cancellationToken))
            {
                await WithdrawPromptsAsync(request.Repo, request.Issue, markers, winner.CommentId, cancellationToken);
                return new(Result(request, "takeover-eligible", winner.CommentId, holder, status: report), ForgeClaimExit.Ok);
            }

            if (!IsStale(activity, now))
            {
                await RetireObsoleteAsync(request.Repo, request.Issue, markers, null, cancellationToken);
                return new(Result(request, "held_by", winner.CommentId, holder, status: report), ForgeClaimExit.Ok);
            }

            await WithdrawPromptsAsync(request.Repo, request.Issue, markers, winner.CommentId, cancellationToken);
            return new(Result(request, "stale", winner.CommentId, holder, status: report), ForgeClaimExit.Ok);
        }
    }
}
