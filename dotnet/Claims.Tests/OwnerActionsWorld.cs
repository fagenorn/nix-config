using global::System.Text;
using global::System.Text.Json;
using global::System.Text.Json.Nodes;
using AgentTools.ProjectContract;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;

namespace AgentTools.Claims.Tests;

/// <summary>The scratch of the owner-actions tests, as <c>Scratch</c> of tests/test_owner_actions.py: HOME at a fresh
/// temporary directory, restored and deleted on dispose. HOME is the process's, so every class that uses this world
/// joins <see cref="Name"/>, whose members xUnit runs one at a time.</summary>
public sealed class OwnerActionsWorld : IDisposable
{
    public const string Name = "owner-actions HOME";
    public const string Slug = "octo/widgets";
    public const string Other = "octo/gadgets";

    private readonly string? previousHome = Environment.GetEnvironmentVariable("HOME");

    public OwnerActionsWorld()
    {
        Root = Directory.CreateTempSubdirectory("owner-actions-").FullName;
        Home = Path.Combine(Root, "home");
        Directory.CreateDirectory(Home);
        Environment.SetEnvironmentVariable("HOME", Home);
    }

    /// <summary>The search of tests/test_owner_actions.py's <c>QUERY</c>, spelled out here and not read from the code under test.</summary>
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

    /// <summary>The <c>gh</c> the refresh talks to: argv-keyed answers, every call recorded.</summary>
    public InMemoryGh Gh { get; } = new();

    public Forge Forge => new(Gh, NullLogger<Forge>.Instance);

    public string Root { get; }

    public string Home { get; }

    /// <summary>The cache entry of <paramref name="slug"/>, where <see cref="OwnerActions.CachePath"/> says it lies.</summary>
    public string Entry(string slug = Slug) => OwnerActions.CachePath(slug);

    /// <summary>Writes <paramref name="text"/> as the cache entry of <paramref name="slug"/>.</summary>
    public void WriteEntryText(string text, string slug = Slug)
    {
        var path = Entry(slug);
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        File.WriteAllText(path, text);
    }

    /// <summary>The argv of one search page: the query, then the variables in the order of Python's <c>search_argv</c>.</summary>
    public static IReadOnlyList<string> Search(string slug = Slug, string? after = null)
    {
        var parts = slug.Split('/', 2);
        List<string> argv =
        [
            "api", "graphql", "-f", $"query={Query}", "-f", $"owner={parts[0]}", "-f", $"name={parts[1]}",
            "-f", $"search=repo:{slug} is:open label:owner-action,agent:human-required,owner-answered",
        ];
        if (after is not null)
        {
            argv.AddRange(["-f", $"after={after}"]);
        }

        return argv;
    }

    /// <summary>The call that creates the label, as the forge-claim ports spell it.</summary>
    public static IReadOnlyList<string> CreateOwnerActionLabel(string slug = Slug) =>
        ["api", "-X", "POST", $"repos/{slug}/labels", "-f", "name=owner-action", "-f", "color=D93F0B"];

    /// <summary>A search node: its current labels, and (label, createdAt) LabeledEvents in timeline order. The totals
    /// default to complete connections.</summary>
    public static JsonObject Node(
        string[] labels,
        (string Label, string At)[]? events = null,
        JsonNode? labelTotal = null,
        JsonNode? eventTotal = null)
    {
        events ??= [];
        return new JsonObject
        {
            ["labels"] = new JsonObject
            {
                ["totalCount"] = labelTotal ?? labels.Length,
                ["nodes"] = new JsonArray([.. labels.Select(name => (JsonNode)new JsonObject { ["name"] = name })]),
            },
            ["timelineItems"] = new JsonObject
            {
                ["totalCount"] = eventTotal ?? events.Length,
                ["nodes"] = new JsonArray([.. events.Select(e => (JsonNode)new JsonObject
                {
                    ["createdAt"] = e.At,
                    ["label"] = new JsonObject { ["name"] = e.Label },
                })]),
            },
        };
    }

    /// <summary>One search page; <paramref name="total"/> is the search's issueCount, the number of nodes when omitted.</summary>
    public static JsonObject Answer(
        IEnumerable<JsonObject> nodes,
        bool labelExists = true,
        string? nextCursor = null,
        int? total = null)
    {
        var list = nodes.ToList();
        return new JsonObject
        {
            ["data"] = new JsonObject
            {
                ["repository"] = new JsonObject { ["label"] = labelExists ? new JsonObject { ["name"] = "owner-action" } : null },
                ["search"] = new JsonObject
                {
                    ["issueCount"] = total ?? list.Count,
                    ["pageInfo"] = new JsonObject { ["hasNextPage"] = nextCursor is not null, ["endCursor"] = nextCursor },
                    ["nodes"] = new JsonArray([.. list.Select(node => (JsonNode)node)]),
                },
            },
        };
    }

    /// <summary>Makes <paramref name="argv"/> answer <paramref name="payload"/> with exit 0.</summary>
    public void Respond(IReadOnlyList<string> argv, JsonNode payload) => Gh.Respond(argv, stdout: payload.ToJsonString());

    /// <summary>A plain checkout at <paramref name="root"/>: a <c>.git/config</c> whose origin names <paramref name="slug"/> on github.com
    /// (no remote at all for null), as tests/forge_world.py's <c>checkout</c>.</summary>
    public static string Checkout(string root, string? slug)
    {
        Directory.CreateDirectory(Path.Combine(root, ".git"));
        var lines = new List<string> { "[core]", "\tbare = false" };
        if (slug is not null)
        {
            lines.AddRange(["[remote \"origin\"]", $"\turl = git@github.com:{slug}.git", "\tfetch = +refs/heads/*:refs/remotes/origin/*"]);
        }

        File.WriteAllText(Path.Combine(root, ".git", "config"), string.Join('\n', lines) + "\n");
        return root;
    }

    /// <summary>Registers <paramref name="roots"/> as the fleet, as Python's <c>write_registry</c> writes it.</summary>
    public static void Register(params string[] roots)
    {
        var projects = roots.Select((root, i) => $"{{\"project_id\":\"p{i}\",\"root\":{JsonSerializer.Serialize(root)}}}");
        var path = AgentPlatform.RegistryPath();
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        File.WriteAllText(path, $"{{\"projects\":[{string.Join(',', projects)}],\"schema_version\":1}}\n", new UTF8Encoding(false));
    }

    public void Dispose()
    {
        Environment.SetEnvironmentVariable("HOME", previousHome);
        Directory.Delete(Root, recursive: true);
    }
}
