using global::System.Text.Json.Nodes;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;

namespace AgentTools.Claims.Tests;

/// <summary>The forge world of the land tests, as <c>Base</c> of the removed Python test_forge_land_lock over <c>ForgeWorld</c>: the ref
/// store of <see cref="ForgeRefsWorld"/> with the pull-request listings, the closing issues and the claim comments of a
/// land lock scripted. <see cref="Pulls"/> registers what the forge answers for a sha the way GitHub gives it: the commit
/// lookup lists only open pull requests (a commit outside the default branch), the closed listing has the closed ones, and
/// <c>byCommit</c> is a merge commit into the default branch, which lists them too.</summary>
public sealed class ForgeLandWorld
{
    public const string Slug = ForgeRefsWorld.Slug;
    public const string Branch = "main";
    public const string Default = "stable";
    public const string Ref = ForgeRefsWorld.Ref;
    public const string Other = "eleven-m5/session-b";
    public const string T0 = "2026-11-06T10:00:00Z";

    public static readonly string A = new('a', 40);
    public static readonly string B = new('b', 40);
    public static readonly string C = new('c', 40);
    public static readonly string D = new('d', 40);

    public static readonly IReadOnlyList<string> DefaultRead = ["api", $"repos/{Slug}", "--jq", ".default_branch"];
    public static readonly IReadOnlyList<string> FromBranch = ["api", $"repos/{Slug}/pulls?state=all&head=octo:{Branch}&sort=updated&direction=desc&per_page=100"];
    public static readonly IReadOnlyList<string> OpenFrom = ["api", $"repos/{Slug}/pulls?state=open&head=octo:{Branch}&per_page=100"];
    public static readonly IReadOnlyList<string> OpenBased = ["api", $"repos/{Slug}/pulls?state=open&base={Branch}&sort=updated&direction=desc&per_page=100&page=1"];
    public static readonly IReadOnlyList<string> ClosedBased = ["api", $"repos/{Slug}/pulls?state=closed&base={Branch}&sort=updated&direction=desc&per_page=100&page=1"];

    private readonly Dictionary<int, JsonObject> closed = [];
    private readonly Dictionary<int, JsonObject> fromBranch = [];
    private readonly Dictionary<int, JsonObject> openFrom = [];
    private readonly Dictionary<int, JsonObject> openBased = [];

    /// <param name="lockSha">The sha the lock ref points at; null for a free lock.</param>
    public ForgeLandWorld(string? lockSha = null)
    {
        Refs = new ForgeRefsWorld(lockSha is null ? [] : [KeyValuePair.Create(Ref, lockSha)]);
        Respond();
    }

    /// <summary>A gh that runs <paramref name="before"/> ahead of each call, and may answer it itself.</summary>
    internal sealed class Before(IGh inner, Func<IReadOnlyList<string>, Task<ProcessResult?>> before) : IGh
    {
        public async Task<ProcessResult> RunAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken) =>
            await before(argv) ?? await inner.RunAsync(argv, cancellationToken);
    }

    public ForgeRefsWorld Refs { get; }

    public Forge Forge => Refs.Forge;

    public IReadOnlyList<IReadOnlyList<string>> Calls => Refs.Calls;

    public static JsonObject LandPull(int number, string state = "open", bool merged = false, string baseRef = Branch, string sha = "") =>
        new()
        {
            ["number"] = number,
            ["state"] = state,
            ["merged_at"] = merged ? T0 : null,
            ["base"] = new JsonObject { ["ref"] = baseRef },
            ["head"] = new JsonObject { ["ref"] = $"issue-{number}-x", ["sha"] = sha.Length == 0 ? A : sha },
        };

    /// <summary>A release pull request: the locked branch itself is its head, the default branch its base.</summary>
    public static JsonObject ReleasePull(int number, string state = "open", bool merged = false, string baseRef = Default, string? sha = null, string? headRepo = Slug) =>
        new()
        {
            ["number"] = number,
            ["state"] = state,
            ["merged_at"] = merged ? T0 : null,
            ["base"] = new JsonObject { ["ref"] = baseRef, ["repo"] = new JsonObject { ["full_name"] = Slug } },
            ["head"] = new JsonObject
            {
                ["ref"] = Branch,
                ["sha"] = sha ?? A,
                ["repo"] = headRepo is null ? null : new JsonObject { ["full_name"] = headRepo },
            },
        };

    /// <summary>A sync pull request: based on the locked branch, its head a commit already on the default branch, so the
    /// commit lookup never lists it.</summary>
    public static JsonObject SyncPull(int number, string state = "open", bool merged = false, string? sha = null, string headRepo = Slug) =>
        new()
        {
            ["number"] = number,
            ["state"] = state,
            ["merged_at"] = merged ? T0 : null,
            ["base"] = new JsonObject { ["ref"] = Branch, ["repo"] = new JsonObject { ["full_name"] = Slug } },
            ["head"] = new JsonObject
            {
                ["ref"] = $"sync-{Default}-into-{Branch}",
                ["sha"] = sha ?? A,
                ["repo"] = new JsonObject { ["full_name"] = headRepo },
            },
        };

    /// <summary>Registers the forge's answers for <paramref name="sha"/> and its pull requests.</summary>
    public void Pulls(string sha, params JsonObject[] prs) => Register(sha, false, prs);

    /// <summary>As <see cref="Pulls"/>, for a merge commit into the default branch: the commit lookup lists the closed ones too.</summary>
    public void PullsByCommit(string sha, params JsonObject[] prs) => Register(sha, true, prs);

    private void Register(string sha, bool byCommit, JsonObject[] prs)
    {
        Refs.Scripted.Respond(
            ["api", $"repos/{Slug}/commits/{sha}/pulls?per_page=100"],
            stdout: new JsonArray([.. prs.Where(pr => byCommit || State(pr) == "open").Select(pr => pr.DeepClone())]).ToJsonString());
        foreach (var pr in prs.Where(pr => HeadRef(pr) == Branch && HeadRepo(pr) == Slug))
        {
            fromBranch[Number(pr)] = pr;
        }

        foreach (var pr in prs)
        {
            if (HeadRef(pr) == Branch && State(pr) == "open")
            {
                openFrom[Number(pr)] = pr;
            }
            else
            {
                openFrom.Remove(Number(pr));
            }
        }

        Based(prs);
    }

    /// <summary>Registers <paramref name="prs"/> in the open and closed listings of the locked branch only: alone, it is what
    /// the forge shows of a pull request whose head is on the default branch, which the commit lookup never lists.</summary>
    public void Based(params JsonObject[] prs)
    {
        foreach (var pr in prs)
        {
            closed.Remove(Number(pr));
            openBased.Remove(Number(pr));
            if (State(pr) != "open")
            {
                closed[Number(pr)] = pr;
            }
            else if (BaseRef(pr) == Branch)
            {
                openBased[Number(pr)] = pr;
            }
        }

        Respond();
        foreach (var pr in prs)
        {
            Closing(Number(pr));
        }
    }

    /// <summary>The issues pull request <paramref name="pr"/> closes.</summary>
    public void Closing(int pr, params int[] issues) =>
        Refs.Scripted.Respond(
            ["api", "graphql", "-f", $"query={ForgeMarkers.ClosingIssues}", "-f", "owner=octo", "-f", "name=widgets", "-F", $"number={pr}"],
            stdout: new JsonObject
            {
                ["data"] = new JsonObject
                {
                    ["repository"] = new JsonObject
                    {
                        ["pullRequest"] = new JsonObject
                        {
                            ["closingIssuesReferences"] = new JsonObject { ["nodes"] = new JsonArray([.. issues.Select(issue => (JsonNode)new JsonObject { ["number"] = issue })]) },
                        },
                    },
                },
            }.ToJsonString());

    /// <summary>The comments on issue <paramref name="issue"/>: one claim by <paramref name="holder"/>.</summary>
    public void Claimed(int issue, string holder) =>
        Refs.Scripted.Respond(
            ["api", "--paginate", "--slurp", $"repos/{Slug}/issues/{issue}/comments?per_page=100"],
            stdout: new JsonArray(new JsonArray(new JsonObject
            {
                ["id"] = 5,
                ["updated_at"] = T0,
                ["created_at"] = T0,
                ["body"] = ForgeMarkers.Render("claim", [KeyValuePair.Create("issue", issue.ToString()), KeyValuePair.Create("holder", holder)], $"Claimed by {holder}."),
            })).ToJsonString());

    /// <summary>Runs <c>forge-claim land &lt;action&gt; --repo --branch --sha &lt;sha&gt;</c> and parses its one JSON line.</summary>
    public async Task<(int Exit, JsonObject Out)> Land(string action, string sha, CancellationToken cancellationToken, params string[] extra)
    {
        var command = new ForgeClaimCommand(new ForgeClaim(Forge, new ClaimHost(_ => null, new StubLiveness())), NullLogger<ForgeClaimCommand>.Instance);
        var output = new StringWriter();
        var exit = await command.RunAsync(["land", action, "--repo", Slug, "--branch", Branch, "--sha", sha, .. extra], output, cancellationToken);
        var lines = output.ToString().Split('\n', StringSplitOptions.RemoveEmptyEntries);
        return lines.Length == 1 ? (exit, (JsonObject)JsonNode.Parse(lines[0])!) : throw new InvalidOperationException(output.ToString());
    }

    /// <summary>The calls that read exactly <paramref name="argv"/>.</summary>
    public IReadOnlyList<IReadOnlyList<string>> Reads(IReadOnlyList<string> argv) => [.. Calls.Where(call => call.SequenceEqual(argv))];

    /// <summary>The calls that write: ref creates and swaps (the label and comment writes are not made by a land lock).</summary>
    public IReadOnlyList<IReadOnlyList<string>> Writes() =>
        [.. Calls.Where(call => call.Take(3).SequenceEqual(["api", "-X", "POST"]) || (call.Take(2).SequenceEqual(["api", "graphql"]) && call.Any(part => part.Contains("updateRefs(", StringComparison.Ordinal))))];

    private static string State(JsonObject pr) => pr["state"]!.GetValue<string>();

    private static int Number(JsonObject pr) => pr["number"]!.GetValue<int>();

    private static string BaseRef(JsonObject pr) => pr["base"]!["ref"]!.GetValue<string>();

    private static string HeadRef(JsonObject pr) => pr["head"]!["ref"]!.GetValue<string>();

    private static string? HeadRepo(JsonObject pr) => pr["head"]!["repo"]?["full_name"]?.GetValue<string>();

    // The closed listing has no lander headed by the locked branch itself, as Python's respond_closed leaves it out.
    private void Respond()
    {
        Refs.Scripted.Respond(ClosedBased, stdout: Listing(closed.Values.Where(pr => HeadRef(pr) != Branch)));
        Refs.Scripted.Respond(OpenBased, stdout: Listing(openBased.Values));
        Refs.Scripted.Respond(FromBranch, stdout: Listing(fromBranch.Values));
        Refs.Scripted.Respond(OpenFrom, stdout: Listing(openFrom.Values));
    }

    private static string Listing(IEnumerable<JsonObject> prs) => new JsonArray([.. prs.Select(pr => pr.DeepClone())]).ToJsonString();
}
