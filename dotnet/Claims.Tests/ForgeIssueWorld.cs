using global::System.Numerics;
using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;
using Xunit;

namespace AgentTools.Claims.Tests;

/// <summary>The recorded forge world of the forge-issue tests: the fixture's issues, the gh argv shapes and the call readers.</summary>
public sealed class ForgeIssueWorld : IDisposable
{
    public const string Title = "Wire the widget";
    public const string Body = "## Blocked by\n\n- #555\n- #688\n";

    // The thirteen keys of tests/test_forge_issue.py:12-13.
    private static readonly string[] Keys =
    [
        "command", "repo", "issue", "verdict", "blocked_by", "blocked_by_states", "blocks", "missing_blocked_by", "missing_blocks",
        "unexpected_blocked_by", "unexpected_blocks", "error", "detail",
    ];

    private readonly JsonNode fixture;
    private readonly string directory;

    public ForgeIssueWorld()
    {
        var root = AppContext.BaseDirectory;
        while (!global::System.IO.File.Exists(Path.Combine(root, "AgentTools.slnx")))
        {
            root = Path.GetDirectoryName(root.TrimEnd(Path.DirectorySeparatorChar))
                ?? throw new DirectoryNotFoundException("no AgentTools.slnx above " + AppContext.BaseDirectory);
        }

        var path = Path.GetFullPath(Path.Combine(root, "..", "tests", "fixtures", "forge-issue-dependencies.json"));
        fixture = JsonNode.Parse(global::System.IO.File.ReadAllText(path))!;
        directory = Directory.CreateTempSubdirectory("forge-issue-").FullName;
        BodyFile = Path.Combine(directory, "body.md");
        global::System.IO.File.WriteAllText(BodyFile, Body);
    }

    /// <summary>A scratch directory of this world, holding <see cref="BodyFile"/>.</summary>
    public string Folder => directory;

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

    /// <summary>Runs forge-issue as the host does, through argv; asserts the one line and its thirteen keys (Python's <c>run</c>).</summary>
    public async Task<(int Exit, JsonObject Line)> RunAsync(InMemoryGh gh, params string[] argv)
    {
        var (exit, text) = await RunTextAsync(gh, argv);
        Assert.True(text.EndsWith('\n') && text.IndexOf('\n') == text.Length - 1, text); // exactly one line (D8)
        var line = (JsonObject)JsonNode.Parse(text)!;
        Assert.Equal(Keys.Order(StringComparer.Ordinal), line.Select(member => member.Key).Order(StringComparer.Ordinal));
        return (exit, line);
    }

    /// <summary>Runs forge-issue through argv and returns its exit code and everything it wrote.</summary>
    public async Task<(int Exit, string Text)> RunTextAsync(InMemoryGh gh, params string[] argv)
    {
        var writer = new StringWriter();
        var exit = await new ForgeIssueCommand(Issue(gh), NullLogger<ForgeIssueCommand>.Instance)
            .RunAsync(argv, writer, TestContext.Current.CancellationToken);
        return (exit, writer.ToString());
    }

    /// <summary><c>create --repo SLUG --title TITLE --body-file BodyFile</c> plus <paramref name="extra"/>.</summary>
    public Task<(int Exit, JsonObject Line)> File(InMemoryGh gh, params string[] extra) =>
        RunAsync(gh, ["create", "--repo", Slug, "--title", Title, "--body-file", BodyFile, .. extra]);

    /// <summary><c>link --repo SLUG</c> for the created number 701, plus <paramref name="extra"/>.</summary>
    public Task<(int Exit, JsonObject Line)> LinkCmd(InMemoryGh gh, params string[] extra) =>
        RunAsync(gh, ["link", "--repo", Slug, "--issue", "701", .. extra]);

    public static string? Str(JsonObject line, string key) => line[key]?.GetValue<string>();

    public static BigInteger? Num(JsonObject line, string key) => line[key] is { } node ? BigInteger.Parse(node.ToJsonString()) : null;

    public static string[]? Strs(JsonObject line, string key) => line[key] is JsonArray array ? [.. array.Select(item => item!.GetValue<string>())] : null;

    public static BigInteger[]? Nums(JsonObject line, string key) => line[key] is JsonArray array ? [.. array.Select(item => BigInteger.Parse(item!.ToJsonString()))] : null;

    public static Dictionary<string, string>? StrMap(JsonObject line, string key) =>
        line[key] is JsonObject map ? map.ToDictionary(member => member.Key, member => member.Value!.GetValue<string>()) : null;

    public void Dispose() => Directory.Delete(directory, recursive: true);

    private static string Pages(IEnumerable<JsonObject> records) =>
        new JsonArray(new JsonArray([.. records.Select(record => (JsonNode)Clone(record))])).ToJsonString();

    private JsonObject Recorded(string number) => Clone(fixture["issues"]![number]!);
}
