using global::System.Globalization;
using global::System.Numerics;
using global::System.Text.Json.Nodes;
using AgentTools.System;
using Xunit;
using static AgentTools.Claims.Tests.ForgeIssueWorld;

namespace AgentTools.Claims.Tests;

public sealed class ForgeIssueReadTests : IDisposable
{
    private readonly ForgeIssueWorld world = new();
    private readonly InMemoryGh gh = new();

    public ForgeIssueReadTests()
    {
        world.AnswerLookups(gh);
        gh.Respond(world.Get(701), stdout: world.Child.ToJsonString());
    }

    public void Dispose() => world.Dispose();

    private Task<(int Exit, JsonObject Line)> ReadAsync(BigInteger issue) =>
        world.RunAsync(gh, "read", "--repo", world.Slug, "--issue", issue.ToString(CultureInfo.InvariantCulture));

    [Fact]
    public async Task ReadPrintsBothListsAndPostsNothing()
    {
        world.Lists(gh, 701, [world.B2, world.B1], [world.Down]);

        var (exit, line) = await ReadAsync(701);

        var expected = new JsonObject
        {
            ["command"] = "read",
            ["repo"] = world.Slug,
            ["issue"] = 701,
            ["verdict"] = "read",
            ["blocked_by"] = new JsonArray(Ref(world.B1), Ref(world.B2)),
            ["blocked_by_states"] = new JsonObject { [Ref(world.B1)] = "closed", [Ref(world.B2)] = "open" },
            ["blocks"] = new JsonArray(Ref(world.Down)),
            ["missing_blocked_by"] = new JsonArray(),
            ["missing_blocks"] = new JsonArray(),
            ["unexpected_blocked_by"] = new JsonArray(),
            ["unexpected_blocks"] = new JsonArray(),
            ["error"] = null,
            ["detail"] = null,
        };
        Assert.True(JsonNode.DeepEquals(expected, line), line.ToJsonString());
        Assert.Equal(ForgeIssueExit.Ok, exit);
        Assert.Empty(world.Posts(gh));
    }

    [Theory]
    [InlineData("{\"number\":701,\"id\":2,\"repository_url\":\"\\uD800\"}", "#701 answered from repository None, not fagenorn/nix-config")]
    [InlineData("{\"number\":\"\\uD800\",\"id\":2}", "#701 answered as '\\ud800'")]
    public async Task ALoneSurrogateInAnAnswerIsAPayloadErrorLineNotACrash(string answer, string detail)
    {
        gh.Respond(world.Get(701), stdout: answer);

        var (exit, line) = await ReadAsync(701);

        Assert.Equal((ForgeIssueExit.ForgeError, "error", "payload_invalid"), (exit, Str(line, "verdict"), Str(line, "error")));
        Assert.Equal(detail, Str(line, "detail"));
    }

    [Fact]
    public async Task ABlockerWhoseStateHoldsALoneSurrogateIsAPayloadError()
    {
        world.Lists(gh, 701, [], []);
        gh.Respond(world.Listing(701, "blocked_by"), stdout: "[[{\"id\":5,\"number\":555,\"repository_url\":\"https://api.github.com/repos/o/r\",\"state\":\"\\uD800\"}]]");

        var (exit, line) = await ReadAsync(701);

        Assert.Equal((ForgeIssueExit.ForgeError, "error", "payload_invalid"), (exit, Str(line, "verdict"), Str(line, "error")));
    }

    [Fact]
    public async Task ReadOfAnIssueWithoutEdgesPrintsEmptyLists()
    {
        world.Lists(gh, 701, [], []);

        var (exit, line) = await ReadAsync(701);

        Assert.Equal((ForgeIssueExit.Ok, "read"), (exit, Str(line, "verdict")));
        Assert.Empty(Strs(line, "blocked_by")!);
        Assert.Empty(StrMap(line, "blocked_by_states")!);
        Assert.Empty(Strs(line, "blocks")!);
    }

    [Fact]
    public async Task ReadStatesAnotherRepositorysBlocker()
    {
        world.Lists(gh, 701, [world.Foreign, world.B1], []);

        var (exit, line) = await ReadAsync(701);

        Assert.Equal(ForgeIssueExit.Ok, exit);
        Assert.Equal(
            new Dictionary<string, string> { [Ref(world.B1)] = "closed", [Ref(world.Foreign)] = "open" },
            StrMap(line, "blocked_by_states"));
    }

    [Theory]
    [InlineData(null)]
    [InlineData("\"\"")]
    [InlineData("\"CLOSED\"")]
    [InlineData("\"merged\"")]
    [InlineData("true")]
    public async Task ABlockerWithoutAReadableStateIsAnErrorAndNeverClosed(string? stateJson)
    {
        var entry = stateJson is null ? Without(world.B1, "state") : With(world.B1, "state", JsonNode.Parse(stateJson));
        world.Lists(gh, 701, [world.B2, entry], []);

        var (exit, line) = await ReadAsync(701);

        Assert.Equal((ForgeIssueExit.ForgeError, "error", "payload_invalid"), (exit, Str(line, "verdict"), Str(line, "error")));
        Assert.Null(Strs(line, "blocked_by"));
        Assert.Null(StrMap(line, "blocked_by_states"));
        Assert.Contains(Ref(world.B1), Str(line, "detail"));
    }

    [Fact]
    public async Task OnlyReadNeedsAStateAndOnlyOfItsBlockers()
    {
        world.Lists(gh, 701, [world.B1], [Without(world.Down, "state")]);

        var (readExit, read) = await ReadAsync(701);

        Assert.Equal(ForgeIssueExit.Ok, readExit);
        Assert.Equal(new[] { Ref(world.Down) }, Strs(read, "blocks"));
        Assert.Equal(new Dictionary<string, string> { [Ref(world.B1)] = "closed" }, StrMap(read, "blocked_by_states"));

        world.Lists(gh, 701, [Without(world.B1, "state")], []);

        var (linkExit, linked) = await world.LinkCmd(gh, "--blocked-by", "555");

        Assert.Equal((ForgeIssueExit.Ok, "linked"), (linkExit, Str(linked, "verdict")));
        Assert.Equal(new[] { Ref(world.B1) }, Strs(linked, "blocked_by"));
        Assert.Null(StrMap(linked, "blocked_by_states"));
    }

    [Fact]
    public async Task AFailedListingIsAnErrorAndNeverAnEmptyList()
    {
        gh.Respond(world.Listing(701, "blocked_by"), stdout: """[{"not": "a page"}]""");

        var (exit, line) = await ReadAsync(701);

        Assert.Equal((ForgeIssueExit.ForgeError, "error", "payload_invalid"), (exit, Str(line, "verdict"), Str(line, "error")));
        Assert.Null(Strs(line, "blocked_by"));
    }

    [Fact]
    public async Task AFailedListingOfTheBlockedSideIsAnError()
    {
        gh.Respond(world.Listing(701, "blocked_by"), stdout: new JsonArray(new JsonArray(world.B1)).ToJsonString());
        gh.Respond(world.Listing(701, "blocking"), stdout: """[{"not": "a page"}]""");

        var (exit, line) = await ReadAsync(701);

        Assert.Equal((ForgeIssueExit.ForgeError, "error", "payload_invalid"), (exit, Str(line, "verdict"), Str(line, "error")));
        Assert.Null(Strs(line, "blocked_by"));
        Assert.Null(Strs(line, "blocks"));
    }

    [Fact]
    public async Task ReadOfAPullRequestIsAnError()
    {
        var (exit, line) = await ReadAsync(Number(world.Pr));

        Assert.Equal((ForgeIssueExit.ForgeError, "error", "not_an_issue"), (exit, Str(line, "verdict"), Str(line, "error")));
    }
}
