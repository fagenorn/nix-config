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
    public async Task AUrlEncodedRefNameIsCreatedAndReadBack()
    {
        var world = new ForgeRefsWorld();
        const string Name = "refs/heads/topic#1";

        Assert.True(await ForgeMarkers.CreateRefAsync(world.Forge, Slug, Name, OidA, Token));
        Assert.Equal(["api", $"repos/{Slug}/git/ref/heads/topic%231"], await ReadCall(world, Name));
        Assert.Equal(OidA, await ForgeMarkers.ReadRefAsync(world.Forge, Slug, Name, Token));
        Assert.Equal(
            new Dictionary<string, string> { [Name] = OidA },
            await ForgeMarkers.MatchingRefsAsync(world.Forge, Slug, "refs/heads/topic#", Token));
    }

    private static async Task<IReadOnlyList<string>> ReadCall(ForgeRefsWorld world, string name)
    {
        await ForgeMarkers.ReadRefAsync(world.Forge, Slug, name, Token);
        return world.Calls[^1];
    }

    [Fact]
    public async Task AJsonNullAnswerIsAnAbsentRefAndAnAbsentPull()
    {
        var gh = new InMemoryGh();
        gh.Respond(["api", $"repos/{Slug}/git/ref/agent-locks/land/main"], stdout: "null");
        gh.Respond(["api", $"repos/{Slug}/pulls/7"], stdout: "null\n");
        var forge = new Forge(gh, NullLogger<Forge>.Instance);

        Assert.Null(await ForgeMarkers.ReadRefAsync(forge, Slug, Ref, Token));
        Assert.False(await ForgeMarkers.PullOpenAsync(forge, Slug, 7, Token));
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

    [Fact]
    public async Task CasMovesOnlyFromTheObservedOid()
    {
        var world = new ForgeRefsWorld([KeyValuePair.Create(Ref, OidA)]);

        Assert.Equal("gh_failed", (await ForgeMarkers.CasRefAsync(world.Forge, Slug, ForgeRefsWorld.Node, Ref, OidB, OidB, Token))?.Code);
        Assert.Equal(new Dictionary<string, string> { [Ref] = OidA }, world.Refs());
        Assert.Null(await ForgeMarkers.CasRefAsync(world.Forge, Slug, ForgeRefsWorld.Node, Ref, OidA, OidB, Token));
        Assert.Equal(new Dictionary<string, string> { [Ref] = OidB }, world.Refs());
        Assert.Equal(
            ["api", "graphql", "-f", $"query={ForgeMarkers.UpdateRefs}", "-f", $"repositoryId={ForgeRefsWorld.Node}", "-f", $"name={Ref}", "-f", $"before={OidA}", "-f", $"after={OidB}"],
            world.Calls[^1]);
        var sent = world.Calls[^1][3]; // the query field as sent: the mutation binds the observed oid as beforeOid
        Assert.Contains("beforeOid: $before", sent, StringComparison.Ordinal);
        Assert.Contains("afterOid: $after", sent, StringComparison.Ordinal);
        Assert.Contains("force: true", sent, StringComparison.Ordinal);
    }

    [Fact]
    public async Task CasDeleteOnlyFromTheObservedOid()
    {
        var world = new ForgeRefsWorld([KeyValuePair.Create(Ref, OidA)]);

        Assert.Equal("gh_failed", (await Cas(world, OidB, ForgeMarkers.ZeroOid))?.Code);
        Assert.Equal(new Dictionary<string, string> { [Ref] = OidA }, world.Refs());
        Assert.Null(await Cas(world, OidA, ForgeMarkers.ZeroOid));
        Assert.Empty(world.Refs());
        Assert.Equal("gh_failed", (await Cas(world, OidA, ForgeMarkers.ZeroOid))?.Code);
    }

    [Fact]
    public async Task ALyingCasReportsFailureButApplied()
    {
        var world = new ForgeRefsWorld([KeyValuePair.Create(Ref, OidA)], casLies: 1);

        Assert.Equal("gh_failed", (await Cas(world, OidA, OidB))?.Code);
        Assert.Equal(OidB, await ForgeMarkers.ReadRefAsync(world.Forge, Slug, Ref, Token));
    }

    [Fact]
    public async Task CasKeepsTheFailureCode()
    {
        string[] swap =
        [
            "api", "graphql", "-f", $"query={ForgeMarkers.UpdateRefs}", "-f", $"repositoryId={ForgeRefsWorld.Node}", "-f", $"name={Ref}",
            "-f", $"before={OidA}", "-f", $"after={OidB}",
        ];
        var gh = new InMemoryGh();
        var forge = new Forge(gh, NullLogger<Forge>.Instance);

        gh.Respond(swap, exit: 1, stderr: "gh: Unprocessable Entity (HTTP 422)");
        var failed = await ForgeMarkers.CasRefAsync(forge, Slug, ForgeRefsWorld.Node, Ref, OidA, OidB, Token);
        Assert.Equal(("gh_failed", false), (failed?.Code, failed?.Transient));

        gh.TimeOut(swap);
        var timedOut = await ForgeMarkers.CasRefAsync(forge, Slug, ForgeRefsWorld.Node, Ref, OidA, OidB, Token);
        Assert.Equal(("gh_timeout", true), (timedOut?.Code, timedOut?.Transient));

        gh.Unstartable = true;
        var missing = await Failure(() => ForgeMarkers.CasRefAsync(forge, Slug, ForgeRefsWorld.Node, Ref, OidA, OidB, Token));
        Assert.Equal("gh_missing", missing.Code);
    }

    [Theory]
    [InlineData("{\"data\":{\"updateRefs\":{\"clientMutationId\":null}},\"errors\":[{\"message\":\"x\"}]}")]
    [InlineData("{\"data\":{\"updateRefs\":null}}")]
    public async Task CasAnsweringErrorsWithExitZeroIsNotApplied(string payload)
    {
        var gh = new InMemoryGh();
        gh.Respond(
            ["api", "graphql", "-f", $"query={ForgeMarkers.UpdateRefs}", "-f", $"repositoryId={ForgeRefsWorld.Node}", "-f", $"name={Ref}", "-f", $"before={OidA}", "-f", $"after={OidB}"],
            stdout: payload);

        var failure = await ForgeMarkers.CasRefAsync(new Forge(gh, NullLogger<Forge>.Instance), Slug, ForgeRefsWorld.Node, Ref, OidA, OidB, Token);

        Assert.Equal(("gh_failed", false), (failure?.Code, failure?.Transient));
    }

    [Fact]
    public async Task NoRefDeleteThroughRest()
    {
        var world = new ForgeRefsWorld([KeyValuePair.Create(Ref, OidA)]);

        await Cas(world, OidA, ForgeMarkers.ZeroOid);

        Assert.DoesNotContain(world.Calls, argv => argv.Contains("DELETE") && argv.Any(part => part.Contains("git/refs", StringComparison.Ordinal)));
    }

    [Fact]
    public async Task ACasTransportFailureIsReturnedWithItsClass()
    {
        var world = new ForgeRefsWorld([KeyValuePair.Create(Ref, OidA)]);
        var failing = new FailingGh(world, "gh: Bad Gateway (HTTP 502)\n");

        var failure = await ForgeMarkers.CasRefAsync(new Forge(failing, NullLogger<Forge>.Instance), Slug, ForgeRefsWorld.Node, Ref, OidA, OidB, Token);
        Assert.Equal(("gh_failed", true), (failure?.Code, failure?.Transient));
        Assert.Equal(new Dictionary<string, string> { [Ref] = OidA }, world.Refs());
        Assert.Contains(world.Calls, argv => argv.Contains($"after={OidB}"));

        var refused = await Cas(world, OidB, OidB); // the fake's GraphQL error answer: not a transport error
        Assert.Equal(("gh_failed", false), (refused?.Code, refused?.Transient));
    }

    // The world's own gh, but its GraphQL mutation answers a transport failure instead of reaching the ref store.
    private sealed class FailingGh(ForgeRefsWorld world, string stderr) : IGh
    {
        public Task<ProcessResult> RunAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken) =>
            argv.Contains("graphql")
                ? RecordedFailure(argv, cancellationToken)
                : world.RunAsync(argv, cancellationToken);

        private async Task<ProcessResult> RecordedFailure(IReadOnlyList<string> argv, CancellationToken cancellationToken)
        {
            await world.Record(argv);
            return new ProcessResult(1, "", stderr, false);
        }
    }

    private static Task<ForgeError?> Cas(ForgeRefsWorld world, string before, string after) =>
        ForgeMarkers.CasRefAsync(world.Forge, Slug, ForgeRefsWorld.Node, Ref, before, after, Token);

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
