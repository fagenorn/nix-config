using global::System.Numerics;
using global::System.Text.Json.Nodes;
using AgentTools.System;
using Xunit;
using static AgentTools.Claims.Tests.ForgeIssueWorld;

namespace AgentTools.Claims.Tests;

public sealed class ForgeIssueLinkTests : IDisposable
{
    private readonly ForgeIssueWorld world = new();
    private readonly InMemoryGh gh = new();

    public ForgeIssueLinkTests()
    {
        world.AnswerLookups(gh);
        gh.Respond(world.Get(701), stdout: world.Child.ToJsonString());
    }

    public void Dispose() => world.Dispose();

    /// <summary>Once the link is posted, the forge lists <paramref name="blockedBy"/> and
    /// <paramref name="blocking"/>.</summary>
    private void Posting(IReadOnlyList<string> link, JsonObject[] blockedBy, JsonObject[] blocking) =>
        gh.WhenCalled(link, () => world.Lists(gh, 701, blockedBy, blocking));

    [Fact]
    public async Task LinkPostsOnlyTheMissingEdgesThenReadsBack()
    {
        world.Lists(gh, 701, [world.B1], []);
        var child = world.Child;
        foreach (var argv in new[] { world.Link(701, Id(world.B2)), world.Link(689, Id(child)) })
        {
            gh.Respond(argv, stdout: child.ToJsonString());
            Posting(argv, [world.B1, world.B2], [world.Down]);
        }

        var (exit, line) = await world.LinkCmd(gh, "--blocked-by", "555", "--blocked-by", "688", "--blocks", "689");

        Assert.Equal((ForgeIssueExit.Ok, "linked"), (exit, Str(line, "verdict")));
        Assert.Equal(new[] { Ref(world.B1), Ref(world.B2) }, Strs(line, "blocked_by"));
        Assert.Equal(new[] { Ref(world.Down) }, Strs(line, "blocks"));
        Assert.Equal(new[] { world.Link(701, Id(world.B2)), world.Link(689, Id(child)) }, world.Links(gh));
    }

    [Fact]
    public async Task LinkWithEveryEdgePresentPostsNothing()
    {
        world.Lists(gh, 701, [world.B1, world.Down], []);

        var (exit, line) = await world.LinkCmd(gh, "--blocked-by", "555");

        Assert.Equal((ForgeIssueExit.Ok, "linked"), (exit, Str(line, "verdict")));
        Assert.Empty(Strs(line, "unexpected_blocked_by")!);
        Assert.Empty(world.Posts(gh));
    }

    [Fact]
    public async Task LinkTreatsAForeignIssueSharingTheNumberAsMissing()
    {
        world.Lists(gh, 701, [world.Foreign], []);
        var post = world.Link(701, Id(world.B1));
        gh.Respond(post, stdout: world.Child.ToJsonString());
        Posting(post, [world.Foreign, world.B1], []);

        var (exit, line) = await world.LinkCmd(gh, "--blocked-by", "555");

        Assert.Equal((ForgeIssueExit.Ok, "linked"), (exit, Str(line, "verdict")));
        Assert.Equal(new[] { Ref(world.B1), Ref(world.Foreign) }.Order(StringComparer.Ordinal), Strs(line, "blocked_by"));
        Assert.Equal(new[] { post }, world.Links(gh));
    }

    // GitHub redirects a transferred issue's number to its new home; --blocked-by alone must still
    // resolve the issue against the repository before listing, posting or reading back.
    [Fact]
    public async Task LinkOfATransferredIssueAnsweringFromAForeignRepositoryPostsNothing()
    {
        gh.Respond(world.Get(701), stdout: With(world.Child, "repository_url", world.Foreign["repository_url"]!.GetValue<string>()).ToJsonString());
        world.Lists(gh, 701, [world.B1], []);
        gh.Respond(world.Link(701, Id(world.B2)), stdout: world.Child.ToJsonString());

        var (exit, line) = await world.LinkCmd(gh, "--blocked-by", "688");

        Assert.Equal((ForgeIssueExit.ForgeError, "error", "payload_invalid", (BigInteger?)701), (exit, Str(line, "verdict"), Str(line, "error"), Num(line, "issue")));
        Assert.Empty(world.Posts(gh));
    }

    [Fact]
    public async Task LinkWhoseReadBackHoldsOnlyTheForeignIssueExitsNonzero()
    {
        world.Lists(gh, 701, [world.Foreign], []);
        gh.Respond(world.Link(701, Id(world.B1)), stdout: world.Child.ToJsonString());

        var (exit, line) = await world.LinkCmd(gh, "--blocked-by", "555");

        Assert.Equal((ForgeIssueExit.ForgeError, "links_differ", (BigInteger?)701), (exit, Str(line, "verdict"), Num(line, "issue")));
        Assert.Equal(new BigInteger[] { 555 }, Nums(line, "missing_blocked_by"));
    }

    [Fact]
    public async Task LinkWhoseReadBackLacksAnEdgeExitsNonzero()
    {
        world.Lists(gh, 701, [world.B1], []);
        gh.Respond(world.Link(701, Id(world.B2)), stdout: world.Child.ToJsonString());

        var (exit, line) = await world.LinkCmd(gh, "--blocked-by", "688");

        Assert.Equal((ForgeIssueExit.ForgeError, "links_differ", (BigInteger?)701), (exit, Str(line, "verdict"), Num(line, "issue")));
        Assert.Equal(new BigInteger[] { 688 }, Nums(line, "missing_blocked_by"));
    }
}
