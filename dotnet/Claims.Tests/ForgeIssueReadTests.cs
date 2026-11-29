using global::System.Numerics;
using global::System.Text.Json.Nodes;
using AgentTools.Claims;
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

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    public void Dispose() => world.Dispose();

    private Task<ForgeIssueOutcome> ReadAsync(BigInteger issue) =>
        world.Issue(gh).RunAsync(new ReadRequest(world.Slug, issue), Token);

    [Fact]
    public async Task ReadPrintsBothListsAndPostsNothing()
    {
        world.Lists(gh, 701, [world.B2, world.B1], [world.Down]);

        var outcome = await ReadAsync(701);

        var result = outcome.Result;
        Assert.Equal(ForgeIssueExit.Ok, outcome.Exit);
        Assert.Empty(world.Posts(gh));
        Assert.Equal("read", result.Command);
        Assert.Equal(world.Slug, result.Repo);
        Assert.Equal(701, result.Issue);
        Assert.Equal("read", result.Verdict);
        Assert.Equal(new[] { Ref(world.B1), Ref(world.B2) }, result.BlockedBy);
        Assert.Equal(
            new Dictionary<string, string> { [Ref(world.B1)] = "closed", [Ref(world.B2)] = "open" },
            result.BlockedByStates);
        Assert.Equal(new[] { Ref(world.Down) }, result.Blocks);
        Assert.Empty(result.MissingBlockedBy!);
        Assert.Empty(result.MissingBlocks!);
        Assert.Empty(result.UnexpectedBlockedBy!);
        Assert.Empty(result.UnexpectedBlocks!);
        Assert.Null(result.Error);
        Assert.Null(result.Detail);
    }

    [Fact]
    public async Task ReadOfAnIssueWithoutEdgesPrintsEmptyLists()
    {
        world.Lists(gh, 701, [], []);

        var outcome = await ReadAsync(701);

        Assert.Equal((ForgeIssueExit.Ok, "read"), (outcome.Exit, outcome.Result.Verdict));
        Assert.Empty(outcome.Result.BlockedBy!);
        Assert.Empty(outcome.Result.BlockedByStates!);
        Assert.Empty(outcome.Result.Blocks!);
    }

    [Fact]
    public async Task ReadStatesAnotherRepositorysBlocker()
    {
        world.Lists(gh, 701, [world.Foreign, world.B1], []);

        var outcome = await ReadAsync(701);

        Assert.Equal(ForgeIssueExit.Ok, outcome.Exit);
        Assert.Equal(
            new Dictionary<string, string> { [Ref(world.B1)] = "closed", [Ref(world.Foreign)] = "open" },
            outcome.Result.BlockedByStates);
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

        var outcome = await ReadAsync(701);

        Assert.Equal((ForgeIssueExit.ForgeError, "error", "payload_invalid"), (outcome.Exit, outcome.Result.Verdict, outcome.Result.Error));
        Assert.Null(outcome.Result.BlockedBy);
        Assert.Null(outcome.Result.BlockedByStates);
        Assert.Contains(Ref(world.B1), outcome.Result.Detail);
    }

    [Fact]
    public async Task OnlyReadNeedsAStateAndOnlyOfItsBlockers()
    {
        world.Lists(gh, 701, [world.B1], [Without(world.Down, "state")]);

        var read = await ReadAsync(701);

        Assert.Equal(ForgeIssueExit.Ok, read.Exit);
        Assert.Equal(new[] { Ref(world.Down) }, read.Result.Blocks);
        Assert.Equal(new Dictionary<string, string> { [Ref(world.B1)] = "closed" }, read.Result.BlockedByStates);

        world.Lists(gh, 701, [Without(world.B1, "state")], []);

        var linked = await world.Issue(gh).RunAsync(new LinkRequest(world.Slug, 701, [555], []), Token);

        Assert.Equal((ForgeIssueExit.Ok, "linked"), (linked.Exit, linked.Result.Verdict));
        Assert.Equal(new[] { Ref(world.B1) }, linked.Result.BlockedBy);
        Assert.Null(linked.Result.BlockedByStates);
    }

    [Fact]
    public async Task AFailedListingIsAnErrorAndNeverAnEmptyList()
    {
        gh.Respond(world.Listing(701, "blocked_by"), stdout: """[{"not": "a page"}]""");

        var outcome = await ReadAsync(701);

        Assert.Equal((ForgeIssueExit.ForgeError, "error", "payload_invalid"), (outcome.Exit, outcome.Result.Verdict, outcome.Result.Error));
        Assert.Null(outcome.Result.BlockedBy);
    }

    [Fact]
    public async Task AFailedListingOfTheBlockedSideIsAnError()
    {
        gh.Respond(world.Listing(701, "blocked_by"), stdout: new JsonArray(new JsonArray(world.B1)).ToJsonString());
        gh.Respond(world.Listing(701, "blocking"), stdout: """[{"not": "a page"}]""");

        var outcome = await ReadAsync(701);

        Assert.Equal((ForgeIssueExit.ForgeError, "error", "payload_invalid"), (outcome.Exit, outcome.Result.Verdict, outcome.Result.Error));
        Assert.Null(outcome.Result.BlockedBy);
        Assert.Null(outcome.Result.Blocks);
    }

    [Fact]
    public async Task ReadOfAPullRequestIsAnError()
    {
        var outcome = await ReadAsync(Number(world.Pr));

        Assert.Equal((ForgeIssueExit.ForgeError, "error", "not_an_issue"), (outcome.Exit, outcome.Result.Verdict, outcome.Result.Error));
    }
}
