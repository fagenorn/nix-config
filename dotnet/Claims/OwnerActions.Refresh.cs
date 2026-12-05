using global::System.Numerics;
using global::System.Text.Json;
using AgentTools.ProjectContract;
using AgentTools.System;

namespace AgentTools.Claims;

/// <summary>The refresh of owner_actions.py (P4b, P5, P6): one GraphQL search per repository, followed page by page,
/// counted by each item's current labels, and published only when complete.</summary>
public static partial class OwnerActions
{
    public const int MaxPages = 10;

    private const string OwnerActionLabel = "owner-action";
    private const string OwnerActionColor = "D93F0B";
    private const string AnsweredLabel = "owner-answered";

    private static readonly string[] Counted = [OwnerActionLabel, "agent:human-required"];

    /// <summary>The search, byte for byte as the Python's <c>QUERY</c>.</summary>
    public const string Query = """
        query($owner: String!, $name: String!, $search: String!, $after: String) {
          repository(owner: $owner, name: $name) { label(name: "owner-action") { name } }
          search(query: $search, type: ISSUE, first: 100, after: $after) {
            issueCount
            pageInfo { hasNextPage endCursor }
            nodes {
              ... on Issue {
                labels(first: 100) { totalCount nodes { name } }
                timelineItems(itemTypes: [LABELED_EVENT], last: 100) { totalCount nodes { ... on LabeledEvent { createdAt label { name } } } }
              }
              ... on PullRequest {
                labels(first: 100) { totalCount nodes { name } }
                timelineItems(itemTypes: [LABELED_EVENT], last: 100) { totalCount nodes { ... on LabeledEvent { createdAt label { name } } } }
              }
            }
          }
        }
        """;

    /// <summary>The slugs of every registered project's checkout; unresolvable entries are skipped. A corrupt registry propagates.</summary>
    public static IReadOnlySet<string> FleetSlugs() =>
        AgentPlatform.ReadRegistry().Select(entry => GitHubRemote.CheckoutSlug(entry.Root)).OfType<string>().ToHashSet(StringComparer.Ordinal);

    /// <summary>Counts the open owner-only items of <paramref name="slug"/> and writes the cache entry. Nothing is written,
    /// and no label created, unless every page was read and checked; a refusal is a <see cref="ForgeError"/>.</summary>
    public static async Task<OwnerActionsEntry> RefreshAsync(Forge forge, string slug, CancellationToken cancellationToken)
    {
        var nodes = new List<JsonElement>();
        var labelMissing = false;
        BigInteger issueCount = 0;
        string? cursor = null;
        var seen = new HashSet<string>(StringComparer.Ordinal);
        for (var page = 1; page <= MaxPages; page++)
        {
            var data = await forge.GraphQlAsync(Query, Variables(slug, cursor), cancellationToken);
            var (pageNodes, info, count) = Page(data);
            nodes.AddRange(pageNodes);
            issueCount = count;
            if (page == 1)
            {
                var repository = Member(Member(data, "data")!.Value, "repository");
                labelMissing = repository is { ValueKind: JsonValueKind.Object } && (Member(repository.Value, "label") is null or { ValueKind: JsonValueKind.Null });
            }

            if (!Member(info, "hasNextPage")!.Value.GetBoolean())
            {
                break;
            }

            cursor = Member(info, "endCursor") is { ValueKind: JsonValueKind.String } end ? end.GetString() : null;
            if (string.IsNullOrEmpty(cursor) || !seen.Add(cursor))
            {
                throw Invalid("search page has a missing or repeated endCursor");
            }

            if (page == MaxPages)
            {
                throw new ForgeError("payload_incomplete", $"search still has pages after {MaxPages}");
            }
        }

        if (nodes.Count < issueCount)
        {
            throw new ForgeError("payload_incomplete", $"search returned {nodes.Count} of {issueCount} matches");
        }

        BigInteger needs = 0;
        BigInteger answered = 0;
        string? oldest = null;
        double? oldestAt = null;
        foreach (var node in nodes.Where(node => node.ValueKind == JsonValueKind.Object))
        {
            var (kind, time) = Item(node);
            if (kind == "answered")
            {
                answered++;
            }

            if (kind != "needs")
            {
                continue;
            }

            needs++;
            if (time is not null && (oldestAt is null || Instant(time)!.Value < oldestAt))
            {
                oldest = time;
                oldestAt = Instant(time);
            }
        }

        if (labelMissing)
        {
            await forge.EnsureLabelAsync(slug, OwnerActionLabel, OwnerActionColor, cancellationToken);
        }

        WriteEntry(slug, needs, oldest, answered);
        return new OwnerActionsEntry(slug, needs, oldest, answered);
    }

    /// <summary>The <c>-f</c> variables of one search page, in Python's order; <c>after</c> only from the second page on.</summary>
    private static List<KeyValuePair<string, string>> Variables(string slug, string? after)
    {
        var slash = slug.IndexOf('/', StringComparison.Ordinal);
        List<KeyValuePair<string, string>> variables =
        [
            new("owner", slug[..slash]),
            new("name", slug[(slash + 1)..]),
            new("search", $"repo:{slug} is:open label:{string.Join(',', [.. Counted, AnsweredLabel])}"),
        ];
        if (!string.IsNullOrEmpty(after))
        {
            variables.Add(new("after", after));
        }

        return variables;
    }

    private static ForgeError Invalid(string detail) => new("payload_invalid", detail);

    /// <summary>The last member named <paramref name="name"/>, as Python's dict keeps a repeated key; null when absent.</summary>
    private static JsonElement? Member(JsonElement element, string name)
    {
        JsonElement? found = null;
        if (element.ValueKind == JsonValueKind.Object)
        {
            foreach (var property in element.EnumerateObject())
            {
                if (property.NameEquals(name))
                {
                    found = property.Value;
                }
            }
        }

        return found;
    }

    private static BigInteger Total(JsonElement connection, string what, string field = "totalCount") =>
        Member(connection, field) is { } value && Integer(value) is { Sign: >= 0 } total
            ? total
            : throw Invalid($"{what}.{field} is not a non-negative integer");

    /// <summary>The nodes, pageInfo and issueCount of one search answer.</summary>
    private static (List<JsonElement> Nodes, JsonElement Info, BigInteger Count) Page(JsonElement data)
    {
        var search = Member(data, "data") is { ValueKind: JsonValueKind.Object } body ? Member(body, "search") : null;
        if (search is not { ValueKind: JsonValueKind.Object } found
            || Member(found, "nodes") is not { ValueKind: JsonValueKind.Array } nodes
            || Member(found, "pageInfo") is not { ValueKind: JsonValueKind.Object } info)
        {
            throw Invalid("search page has an unexpected shape");
        }

        if (Member(info, "hasNextPage") is not { ValueKind: JsonValueKind.True or JsonValueKind.False })
        {
            throw Invalid("search pageInfo.hasNextPage is not a boolean");
        }

        return ([.. nodes.EnumerateArray()], info, Total(found, "search", "issueCount"));
    }

    private static List<JsonElement> Connection(JsonElement node, string field, out JsonElement connection)
    {
        if (Member(node, field) is not { ValueKind: JsonValueKind.Object } found
            || Member(found, "nodes") is not { ValueKind: JsonValueKind.Array } nodes)
        {
            throw Invalid($"search node {field} is not a connection");
        }

        connection = found;
        return [.. nodes.EnumerateArray()];
    }

    /// <summary>The search node's class (P5: "needs", "answered" or null) and its time (P4); a truncated connection refuses.</summary>
    private static (string? Kind, string? Time) Item(JsonElement node)
    {
        var labelNodes = Connection(node, "labels", out var labels);
        if (Total(labels, "labels") > labelNodes.Count)
        {
            throw new ForgeError("payload_incomplete", "an item's labels are truncated");
        }

        var events = Connection(node, "timelineItems", out var timeline);
        var total = Total(timeline, "timelineItems");
        var names = labelNodes
            .Select(label => Member(label, "name"))
            .Where(name => name is { ValueKind: JsonValueKind.String })
            .Select(name => JsonText.String(name!.Value)!)
            .ToHashSet(StringComparer.Ordinal);
        var times = new List<string>();
        foreach (var counted in Counted.Where(names.Contains))
        {
            string? latest = null;
            foreach (var @event in events)
            {
                if (Member(@event, "createdAt") is not { ValueKind: JsonValueKind.String } createdAt)
                {
                    continue;
                }

                if (Member(@event, "label") is { ValueKind: JsonValueKind.Object } label
                    && Member(label, "name") is { ValueKind: JsonValueKind.String } name && JsonText.String(name) == counted)
                {
                    var at = JsonText.String(createdAt)!;
                    if (Instant(at) is null)
                    {
                        throw Invalid($"label event createdAt is not an ISO 8601 instant: {PythonRepr.Of(at)}");
                    }

                    latest = at;
                }
            }

            if (latest is not null)
            {
                times.Add(latest);
            }
            else if (total > events.Count)
            {
                throw new ForgeError("payload_incomplete", "an item's label events are truncated");
            }
        }

        var kind = names.Overlaps(Counted) ? "needs" : names.Contains(AnsweredLabel) ? "answered" : null;
        return (kind, times.Count == 0 ? null : times.MinBy(time => Instant(time)!.Value));
    }
}
