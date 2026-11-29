using global::System.Numerics;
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

    public void Dispose() => world.Dispose();

    private static int IndexOf(IReadOnlyList<IReadOnlyList<string>> calls, IReadOnlyList<string> argv) =>
        calls.ToList().FindIndex(call => call.SequenceEqual(argv));

    [Fact]
    public async Task CreatePostsOneLinkPerEdgeByDatabaseId()
    {
        world.CreatedWorld(gh, [world.B1, world.B2], [world.Down]);

        var (exit, line) = await world.File(gh, "--blocked-by", "555", "--blocked-by", "688", "--blocks", "689");

        Assert.Equal(ForgeIssueExit.Ok, exit);
        Assert.Equal("created", Str(line, "verdict"));
        Assert.Equal((BigInteger?)701, Num(line, "issue"));
        Assert.Equal(new[] { Ref(world.B1), Ref(world.B2) }, Strs(line, "blocked_by"));
        Assert.Equal(new[] { Ref(world.Down) }, Strs(line, "blocks"));
        Assert.Empty(Nums(line, "missing_blocked_by")!);
        Assert.Empty(Nums(line, "missing_blocks")!);
        Assert.Empty(Strs(line, "unexpected_blocked_by")!);
        Assert.Empty(Strs(line, "unexpected_blocks")!);
        Assert.Null(Str(line, "error"));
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

        var (exit, line) = await world.File(gh);

        Assert.Equal(ForgeIssueExit.Ok, exit);
        Assert.Equal("created", Str(line, "verdict"));
        Assert.Empty(Strs(line, "blocked_by")!);
        Assert.Empty(Strs(line, "blocks")!);
        Assert.Empty(world.Links(gh));
        Assert.DoesNotContain(gh.Calls, call => call.SequenceEqual(world.Get(701)));
    }

    [Fact]
    public async Task LabelsArePassedToTheFiling()
    {
        world.CreatedWorld(gh, [], [], "agent:ready", "bug");

        var (exit, line) = await world.File(gh, "--label", "agent:ready", "--label", "bug");

        Assert.Equal((ForgeIssueExit.Ok, "created"), (exit, Str(line, "verdict")));
    }

    [Fact]
    public async Task AnyLabelNameIsPassedThrough()
    {
        var label = string.Join("-", "instruction", "budget", "raise");
        world.CreatedWorld(gh, [], [], label);

        var (exit, line) = await world.File(gh, "--label", label);

        Assert.Equal((ForgeIssueExit.Ok, "created"), (exit, Str(line, "verdict")));
    }

    [Fact]
    public async Task AMissingLinkOnReadBackExitsNonzero()
    {
        world.CreatedWorld(gh, [world.B1], [world.Down]);

        var (exit, line) = await world.File(gh, "--blocked-by", "555", "--blocked-by", "688", "--blocks", "689");

        Assert.Equal(ForgeIssueExit.ForgeError, exit);
        Assert.Equal("links_differ", Str(line, "verdict"));
        Assert.Equal((BigInteger?)701, Num(line, "issue"));
        Assert.Equal(new BigInteger[] { 688 }, Nums(line, "missing_blocked_by"));
        Assert.Empty(Nums(line, "missing_blocks")!);
    }

    [Fact]
    public async Task AMissingBlocksLinkExitsNonzero()
    {
        world.CreatedWorld(gh, [world.B1, world.B2], []);

        var (exit, line) = await world.File(gh, "--blocked-by", "555", "--blocked-by", "688", "--blocks", "689");

        Assert.Equal((ForgeIssueExit.ForgeError, "links_differ"), (exit, Str(line, "verdict")));
        Assert.Equal(new BigInteger[] { 689 }, Nums(line, "missing_blocks"));
    }

    [Fact]
    public async Task AnUnexpectedLinkOnReadBackExitsNonzero()
    {
        world.CreatedWorld(gh, [world.B1, world.Down], []);

        var (exit, line) = await world.File(gh, "--blocked-by", "555");

        Assert.Equal((ForgeIssueExit.ForgeError, "links_differ"), (exit, Str(line, "verdict")));
        Assert.Equal(new[] { Ref(world.Down) }, Strs(line, "unexpected_blocked_by"));
    }

    [Fact]
    public async Task AForeignIssueSharingTheNumberIsNotTheLink()
    {
        world.CreatedWorld(gh, [world.Foreign], []);

        var (exit, line) = await world.File(gh, "--blocked-by", "555");

        Assert.Equal((ForgeIssueExit.ForgeError, "links_differ", (BigInteger?)701), (exit, Str(line, "verdict"), Num(line, "issue")));
        Assert.Equal(new BigInteger[] { 555 }, Nums(line, "missing_blocked_by"));
        Assert.Equal(new[] { "other/repo#555" }, Strs(line, "unexpected_blocked_by"));
    }

    [Fact]
    public async Task AListingEntryWithoutAnIdIsPayloadInvalid()
    {
        world.CreatedWorld(gh, [Without(world.B1, "id")], []);

        var (exit, line) = await world.File(gh, "--blocked-by", "555");

        Assert.Equal((ForgeIssueExit.ForgeError, "error", "payload_invalid", (BigInteger?)701), (exit, Str(line, "verdict"), Str(line, "error"), Num(line, "issue")));
    }

    [Fact]
    public async Task APullRequestNumberFilesNothing()
    {
        var (exit, line) = await world.File(gh, "--blocked-by", "709");

        Assert.Equal((ForgeIssueExit.ForgeError, "error", "not_an_issue"), (exit, Str(line, "verdict"), Str(line, "error")));
        Assert.Null(Num(line, "issue"));
        Assert.Empty(world.Posts(gh));
    }

    [Fact]
    public async Task AnUnknownNumberFilesNothing()
    {
        gh.NotFound(world.Get(999));

        var (exit, line) = await world.File(gh, "--blocks", "999");

        Assert.Equal((ForgeIssueExit.ForgeError, "error", "gh_failed"), (exit, Str(line, "verdict"), Str(line, "error")));
        Assert.Null(Num(line, "issue"));
        Assert.Empty(world.Posts(gh));
    }

    // GitHub redirects a transferred issue's lookup; the destination's same-numbered issue carries a foreign
    // database id and must not be posted as a dependency.
    [Theory]
    [InlineData(555, "--blocked-by")]
    [InlineData(689, "--blocks")]
    public async Task ATransferredIssueAnsweredByAnotherRepositoryFilesNothing(int number, string flag)
    {
        gh.Respond(world.Get(number), stdout: With(world.Foreign, "number", number).ToJsonString());

        var (exit, line) = await world.File(gh, flag, number.ToString(global::System.Globalization.CultureInfo.InvariantCulture));

        Assert.Equal((ForgeIssueExit.ForgeError, "payload_invalid"), (exit, Str(line, "error")));
        Assert.Null(Num(line, "issue"));
        Assert.Empty(world.Posts(gh));
    }

    [Fact]
    public async Task ALookupWithoutARepositoryUrlFilesNothing()
    {
        gh.Respond(world.Get(555), stdout: Without(world.B1, "repository_url").ToJsonString());

        var (exit, line) = await world.File(gh, "--blocked-by", "555");

        Assert.Equal((ForgeIssueExit.ForgeError, "payload_invalid"), (exit, Str(line, "error")));
        Assert.Null(Num(line, "issue"));
        Assert.Empty(world.Posts(gh));
    }

    [Fact]
    public async Task TheRepositoryIsMatchedCaseInsensitively()
    {
        var upper = With(world.B1, "repository_url", "https://api.github.com/repos/" + world.Slug.ToUpperInvariant());
        world.CreatedWorld(gh, [world.B1], []);
        gh.Respond(world.Get(555), stdout: upper.ToJsonString());

        var (exit, line) = await world.File(gh, "--blocked-by", "555");

        Assert.Equal((ForgeIssueExit.Ok, "created"), (exit, Str(line, "verdict")));
    }

    [Fact]
    public async Task APayloadAnsweringAnotherNumberFilesNothing()
    {
        gh.Respond(world.Get(555), stdout: world.B2.ToJsonString());

        var (exit, line) = await world.File(gh, "--blocked-by", "555");

        Assert.Equal((ForgeIssueExit.ForgeError, "payload_invalid"), (exit, Str(line, "error")));
        Assert.Null(Num(line, "issue"));
        Assert.Empty(world.Posts(gh));
    }

    [Fact]
    public async Task AFailedFilingCallIsReportedUnconfirmed()
    {
        gh.Respond(world.Create(), exit: 1, stderr: "gh: Bad Gateway (HTTP 502)");

        var (exit, line) = await world.File(gh, "--blocked-by", "555");

        Assert.Equal((ForgeIssueExit.ForgeError, "error", "create_unconfirmed"), (exit, Str(line, "verdict"), Str(line, "error")));
        Assert.Null(Num(line, "issue"));
        Assert.Equal("gh_failed: gh: Bad Gateway (HTTP 502)", Str(line, "detail"));
        Assert.Empty(world.Links(gh));
    }

    [Fact]
    public async Task ALostFilingResponseIsReportedUnconfirmed()
    {
        gh.TimeOut(world.Create());

        var (exit, line) = await world.File(gh, "--blocked-by", "555");

        Assert.Equal((ForgeIssueExit.ForgeError, "create_unconfirmed"), (exit, Str(line, "error")));
        Assert.Null(Num(line, "issue"));
        Assert.StartsWith("gh_timeout: ", Str(line, "detail"));
        Assert.Empty(world.Links(gh));
    }

    [Fact]
    public async Task AFailedLinkNamesTheFiledIssue()
    {
        gh.Respond(world.Create(), stdout: world.Child.ToJsonString());
        gh.Respond(world.Link(701, Id(world.B1)), exit: 1, stderr: "gh: Validation Failed (HTTP 422)");

        var (exit, line) = await world.File(gh, "--blocked-by", "555");

        Assert.Equal((ForgeIssueExit.ForgeError, "error", "gh_failed", (BigInteger?)701), (exit, Str(line, "verdict"), Str(line, "error"), Num(line, "issue")));
    }
}
