using global::System.Numerics;
using global::System.Text.Json.Nodes;
using AgentTools.Claims;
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

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    public void Dispose() => world.Dispose();

    private Task<ForgeIssueOutcome> LinkAsync(IReadOnlyList<BigInteger> blockedBy, IReadOnlyList<BigInteger> blocks) =>
        world.Issue(gh).RunAsync(new LinkRequest(world.Slug, 701, blockedBy, blocks), Token);

    /// <summary>Once the link is posted, the forge lists <paramref name="blockedBy"/> and <paramref name="blocking"/>.</summary>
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

        var outcome = await LinkAsync([555, 688], [689]);

        Assert.Equal((ForgeIssueExit.Ok, "linked"), (outcome.Exit, outcome.Result.Verdict));
        Assert.Equal(new[] { Ref(world.B1), Ref(world.B2) }, outcome.Result.BlockedBy);
        Assert.Equal(new[] { Ref(world.Down) }, outcome.Result.Blocks);
        Assert.Equal(new[] { world.Link(701, Id(world.B2)), world.Link(689, Id(child)) }, world.Links(gh));
    }

    [Fact]
    public async Task LinkWithEveryEdgePresentPostsNothing()
    {
        world.Lists(gh, 701, [world.B1, world.Down], []);

        var outcome = await LinkAsync([555], []);

        Assert.Equal((ForgeIssueExit.Ok, "linked"), (outcome.Exit, outcome.Result.Verdict));
        Assert.Empty(outcome.Result.UnexpectedBlockedBy!);
        Assert.Empty(world.Posts(gh));
    }

    [Fact]
    public async Task LinkTreatsAForeignIssueSharingTheNumberAsMissing()
    {
        world.Lists(gh, 701, [world.Foreign], []);
        var post = world.Link(701, Id(world.B1));
        gh.Respond(post, stdout: world.Child.ToJsonString());
        Posting(post, [world.Foreign, world.B1], []);

        var outcome = await LinkAsync([555], []);

        Assert.Equal((ForgeIssueExit.Ok, "linked"), (outcome.Exit, outcome.Result.Verdict));
        Assert.Equal(new[] { Ref(world.B1), Ref(world.Foreign) }.Order(StringComparer.Ordinal), outcome.Result.BlockedBy);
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

        var outcome = await LinkAsync([688], []);

        Assert.Equal((ForgeIssueExit.ForgeError, "error", "payload_invalid", (BigInteger?)701), (outcome.Exit, outcome.Result.Verdict, outcome.Result.Error, outcome.Result.Issue));
        Assert.Empty(world.Posts(gh));
    }

    [Fact]
    public async Task LinkWhoseReadBackHoldsOnlyTheForeignIssueExitsNonzero()
    {
        world.Lists(gh, 701, [world.Foreign], []);
        gh.Respond(world.Link(701, Id(world.B1)), stdout: world.Child.ToJsonString());

        var outcome = await LinkAsync([555], []);

        Assert.Equal((ForgeIssueExit.ForgeError, "links_differ", (BigInteger?)701), (outcome.Exit, outcome.Result.Verdict, outcome.Result.Issue));
        Assert.Equal(new BigInteger[] { 555 }, outcome.Result.MissingBlockedBy);
    }

    [Fact]
    public async Task LinkWhoseReadBackLacksAnEdgeExitsNonzero()
    {
        world.Lists(gh, 701, [world.B1], []);
        gh.Respond(world.Link(701, Id(world.B2)), stdout: world.Child.ToJsonString());

        var outcome = await LinkAsync([688], []);

        Assert.Equal((ForgeIssueExit.ForgeError, "links_differ", (BigInteger?)701), (outcome.Exit, outcome.Result.Verdict, outcome.Result.Issue));
        Assert.Equal(new BigInteger[] { 688 }, outcome.Result.MissingBlockedBy);
    }
}
