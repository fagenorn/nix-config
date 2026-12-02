using global::System.Text.Json.Nodes;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;
using Xunit;

namespace AgentTools.Claims.Tests;

/// <summary>The ref-primitive tests of RefTest in tests/test_forge_markers.py (read, create, node id, default branch, pull
/// state), run on <see cref="ForgeRefsWorld"/>, and the two primitives RefTest leaves untested.</summary>
public sealed class ForgeMarkersRefTests
{
    private const string Slug = ForgeRefsWorld.Slug;
    private const string Ref = ForgeRefsWorld.Ref;

    private static readonly string OidA = ForgeRefsWorld.OidA;
    private static readonly string OidB = ForgeRefsWorld.OidB;

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private static async Task<ForgeError> Failure(Func<Task> call) => await Assert.ThrowsAsync<ForgeError>(call);

    [Fact]
    public async Task ReadRefPresentAndAbsent()
    {
        var world = new ForgeRefsWorld([KeyValuePair.Create(Ref, OidA)]);

        Assert.Equal(OidA, await ForgeMarkers.ReadRefAsync(world.Forge, Slug, Ref, Token));
        Assert.Null(await ForgeMarkers.ReadRefAsync(world.Forge, Slug, "refs/agent-locks/land/dev", Token));
        Assert.Equal(["api", $"repos/{Slug}/git/ref/agent-locks/land/main"], world.Calls[0]);
    }

    [Fact]
    public async Task MatchingRefsListsAPrefixAndPullOpenReadsOneState()
    {
        var wait = "refs/agent-locks/land-wait/main/";
        var world = new ForgeRefsWorld(
        [
            KeyValuePair.Create(Ref, OidA),
            KeyValuePair.Create(wait + "5-7-9", OidB),
            KeyValuePair.Create("refs/agent-locks/land-wait/main-x/1-2-3", OidA),
        ]);

        Assert.Equal(
            new Dictionary<string, string> { [wait + "5-7-9"] = OidB },
            await ForgeMarkers.MatchingRefsAsync(world.Forge, Slug, wait, Token));
        Assert.Equal(["api", $"repos/{Slug}/git/matching-refs/agent-locks/land-wait/main"], world.Calls[0]);

        foreach (var (number, state) in new[] { (7, "open"), (8, "closed") })
        {
            world.Scripted.Respond(["api", $"repos/{Slug}/pulls/{number}"], stdout: new JsonObject { ["number"] = number, ["state"] = state }.ToJsonString());
        }

        world.Scripted.NotFound(["api", $"repos/{Slug}/pulls/9"]);
        List<bool> open = [];
        foreach (var number in new[] { 7, 8, 9 })
        {
            open.Add(await ForgeMarkers.PullOpenAsync(world.Forge, Slug, number, Token));
        }

        Assert.Equal([true, false, false], open);
    }

    [Fact]
    public async Task CreateRefOnceThen422()
    {
        var world = new ForgeRefsWorld();

        Assert.True(await ForgeMarkers.CreateRefAsync(world.Forge, Slug, Ref, OidA, Token));
        Assert.False(await ForgeMarkers.CreateRefAsync(world.Forge, Slug, Ref, OidB, Token));
        Assert.Equal(new Dictionary<string, string> { [Ref] = OidA }, world.Refs());
        Assert.Equal(["api", "-X", "POST", $"repos/{Slug}/git/refs", "-f", $"ref={Ref}", "-f", $"sha={OidA}"], world.Calls[0]);
    }

    [Fact]
    public async Task NodeId()
    {
        var world = new ForgeRefsWorld();

        Assert.Equal(ForgeRefsWorld.Node, await ForgeMarkers.RepoNodeIdAsync(world.Forge, Slug, Token));
    }

    [Fact]
    public async Task NodeIdOutsideTheGrammarIsInvalid()
    {
        var world = new ForgeRefsWorld();
        world.Scripted.Respond(["api", $"repos/{Slug}", "--jq", ".node_id"], stdout: "not a node id\n");
        var scripted = new Forge(world.Scripted, NullLogger<Forge>.Instance);

        var error = await Failure(() => ForgeMarkers.RepoNodeIdAsync(scripted, Slug, Token));

        Assert.Equal("payload_invalid", error.Code);
    }

    [Fact]
    public async Task RefStoreDefaultIsNotShared()
    {
        var first = new ForgeRefsWorld();
        await ForgeMarkers.CreateRefAsync(first.Forge, Slug, Ref, OidA, Token);

        Assert.Empty(new ForgeRefsWorld().Refs());
    }

    [Fact]
    public async Task DefaultBranch()
    {
        var world = new ForgeRefsWorld();
        string[] argv = ["api", $"repos/{Slug}", "--jq", ".default_branch"];

        world.Scripted.Respond(argv, stdout: "main\n");
        Assert.Equal("main", await ForgeMarkers.DefaultBranchAsync(world.Forge, Slug, Token));

        world.Scripted.Respond(argv, stdout: "null\n");
        var error = await Failure(() => ForgeMarkers.DefaultBranchAsync(world.Forge, Slug, Token));
        Assert.Equal("payload_invalid", error.Code);
    }

    // Not in RefTest: commit_parent and try_create_ref are read from the Python source.
    [Fact]
    public async Task CommitParentIsTheFirstParentAndTryCreateRefReturnsAForgeFailure()
    {
        var world = new ForgeRefsWorld();
        string[] commit = ["api", $"repos/{Slug}/git/commits/{OidA}"];

        world.Scripted.Respond(commit, stdout: new JsonObject { ["parents"] = new JsonArray(new JsonObject { ["sha"] = OidB }, new JsonObject { ["sha"] = OidA }) }.ToJsonString());
        Assert.Equal(OidB, await ForgeMarkers.CommitParentAsync(world.Forge, Slug, OidA, Token));
        world.Scripted.Respond(commit, stdout: "{\"parents\":[]}");
        Assert.Null(await ForgeMarkers.CommitParentAsync(world.Forge, Slug, OidA, Token));
        world.Scripted.Respond(commit, stdout: "{\"parents\":[{\"sha\":\"nope\"}]}");
        Assert.Equal("payload_invalid", (await Failure(() => ForgeMarkers.CommitParentAsync(world.Forge, Slug, OidA, Token))).Code);

        Assert.Null(await ForgeMarkers.TryCreateRefAsync(world.Forge, Slug, Ref, OidA, Token));
        var refused = await ForgeMarkers.TryCreateRefAsync(world.Forge, Slug, Ref, OidB, Token);
        Assert.Equal("gh_failed", refused?.Code);
        Assert.Equal(new Dictionary<string, string> { [Ref] = OidA }, world.Refs());

        string[] post = ["api", "-X", "POST", $"repos/{Slug}/git/refs", "-f", "ref=refs/x", "-f", $"sha={OidA}"];
        var timeouts = new InMemoryGh();
        timeouts.TimeOut(post);
        var timedOut = await ForgeMarkers.TryCreateRefAsync(new Forge(timeouts, NullLogger<Forge>.Instance), Slug, "refs/x", OidA, Token);
        Assert.Equal("gh_timeout", timedOut?.Code);

        timeouts.Unstartable = true;
        var missing = await Failure(() => ForgeMarkers.TryCreateRefAsync(new Forge(timeouts, NullLogger<Forge>.Instance), Slug, "refs/x", OidA, Token));
        Assert.Equal("gh_missing", missing.Code);
    }
}
