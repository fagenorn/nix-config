using global::System.Numerics;
using global::System.Text.Json.Nodes;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;
using Xunit;

namespace AgentTools.Claims.Tests;

/// <summary>The pull readers of tests/test_forge_markers.py (<c>commit_pulls</c>, <c>pulls_from</c>, <c>open_pulls_from</c>)
/// over scripted forge answers.</summary>
public sealed class ForgeMarkersPullTests
{
    private const string Slug = ForgeRefsWorld.Slug;
    private const string Owner = "octo";

    private static readonly string OidA = ForgeRefsWorld.OidA;
    private static readonly string OidB = ForgeRefsWorld.OidB;

    private readonly InMemoryGh gh = new();
    private readonly Forge forge;

    public ForgeMarkersPullTests() => forge = new Forge(gh, NullLogger<Forge>.Instance);

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private static string[] CommitPullsArgv => ["api", $"repos/{Slug}/commits/{OidA}/pulls?per_page=100"];

    private static JsonObject Entry(
        int number,
        string state,
        string? mergedAt,
        string baseRef,
        string headRef,
        string sha,
        string? baseRepo = null,
        string? headRepo = null)
    {
        var baseSide = new JsonObject { ["ref"] = baseRef };
        var headSide = new JsonObject { ["ref"] = headRef, ["sha"] = sha };
        if (baseRepo is not null)
        {
            baseSide["repo"] = new JsonObject { ["full_name"] = baseRepo };
        }

        if (headRepo is not null)
        {
            headSide["repo"] = new JsonObject { ["full_name"] = headRepo };
        }

        return new JsonObject { ["number"] = number, ["state"] = state, ["merged_at"] = mergedAt, ["base"] = baseSide, ["head"] = headSide };
    }

    private static string Page(params JsonObject[] items) => new JsonArray([.. items.Select(item => (JsonNode)item)]).ToJsonString();

    [Fact]
    public async Task CommitPulls()
    {
        gh.Respond(
            CommitPullsArgv,
            stdout: Page(
                Entry(12, "closed", "2026-11-01T00:00:00Z", "main", "issue-7-x", OidA),
                Entry(13, "open", null, "dev", "issue-8-y", OidB)));

        Assert.Equal(
            [
                new Pull(12, "closed", true, "main", "issue-7-x", OidA, false),
                new Pull(13, "open", false, "dev", "issue-8-y", OidB, false),
            ],
            await ForgeMarkers.CommitPullsAsync(forge, Slug, OidA, Token));
    }

    [Theory]
    [InlineData(null, false)]
    [InlineData(Slug, true)]
    [InlineData("mallory/widgets", false)]
    public async Task APullIsSameRepoOnlyWhenHeadAndBaseRepositoriesMatch(string? headRepo, bool expected)
    {
        gh.Respond(CommitPullsArgv, stdout: Page(Entry(12, "closed", null, "main", "dev", OidA, Slug, headRepo)));

        Assert.Equal([expected], (await ForgeMarkers.CommitPullsAsync(forge, Slug, OidA, Token)).Select(pull => pull.SameRepo));
    }

    [Fact]
    public async Task PullsFromKeepsThisRepositorysBranchAtTheSha()
    {
        JsonObject Item(int number, string sha, string reference = "dev", string repo = Slug, string state = "closed") =>
            Entry(number, state, null, "main", reference, sha, Slug, repo);

        gh.Respond(
            ["api", $"repos/{Slug}/pulls?state=all&head={Owner}:dev&sort=updated&direction=desc&per_page=100"],
            stdout: Page(
                Item(20, OidA),
                Item(21, OidB),
                Item(22, OidA, repo: $"{Owner}/fork"),
                Item(23, OidA, reference: "devel"),
                Item(24, OidA, state: "open")));

        Assert.Equal(
            [new Pull(20, "closed", false, "main", "dev", OidA, true), new Pull(24, "open", false, "main", "dev", OidA, true)],
            await ForgeMarkers.PullsFromAsync(forge, Slug, "dev", OidA, Token));
    }

    [Fact]
    public async Task OpenPullsFromKeepsThisRepositorysOpenBranchWhateverItsBaseAndSha()
    {
        JsonObject Item(int number, string sha, string reference = "dev", string repo = Slug, string state = "open", string baseRef = "main") =>
            Entry(number, state, null, baseRef, reference, sha, Slug, repo);

        gh.Respond(
            ["api", $"repos/{Slug}/pulls?state=open&head={Owner}:dev&per_page=100"],
            stdout: Page(
                Item(20, OidA),
                Item(21, OidB, baseRef: "next"),
                Item(22, OidA, repo: $"{Owner}/fork"),
                Item(23, OidA, reference: "devel"),
                Item(24, OidA, state: "closed")));

        Assert.Equal(
            [new Pull(20, "open", false, "main", "dev", OidA, true), new Pull(21, "open", false, "next", "dev", OidB, true)],
            await ForgeMarkers.OpenPullsFromAsync(forge, Slug, "dev", Token));
    }

    [Fact]
    public async Task CommitPullsRejectsABadPayload()
    {
        gh.Respond(CommitPullsArgv, stdout: "{\"number\":1}");

        var error = await Assert.ThrowsAsync<ForgeError>(() => ForgeMarkers.CommitPullsAsync(forge, Slug, OidA, Token));

        Assert.Equal("payload_invalid", error.Code);
    }

    [Theory]
    [InlineData("[{\"number\":true,\"state\":\"open\",\"base\":{\"ref\":\"m\"},\"head\":{\"ref\":\"d\",\"sha\":\"s\"}}]")]
    [InlineData("[{\"number\":1.5,\"state\":\"open\",\"base\":{\"ref\":\"m\"},\"head\":{\"ref\":\"d\",\"sha\":\"s\"}}]")]
    [InlineData("[{\"number\":1,\"state\":\"merged\",\"base\":{\"ref\":\"m\"},\"head\":{\"ref\":\"d\",\"sha\":\"s\"}}]")]
    [InlineData("[{\"number\":1,\"state\":\"open\",\"base\":{\"ref\":\"m\"},\"head\":{\"ref\":\"d\"}}]")]
    [InlineData("[7]")]
    public async Task APullEntryOutsideTheShapeIsInvalid(string payload)
    {
        gh.Respond(CommitPullsArgv, stdout: payload);

        var error = await Assert.ThrowsAsync<ForgeError>(() => ForgeMarkers.CommitPullsAsync(forge, Slug, OidA, Token));

        Assert.Equal("payload_invalid", error.Code);
    }

    [Fact]
    public async Task AMissingMergedAtMeansNotMerged()
    {
        gh.Respond(CommitPullsArgv, stdout: "[{\"number\":1,\"state\":\"closed\",\"base\":{\"ref\":\"m\"},\"head\":{\"ref\":\"d\",\"sha\":\"s\"}}]");

        Assert.Equal([new Pull(new BigInteger(1), "closed", false, "m", "d", "s", false)], await ForgeMarkers.CommitPullsAsync(forge, Slug, OidA, Token));
    }

    private void ClosedPage(int page, string payload) =>
        gh.Respond(["api", $"repos/{Slug}/pulls?state=closed&base=main&sort=updated&direction=desc&per_page=100&page={page}"], stdout: payload);

    private static JsonObject ClosedItem(int number, string sha) => Entry(number, "closed", null, "main", $"issue-{number}-x", sha);

    private static string FullPage(Func<int, JsonObject> item) => Page([.. Enumerable.Range(100, 100).Select(item)]);

    private void OpenPage(int page, string payload) =>
        gh.Respond(["api", $"repos/{Slug}/pulls?state=open&base=dev&sort=updated&direction=desc&per_page=100&page={page}"], stdout: payload);

    private static JsonObject OpenItem(int number, string sha, string repo = Slug, string state = "open", string baseRef = "dev") =>
        Entry(number, state, null, baseRef, $"sync-{number}", sha, Slug, repo);

    private int Reads(string fragment) => gh.Calls.Count(call => call[1].Contains(fragment, StringComparison.Ordinal));

    [Fact]
    public async Task ClosedPullsHeadedFiltersByHeadSha()
    {
        ClosedPage(1, Page(ClosedItem(12, OidB), ClosedItem(13, OidA)));

        Assert.Equal(
            [new Pull(12, "closed", false, "main", "issue-12-x", OidB, false)],
            await ForgeMarkers.ClosedPullsHeadedAsync(forge, Slug, "main", OidB, Token));
    }

    [Fact]
    public async Task ClosedPullsHeadedPagesUntilAShortPageOrTheBound()
    {
        var full = FullPage(number => ClosedItem(number, OidB));
        ClosedPage(1, full);
        ClosedPage(2, Page(ClosedItem(5, OidA)));

        Assert.Single(await ForgeMarkers.ClosedPullsHeadedAsync(forge, Slug, "main", OidA, Token));
        Assert.Equal(2, Reads("state=closed"));

        // The bound is five pages, written here, not read from the constant: a holder on page five is found, one on page six is not.
        for (var page = 1; page <= 6; page++)
        {
            ClosedPage(page, FullPage(number => ClosedItem(number, OidB)));
        }

        ClosedPage(5, FullPage(number => ClosedItem(number, number == 150 ? OidA : OidB)));
        ClosedPage(6, FullPage(number => ClosedItem(number + 1000, OidA)));

        var found = await ForgeMarkers.ClosedPullsHeadedAsync(forge, Slug, "main", OidA, Token);

        Assert.Equal([150], found.Select(pull => (int)pull.Number));
        Assert.Equal(2 + 5, Reads("state=closed"));
    }

    [Fact]
    public async Task ClosedPullsHeadedRejectsABadPayload()
    {
        ClosedPage(1, "{\"number\":1}");

        var error = await Assert.ThrowsAsync<ForgeError>(() => ForgeMarkers.ClosedPullsHeadedAsync(forge, Slug, "main", OidA, Token));

        Assert.Equal("payload_invalid", error.Code);
    }

    [Fact]
    public async Task OpenPullsHeadedKeepsThisRepositorysOpenPullRequestsAtTheSha()
    {
        OpenPage(
            1,
            Page(
                OpenItem(30, OidA),
                OpenItem(31, OidB),
                OpenItem(32, OidA, repo: "mallory/widgets"),
                OpenItem(33, OidA, state: "closed"),
                OpenItem(34, OidA, baseRef: "main")));

        Assert.Equal(
            [new Pull(30, "open", false, "dev", "sync-30", OidA, true)],
            await ForgeMarkers.OpenPullsHeadedAsync(forge, Slug, "dev", OidA, Token));
    }

    [Fact]
    public async Task OpenPullsHeadedPagesUntilAShortPageOrTheBound()
    {
        var full = FullPage(number => OpenItem(number, OidB));
        OpenPage(1, full);
        OpenPage(2, Page(OpenItem(5, OidA)));

        Assert.Equal([5], (await ForgeMarkers.OpenPullsHeadedAsync(forge, Slug, "dev", OidA, Token)).Select(pull => (int)pull.Number));
        Assert.Equal(2, Reads("state=open&base=dev"));

        // The bound is five pages, written here, not read from the constant: a holder on page five is found, one on page six is not.
        for (var page = 1; page <= 6; page++)
        {
            OpenPage(page, FullPage(number => OpenItem(number, OidB)));
        }

        OpenPage(5, FullPage(number => OpenItem(number, number == 150 ? OidA : OidB)));
        OpenPage(6, FullPage(number => OpenItem(number + 1000, OidA)));

        var found = await ForgeMarkers.OpenPullsHeadedAsync(forge, Slug, "dev", OidA, Token);

        Assert.Equal([150], found.Select(pull => (int)pull.Number));
        Assert.Equal(2 + 5, Reads("state=open&base=dev"));
    }

    [Fact]
    public async Task OpenPullsHeadedRejectsABadPayload()
    {
        OpenPage(1, "{\"number\":1}");

        var error = await Assert.ThrowsAsync<ForgeError>(() => ForgeMarkers.OpenPullsHeadedAsync(forge, Slug, "dev", OidA, Token));

        Assert.Equal("payload_invalid", error.Code);
    }

    private static string[] ClosingIssuesArgv(int number) =>
        ["api", "graphql", "-f", $"query={ForgeMarkers.ClosingIssues}", "-f", "owner=octo", "-f", "name=widgets", "-F", $"number={number}"];

    [Fact]
    public async Task ClosingIssues()
    {
        gh.Respond(
            ClosingIssuesArgv(12),
            stdout: "{\"data\":{\"repository\":{\"pullRequest\":{\"closingIssuesReferences\":{\"nodes\":[{\"number\":7},{\"number\":9}]}}}}}");

        Assert.Equal([new BigInteger(7), new BigInteger(9)], await ForgeMarkers.ClosingIssuesAsync(forge, Slug, 12, Token));
    }

    [Theory]
    [InlineData("{\"data\":{\"repository\":null}}")]
    [InlineData("{\"data\":{\"repository\":{\"pullRequest\":{\"closingIssuesReferences\":{\"nodes\":[{\"number\":true}]}}}}}")]
    [InlineData("{\"data\":{\"repository\":{\"pullRequest\":{\"closingIssuesReferences\":{\"nodes\":[{\"number\":1.5}]}}}}}")]
    public async Task ClosingIssuesRejectsABadPayload(string payload)
    {
        gh.Respond(ClosingIssuesArgv(12), stdout: payload);

        var error = await Assert.ThrowsAsync<ForgeError>(() => ForgeMarkers.ClosingIssuesAsync(forge, Slug, 12, Token));

        Assert.Equal("payload_invalid", error.Code);
    }
}
