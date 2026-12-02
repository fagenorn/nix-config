using global::System.Globalization;
using global::System.Numerics;
using global::System.Text;
using global::System.Text.Json;
using global::System.Text.RegularExpressions;
using AgentTools.System;

namespace AgentTools.Claims;

/// <summary>The git-ref primitives of <c>agent_tools.claims.forge_markers</c>: the reads and the create, in the argv shapes
/// of the Python module.</summary>
public static partial class ForgeMarkers
{
    /// <summary>The oid that names no object: a compare-and-swap to it deletes the ref.</summary>
    public const string ZeroOid = "0000000000000000000000000000000000000000";

    /// <summary>The compare-and-swap mutation: it moves the ref only while it still points at <c>$before</c>.</summary>
    public const string UpdateRefs =
        "mutation($repositoryId: ID!, $name: GitRefname!, $before: GitObjectID!, $after: GitObjectID!) "
        + "{ updateRefs(input: {repositoryId: $repositoryId, refUpdates: [{name: $name, beforeOid: $before, afterOid: $after, force: true}]}) "
        + "{ clientMutationId } }";

    /// <summary>The sha a full ref name (<c>refs/...</c>) points at; null when HTTP 404 says it is absent.</summary>
    public static async Task<string?> ReadRefAsync(Forge forge, string slug, string reference, CancellationToken cancellationToken)
    {
        var path = $"repos/{slug}/git/ref/{Quoted(reference.RemovePrefix("refs/"))}";
        if (await forge.GetAllowingAsync(path, [404], cancellationToken) is not { } payload || payload.ValueKind == JsonValueKind.Null)
        {
            return null; // as Python: HTTP 404 and a JSON null answer both read as absent
        }

        var sha = payload.ValueKind == JsonValueKind.Object ? ObjectSha(payload) : null;
        if (payload.ValueKind != JsonValueKind.Object
            || Member(payload, "ref") is not { ValueKind: JsonValueKind.String } named
            || JsonText.String(named) != reference
            || sha is null)
        {
            throw new ForgeError("payload_invalid", $"ref payload for {reference}");
        }

        return sha;
    }

    /// <summary>Every ref whose full name starts with <paramref name="prefix"/> (<c>refs/...</c>), name to sha. The forge
    /// answers the listing whole, so it is asked without a trailing slash and the answer is filtered by the prefix here.</summary>
    public static async Task<IReadOnlyDictionary<string, string>> MatchingRefsAsync(
        Forge forge,
        string slug,
        string prefix,
        CancellationToken cancellationToken)
    {
        var asked = Quoted(prefix.RemovePrefix("refs/").TrimEnd('/'));
        var payload = await forge.GetAsync($"repos/{slug}/git/matching-refs/{asked}", cancellationToken);
        var refs = new Dictionary<string, string>();
        if (payload.ValueKind != JsonValueKind.Array)
        {
            throw Invalid($"matching refs payload for {prefix}");
        }

        foreach (var item in payload.EnumerateArray())
        {
            var sha = item.ValueKind == JsonValueKind.Object ? ObjectSha(item) : null;
            if (item.ValueKind != JsonValueKind.Object || Member(item, "ref") is not { ValueKind: JsonValueKind.String } named || sha is null)
            {
                throw Invalid($"matching refs payload for {prefix}");
            }

            var name = JsonText.String(named)!;
            if (name.StartsWith(prefix, StringComparison.Ordinal))
            {
                refs[name] = sha;
            }
        }

        return refs;
    }

    /// <summary>Creates the ref at <paramref name="sha"/>: true when created, false on HTTP 422 (re-read to learn why).</summary>
    public static Task<bool> CreateRefAsync(Forge forge, string slug, string reference, string sha, CancellationToken cancellationToken) =>
        forge.PostAllowingAsync($"repos/{slug}/git/refs", RefFields(reference, sha), [422], cancellationToken);

    /// <summary>Creates the ref at <paramref name="sha"/>: null when created, else the forge's failure. As the compare-and-swap,
    /// a <c>gh_timeout</c> or <c>gh_failed</c> is returned, not thrown, so the caller re-reads the ref to learn whether the
    /// write applied; <c>gh_missing</c> throws.</summary>
    public static async Task<ForgeError?> TryCreateRefAsync(
        Forge forge,
        string slug,
        string reference,
        string sha,
        CancellationToken cancellationToken)
    {
        try
        {
            await forge.PostAllowingAsync($"repos/{slug}/git/refs", RefFields(reference, sha), [], cancellationToken);
        }
        catch (ForgeError error) when (error.Code is "gh_timeout" or "gh_failed")
        {
            return error;
        }

        return null;
    }

    /// <summary>Moves <paramref name="reference"/> from <paramref name="before"/> to <paramref name="after"/> (<see cref="ZeroOid"/>
    /// deletes) through <c>updateRefs</c>. Null means gh reported the swap applied. Any other outcome returns its failure
    /// (<c>gh_timeout</c> or <c>gh_failed</c>, its transport class kept) without throwing: a failed swap, a timeout and a
    /// swap that applied while reporting failure look alike, so the caller re-reads the ref. <c>gh_missing</c> and
    /// <c>payload_invalid</c> throw. A ref is never deleted through REST.</summary>
    public static async Task<ForgeError?> CasRefAsync(
        Forge forge,
        string slug,
        string repositoryId,
        string reference,
        string before,
        string after,
        CancellationToken cancellationToken)
    {
        JsonElement payload;
        try
        {
            payload = await forge.GraphQlAsync(
                UpdateRefs,
                [
                    KeyValuePair.Create("repositoryId", repositoryId),
                    KeyValuePair.Create("name", reference),
                    KeyValuePair.Create("before", before),
                    KeyValuePair.Create("after", after),
                ],
                cancellationToken);
        }
        catch (ForgeError error) when (error.Code is "gh_timeout" or "gh_failed")
        {
            return error;
        }

        var applied = payload.ValueKind == JsonValueKind.Object
            && Member(payload, "errors") is null
            && Member(payload, "data") is { ValueKind: JsonValueKind.Object } data
            && Member(data, "updateRefs") is { ValueKind: not JsonValueKind.Null };
        return applied ? null : new ForgeError("gh_failed", "updateRefs reported no update");
    }

    /// <summary>The first parent of commit <paramref name="sha"/>; null for a root commit.</summary>
    public static async Task<string?> CommitParentAsync(Forge forge, string slug, string sha, CancellationToken cancellationToken)
    {
        var payload = await forge.GetAsync($"repos/{slug}/git/commits/{sha}", cancellationToken);
        if (payload.ValueKind != JsonValueKind.Object || Member(payload, "parents") is not { ValueKind: JsonValueKind.Array } parents)
        {
            throw Invalid($"commit payload for {sha}");
        }

        if (parents.GetArrayLength() == 0)
        {
            return null;
        }

        var first = parents[0];
        if (first.ValueKind != JsonValueKind.Object
            || Member(first, "sha") is not { ValueKind: JsonValueKind.String } parent
            || !Oid().IsMatch(JsonText.String(parent)!))
        {
            throw Invalid($"commit payload for {sha}");
        }

        return JsonText.String(parent);
    }

    public static async Task<string> RepoNodeIdAsync(Forge forge, string slug, CancellationToken cancellationToken)
    {
        var nodeId = (await forge.JqAsync($"repos/{slug}", ".node_id", cancellationToken)).Trim();
        return NodeId().IsMatch(nodeId) ? nodeId : throw Invalid("repository node id");
    }

    public static async Task<string> DefaultBranchAsync(Forge forge, string slug, CancellationToken cancellationToken)
    {
        var branch = (await forge.JqAsync($"repos/{slug}", ".default_branch", cancellationToken)).Trim();
        return branch.Length == 0 || branch == "null" ? throw Invalid("repository default branch") : branch;
    }

    /// <summary>Pull request <paramref name="number"/> is open; false when it is closed, merged or (HTTP 404) not there.</summary>
    public static async Task<bool> PullOpenAsync(Forge forge, string slug, BigInteger number, CancellationToken cancellationToken)
    {
        var path = string.Create(CultureInfo.InvariantCulture, $"repos/{slug}/pulls/{number}");
        if (await forge.GetAllowingAsync(path, [404], cancellationToken) is not { } payload || payload.ValueKind == JsonValueKind.Null)
        {
            return false;
        }

        var state = payload.ValueKind == JsonValueKind.Object && Member(payload, "state") is { ValueKind: JsonValueKind.String } text
            ? JsonText.String(text)
            : null;
        return state is "open" or "closed"
            ? state == "open"
            : throw Invalid(string.Create(CultureInfo.InvariantCulture, $"pull request payload for {number}"));
    }

    private static ForgeError Invalid(string detail) => new("payload_invalid", detail);

    private static string RemovePrefix(this string text, string prefix) =>
        text.StartsWith(prefix, StringComparison.Ordinal) ? text[prefix.Length..] : text;

    private static IReadOnlyList<KeyValuePair<string, string>> RefFields(string reference, string sha) =>
        [KeyValuePair.Create("ref", reference), KeyValuePair.Create("sha", sha)];

    // The sha of an item's `object`, when it is a 40-hex string.
    private static string? ObjectSha(JsonElement item)
    {
        var sha = Member(item, "object") is { ValueKind: JsonValueKind.Object } found ? Member(found, "sha") : null;
        return sha is { ValueKind: JsonValueKind.String } text && Oid().IsMatch(JsonText.String(text)!) ? JsonText.String(text) : null;
    }

    // Python's urllib.parse.quote(text, safe='/'): the unreserved characters and '/' stay, every other UTF-8 byte is %XX.
    private static string Quoted(string text)
    {
        var quoted = new StringBuilder();
        foreach (var value in Encoding.UTF8.GetBytes(text))
        {
            var character = (char)value;
            if (char.IsAsciiLetterOrDigit(character) || character is '_' or '.' or '-' or '~' or '/')
            {
                quoted.Append(character);
            }
            else
            {
                quoted.Append('%').Append(value.ToString("X2", CultureInfo.InvariantCulture));
            }
        }

        return quoted.ToString();
    }

    [GeneratedRegex(@"\A[0-9a-f]{40}\z", RegexOptions.CultureInvariant)]
    private static partial Regex Oid();

    [GeneratedRegex(@"\A[A-Za-z0-9_=-]+\z", RegexOptions.CultureInvariant)]
    private static partial Regex NodeId();
}
