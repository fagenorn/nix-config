using global::System.Text.Json;
using AgentTools.System;

namespace AgentTools.Claims;

/// <summary>The pull-request readers of <c>agent_tools.claims.forge_markers</c>, in the argv shapes of the Python module.</summary>
public static partial class ForgeMarkers
{
    /// <summary>The pull requests the forge associates with commit <paramref name="sha"/>. GitHub lists only the open ones for a
    /// commit outside the default branch and only the merged ones for a commit on it, so a squash-merged, rebase-merged
    /// or closed holder is not found here.</summary>
    public static async Task<IReadOnlyList<Pull>> CommitPullsAsync(Forge forge, string slug, string sha, CancellationToken cancellationToken) =>
        await PullsAsync(forge, $"repos/{slug}/commits/{sha}/pulls?per_page=100", "commit pulls are not an array", cancellationToken);

    /// <summary>The pull requests, open or closed, whose head is <paramref name="branch"/> of this repository at
    /// <paramref name="sha"/>, whatever their base. One page: the 100 most recently updated pull requests headed by the branch;
    /// the same-repo filter drops a same-owner fork's branch of that name.</summary>
    public static async Task<IReadOnlyList<Pull>> PullsFromAsync(
        Forge forge,
        string slug,
        string branch,
        string sha,
        CancellationToken cancellationToken)
    {
        var pulls = await PullsAsync(
            forge,
            $"repos/{slug}/pulls?state=all&head={Quoted(Owner(slug))}:{Quoted(branch)}&sort=updated&direction=desc&per_page=100",
            "branch pulls are not an array",
            cancellationToken);
        return [.. pulls.Where(pull => pull.HeadSha == sha && pull.HeadRef == branch && pull.SameRepo)];
    }

    /// <summary>The open pull requests whose head is <paramref name="branch"/> of this repository, whatever their base and head sha.</summary>
    public static async Task<IReadOnlyList<Pull>> OpenPullsFromAsync(Forge forge, string slug, string branch, CancellationToken cancellationToken)
    {
        var pulls = await PullsAsync(
            forge,
            $"repos/{slug}/pulls?state=open&head={Quoted(Owner(slug))}:{Quoted(branch)}&per_page=100",
            "open branch pulls are not an array",
            cancellationToken);
        return [.. pulls.Where(pull => pull.State == "open" && pull.HeadRef == branch && pull.SameRepo)];
    }

    private static string Owner(string slug) => slug.Split('/', 2)[0];

    // One listing as pulls, every entry checked before any is kept.
    private static async Task<List<Pull>> PullsAsync(Forge forge, string path, string notAnArray, CancellationToken cancellationToken)
    {
        var payload = await forge.GetAsync(path, cancellationToken);
        return payload.ValueKind == JsonValueKind.Array
            ? [.. payload.EnumerateArray().Select(ParsePull)]
            : throw Invalid(notAnArray);
    }

    // Python's _pull: a strict entry, else payload_invalid. A missing or null merged_at is not merged.
    private static Pull ParsePull(JsonElement item)
    {
        var baseSide = Side(item, "base");
        var headSide = Side(item, "head");
        var number = item.ValueKind == JsonValueKind.Object ? Integer(Member(item, "number")) : null;
        var state = item.ValueKind == JsonValueKind.Object ? Text(Member(item, "state")) : null;
        var baseRef = Text(baseSide is { } b ? Member(b, "ref") : null);
        var headRef = Text(headSide is { } h ? Member(h, "ref") : null);
        var headSha = Text(headSide is { } s ? Member(s, "sha") : null);
        if (number is not { } id || state is not ("open" or "closed") || baseRef is null || headRef is null || headSha is null)
        {
            throw Invalid("pull entry");
        }

        var names = new[] { baseSide, headSide }.Select(side => side is { } found ? Text(Repository(found)) : null).ToArray();
        var merged = Member(item, "merged_at") is { ValueKind: not JsonValueKind.Null };
        return new Pull(id, state, merged, baseRef, headRef, headSha, names[0] is not null && names[0] == names[1]);
    }

    private static JsonElement? Side(JsonElement item, string name) =>
        item.ValueKind == JsonValueKind.Object && Member(item, name) is { ValueKind: JsonValueKind.Object } side ? side : null;

    private static JsonElement? Repository(JsonElement side) =>
        Member(side, "repo") is { ValueKind: JsonValueKind.Object } repo ? Member(repo, "full_name") : null;

    private static string? Text(JsonElement? value) => value is { ValueKind: JsonValueKind.String } text ? JsonText.String(text) : null;
}
