using global::System.Numerics;
using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;

namespace AgentTools.Claims.Tests;

/// <summary>The recorded forge world of the forge-issue tests: the fixture's issues, the gh argv shapes and the call readers.</summary>
public sealed class ForgeIssueWorld : IDisposable
{
    public const string Title = "Wire the widget";
    public const string Body = "## Blocked by\n\n- #555\n- #688\n";

    private readonly JsonNode fixture;
    private readonly string directory;

    public ForgeIssueWorld()
    {
        var root = AppContext.BaseDirectory;
        while (!File.Exists(Path.Combine(root, "AgentTools.slnx")))
        {
            root = Path.GetDirectoryName(root.TrimEnd(Path.DirectorySeparatorChar))
                ?? throw new DirectoryNotFoundException("no AgentTools.slnx above " + AppContext.BaseDirectory);
        }

        var path = Path.GetFullPath(Path.Combine(root, "..", "tests", "fixtures", "forge-issue-dependencies.json"));
        fixture = JsonNode.Parse(File.ReadAllText(path))!;
        directory = Directory.CreateTempSubdirectory("forge-issue-").FullName;
        BodyFile = Path.Combine(directory, "body.md");
        File.WriteAllText(BodyFile, Body);
    }

    public string Slug => fixture["repo"]!.GetValue<string>();

    public JsonObject B1 => Recorded("555");

    public JsonObject B2 => Recorded("688");

    public JsonObject Down => Recorded("689");

    public JsonObject Pr => Clone(fixture["pull_request"]!);

    public JsonObject Child => Clone(fixture["created"]!);

    public JsonObject Foreign => Clone(fixture["foreign"]!);

    public string BodyFile { get; }

    public static JsonObject Clone(JsonNode node) => (JsonObject)node.DeepClone();

    public static string Ref(JsonObject record)
    {
        var url = record["repository_url"]!.GetValue<string>();
        return $"{url[(url.IndexOf("/repos/", StringComparison.Ordinal) + "/repos/".Length)..]}#{record["number"]}";
    }

    public static BigInteger Id(JsonObject record) => BigInteger.Parse(record["id"]!.ToJsonString());

    public static BigInteger Number(JsonObject record) => BigInteger.Parse(record["number"]!.ToJsonString());

    public static JsonObject With(JsonObject record, string key, JsonNode? value)
    {
        var copy = Clone(record);
        copy[key] = value;
        return copy;
    }

    public static JsonObject Without(JsonObject record, string key)
    {
        var copy = Clone(record);
        copy.Remove(key);
        return copy;
    }

    public IReadOnlyList<string> Get(BigInteger n) => ["api", $"repos/{Slug}/issues/{n}"];

    public IReadOnlyList<string> Create(params string[] labels) =>
        ["api", "-X", "POST", $"repos/{Slug}/issues", "-f", $"title={Title}", "-f", $"body={Body}", .. labels.SelectMany(name => new[] { "-f", $"labels[]={name}" })];

    public IReadOnlyList<string> Link(BigInteger issue, BigInteger blockerId) =>
        ["api", "--method", "POST", $"repos/{Slug}/issues/{issue}/dependencies/blocked_by", "-F", $"issue_id={blockerId}"];

    public IReadOnlyList<string> Listing(BigInteger issue, string side) =>
        ["api", "--paginate", "--slurp", $"repos/{Slug}/issues/{issue}/dependencies/{side}?per_page=100"];

    /// <summary>Answers the lookups of the fixture's blockers, its downstream issue and its pull request.</summary>
    public void AnswerLookups(InMemoryGh gh)
    {
        foreach (var record in new[] { B1, B2, Down, Pr })
        {
            gh.Respond(Get(Number(record)), stdout: record.ToJsonString());
        }
    }

    public void Lists(InMemoryGh gh, BigInteger issue, IEnumerable<JsonObject> blockedBy, IEnumerable<JsonObject> blocking)
    {
        gh.Respond(Listing(issue, "blocked_by"), stdout: Pages(blockedBy));
        gh.Respond(Listing(issue, "blocking"), stdout: Pages(blocking));
    }

    public void CreatedWorld(InMemoryGh gh, IEnumerable<JsonObject> blockedBy, IEnumerable<JsonObject> blocking, params string[] labels)
    {
        var child = Child;
        var created = Number(child);
        gh.Respond(Create(labels), stdout: child.ToJsonString());
        gh.Respond(Get(created), stdout: child.ToJsonString());
        foreach (var argv in new[] { Link(created, Id(B1)), Link(created, Id(B2)), Link(Number(Down), Id(child)) })
        {
            gh.Respond(argv, stdout: child.ToJsonString());
        }

        Lists(gh, created, blockedBy, blocking);
    }

    public IReadOnlyList<IReadOnlyList<string>> Posts(InMemoryGh gh) => gh.Calls.Where(argv => argv.Contains("POST")).ToList();

    public IReadOnlyList<IReadOnlyList<string>> Links(InMemoryGh gh) =>
        Posts(gh).Where(argv => argv[3].EndsWith("/dependencies/blocked_by", StringComparison.Ordinal)).ToList();

    public ForgeIssue Issue(InMemoryGh gh) =>
        new(new Forge(gh, NullLogger<Forge>.Instance), NullLogger<ForgeIssue>.Instance);

    public void Dispose() => Directory.Delete(directory, recursive: true);

    private static string Pages(IEnumerable<JsonObject> records) =>
        new JsonArray(new JsonArray([.. records.Select(record => (JsonNode)Clone(record))])).ToJsonString();

    private JsonObject Recorded(string number) => Clone(fixture["issues"]![number]!);
}
