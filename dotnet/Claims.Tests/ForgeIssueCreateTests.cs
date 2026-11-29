using global::System.Numerics;
using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using AgentTools.System;
using Xunit;
using static AgentTools.Claims.Tests.ForgeIssueWorld;

namespace AgentTools.Claims.Tests;

public sealed class ForgeIssueCreateTests : IDisposable
{
    private static readonly string[] Numbers = ["555", "688", "689", "701"];

    private readonly ForgeIssueWorld world = new();
    private readonly InMemoryGh gh = new();

    public ForgeIssueCreateTests()
    {
        world.AnswerLookups(gh);
    }

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    public void Dispose() => world.Dispose();

    private Task<ForgeIssueOutcome> File(IReadOnlyList<BigInteger> blockedBy, IReadOnlyList<BigInteger> blocks) =>
        world.Issue(gh).RunAsync(new CreateRequest(world.Slug, Title, Body, [], blockedBy, blocks), Token);

    private static int IndexOf(IReadOnlyList<IReadOnlyList<string>> calls, IReadOnlyList<string> argv) =>
        calls.ToList().FindIndex(call => call.SequenceEqual(argv));

    [Fact]
    public async Task CreatePostsOneLinkPerEdgeByDatabaseId()
    {
        world.CreatedWorld(gh, [world.B1, world.B2], [world.Down]);

        var outcome = await File([555, 688], [689]);

        var result = outcome.Result;
        Assert.Equal(ForgeIssueExit.Ok, outcome.Exit);
        Assert.Equal("created", result.Verdict);
        Assert.Equal(701, result.Issue);
        Assert.Equal(new[] { Ref(world.B1), Ref(world.B2) }, result.BlockedBy);
        Assert.Equal(new[] { Ref(world.Down) }, result.Blocks);
        Assert.Empty(result.MissingBlockedBy!);
        Assert.Empty(result.MissingBlocks!);
        Assert.Empty(result.UnexpectedBlockedBy!);
        Assert.Empty(result.UnexpectedBlocks!);
        Assert.Null(result.Error);
        var child = world.Child;
        Assert.Equal(
            new[] { world.Link(701, Id(world.B1)), world.Link(701, Id(world.B2)), world.Link(689, Id(child)) },
            world.Links(gh));
        foreach (var argv in world.Links(gh))
        {
            Assert.DoesNotContain(argv[^1].Split('=', 2)[1], Numbers);
        }

        var calls = gh.Calls;
        Assert.Equal(1, calls.Count(call => call.SequenceEqual(world.Create())));
        var filing = IndexOf(calls, world.Create());
        Assert.All(new BigInteger[] { 555, 688, 689 }, n => Assert.True(IndexOf(calls, world.Get(n)) is >= 0 and var at && at < filing));
    }

    [Fact]
    public async Task CreateWithNoEdgesPostsNoLink()
    {
        world.CreatedWorld(gh, [], []);

        var outcome = await File([], []);

        Assert.Equal(ForgeIssueExit.Ok, outcome.Exit);
        Assert.Equal("created", outcome.Result.Verdict);
        Assert.Empty(outcome.Result.BlockedBy!);
        Assert.Empty(outcome.Result.Blocks!);
        Assert.Empty(world.Links(gh));
        Assert.DoesNotContain(gh.Calls, call => call.SequenceEqual(world.Get(701)));
    }

    [Fact]
    public async Task LabelsArePassedToTheFiling()
    {
        world.CreatedWorld(gh, [], [], "agent:ready", "bug");

        var outcome = await world.Issue(gh).RunAsync(
            new CreateRequest(world.Slug, Title, Body, ["agent:ready", "bug"], [], []), Token);

        Assert.Equal((ForgeIssueExit.Ok, "created"), (outcome.Exit, outcome.Result.Verdict));
    }

    [Fact]
    public async Task AnyLabelNameIsPassedThrough()
    {
        var label = string.Join("-", "instruction", "budget", "raise");
        world.CreatedWorld(gh, [], [], label);

        var outcome = await world.Issue(gh).RunAsync(new CreateRequest(world.Slug, Title, Body, [label], [], []), Token);

        Assert.Equal((ForgeIssueExit.Ok, "created"), (outcome.Exit, outcome.Result.Verdict));
    }

    [Fact]
    public async Task AMissingLinkOnReadBackExitsNonzero()
    {
        world.CreatedWorld(gh, [world.B1], [world.Down]);

        var outcome = await File([555, 688], [689]);

        Assert.Equal(ForgeIssueExit.ForgeError, outcome.Exit);
        Assert.Equal("links_differ", outcome.Result.Verdict);
        Assert.Equal(701, outcome.Result.Issue);
        Assert.Equal(new BigInteger[] { 688 }, outcome.Result.MissingBlockedBy);
        Assert.Empty(outcome.Result.MissingBlocks!);
    }

    [Fact]
    public async Task AMissingBlocksLinkExitsNonzero()
    {
        world.CreatedWorld(gh, [world.B1, world.B2], []);

        var outcome = await File([555, 688], [689]);

        Assert.Equal((ForgeIssueExit.ForgeError, "links_differ"), (outcome.Exit, outcome.Result.Verdict));
        Assert.Equal(new BigInteger[] { 689 }, outcome.Result.MissingBlocks);
    }

    [Fact]
    public async Task AnUnexpectedLinkOnReadBackExitsNonzero()
    {
        world.CreatedWorld(gh, [world.B1, world.Down], []);

        var outcome = await File([555], []);

        Assert.Equal((ForgeIssueExit.ForgeError, "links_differ"), (outcome.Exit, outcome.Result.Verdict));
        Assert.Equal(new[] { Ref(world.Down) }, outcome.Result.UnexpectedBlockedBy);
    }

    [Fact]
    public async Task AForeignIssueSharingTheNumberIsNotTheLink()
    {
        world.CreatedWorld(gh, [world.Foreign], []);

        var outcome = await File([555], []);

        Assert.Equal((ForgeIssueExit.ForgeError, "links_differ", (BigInteger?)701), (outcome.Exit, outcome.Result.Verdict, outcome.Result.Issue));
        Assert.Equal(new BigInteger[] { 555 }, outcome.Result.MissingBlockedBy);
        Assert.Equal(new[] { "other/repo#555" }, outcome.Result.UnexpectedBlockedBy);
    }

    [Fact]
    public async Task AListingEntryWithoutAnIdIsPayloadInvalid()
    {
        world.CreatedWorld(gh, [Without(world.B1, "id")], []);

        var outcome = await File([555], []);

        Assert.Equal((ForgeIssueExit.ForgeError, "error", "payload_invalid", (BigInteger?)701), (outcome.Exit, outcome.Result.Verdict, outcome.Result.Error, outcome.Result.Issue));
    }

    [Fact]
    public async Task APullRequestNumberFilesNothing()
    {
        var outcome = await File([709], []);

        Assert.Equal((ForgeIssueExit.ForgeError, "error", "not_an_issue"), (outcome.Exit, outcome.Result.Verdict, outcome.Result.Error));
        Assert.Null(outcome.Result.Issue);
        Assert.Empty(world.Posts(gh));
    }

    [Fact]
    public async Task AnUnknownNumberFilesNothing()
    {
        gh.NotFound(world.Get(999));

        var outcome = await File([], [999]);

        Assert.Equal((ForgeIssueExit.ForgeError, "error", "gh_failed"), (outcome.Exit, outcome.Result.Verdict, outcome.Result.Error));
        Assert.Null(outcome.Result.Issue);
        Assert.Empty(world.Posts(gh));
    }

    // GitHub redirects a transferred issue's lookup; the destination's same-numbered issue carries a foreign
    // database id and must not be posted as a dependency.
    [Theory]
    [InlineData(555, false)]
    [InlineData(689, true)]
    public async Task ATransferredIssueAnsweredByAnotherRepositoryFilesNothing(int number, bool blocks)
    {
        gh.Respond(world.Get(number), stdout: With(world.Foreign, "number", number).ToJsonString());

        var outcome = blocks ? await File([], [number]) : await File([number], []);

        Assert.Equal((ForgeIssueExit.ForgeError, "payload_invalid"), (outcome.Exit, outcome.Result.Error));
        Assert.Null(outcome.Result.Issue);
        Assert.Empty(world.Posts(gh));
    }

    [Fact]
    public async Task ALookupWithoutARepositoryUrlFilesNothing()
    {
        gh.Respond(world.Get(555), stdout: Without(world.B1, "repository_url").ToJsonString());

        var outcome = await File([555], []);

        Assert.Equal((ForgeIssueExit.ForgeError, "payload_invalid"), (outcome.Exit, outcome.Result.Error));
        Assert.Null(outcome.Result.Issue);
        Assert.Empty(world.Posts(gh));
    }

    [Fact]
    public async Task TheRepositoryIsMatchedCaseInsensitively()
    {
        var upper = With(world.B1, "repository_url", "https://api.github.com/repos/" + world.Slug.ToUpperInvariant());
        world.CreatedWorld(gh, [world.B1], []);
        gh.Respond(world.Get(555), stdout: upper.ToJsonString());

        var outcome = await File([555], []);

        Assert.Equal((ForgeIssueExit.Ok, "created"), (outcome.Exit, outcome.Result.Verdict));
    }

    [Fact]
    public async Task APayloadAnsweringAnotherNumberFilesNothing()
    {
        gh.Respond(world.Get(555), stdout: world.B2.ToJsonString());

        var outcome = await File([555], []);

        Assert.Equal((ForgeIssueExit.ForgeError, "payload_invalid"), (outcome.Exit, outcome.Result.Error));
        Assert.Null(outcome.Result.Issue);
        Assert.Empty(world.Posts(gh));
    }

    [Fact]
    public async Task AFailedFilingCallIsReportedUnconfirmed()
    {
        gh.Respond(world.Create(), exit: 1, stderr: "gh: Bad Gateway (HTTP 502)");

        var outcome = await File([555], []);

        Assert.Equal((ForgeIssueExit.ForgeError, "error", "create_unconfirmed"), (outcome.Exit, outcome.Result.Verdict, outcome.Result.Error));
        Assert.Null(outcome.Result.Issue);
        Assert.Equal("gh_failed: gh: Bad Gateway (HTTP 502)", outcome.Result.Detail);
        Assert.Empty(world.Links(gh));
    }

    [Fact]
    public async Task ALostFilingResponseIsReportedUnconfirmed()
    {
        gh.TimeOut(world.Create());

        var outcome = await File([555], []);

        Assert.Equal((ForgeIssueExit.ForgeError, "create_unconfirmed"), (outcome.Exit, outcome.Result.Error));
        Assert.Null(outcome.Result.Issue);
        Assert.StartsWith("gh_timeout: ", outcome.Result.Detail);
        Assert.Empty(world.Links(gh));
    }

    [Fact]
    public async Task AFailedLinkNamesTheFiledIssue()
    {
        gh.Respond(world.Create(), stdout: world.Child.ToJsonString());
        gh.Respond(world.Link(701, Id(world.B1)), exit: 1, stderr: "gh: Validation Failed (HTTP 422)");

        var outcome = await File([555], []);

        Assert.Equal((ForgeIssueExit.ForgeError, "error", "gh_failed", (BigInteger?)701), (outcome.Exit, outcome.Result.Verdict, outcome.Result.Error, outcome.Result.Issue));
    }
}
