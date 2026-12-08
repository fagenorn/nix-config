using global::System.Text.Json.Nodes;
using AgentTools.ProjectContract;
using AgentTools.System;
using Microsoft.Win32.SafeHandles;
using Xunit;
using static AgentTools.Claims.Tests.OwnerActionsWorld;

namespace AgentTools.Claims.Tests;

/// <summary>The owner-actions refresh, fleet slugs and answered count: the <c>RefreshTest</c>, <c>AnsweredTest</c> and
/// <c>IdentityTest</c> tests of tests/test_owner_actions.py that do not go through <c>main</c> (the command is slice 6's).
/// A <c>main</c> test whose point is a refresh refusal is held here at the refresh: the refusal's code and the entry left alone.</summary>
[Collection(OwnerActionsWorld.Name)]
public sealed class OwnerActionsRefreshTests : IDisposable
{
    private static readonly CancellationToken Token = TestContext.Current.CancellationToken;

    private readonly OwnerActionsWorld world = new();

    public void Dispose() => world.Dispose();

    private Task<OwnerActionsEntry> RefreshAsync(string slug = Slug) => OwnerActions.RefreshAsync(world.Forge, slug, Token);

    private static string Time(int day) => $"2026-11-{day:D2}T00:00:00Z";

    // ---- IdentityTest ----

    [Fact]
    public void FleetSlugsFromTheRegistry()
    {
        Assert.Empty(OwnerActions.FleetSlugs());

        Register(
            Checkout(Path.Combine(world.Root, "w"), Slug),
            Checkout(Path.Combine(world.Root, "g"), Other),
            Checkout(Path.Combine(world.Root, "x"), null),
            Path.Combine(world.Root, "missing"));

        Assert.Equal(new HashSet<string> { Slug, Other }, (HashSet<string>)[.. OwnerActions.FleetSlugs()]);
    }

    [Fact]
    public async Task ARepoNamedWithALeadingDotIsAFleetRepo()
    {
        var dot = "octo/.github";
        Register(Checkout(Path.Combine(world.Root, "d"), dot));
        Assert.Equal(new HashSet<string> { dot }, (HashSet<string>)[.. OwnerActions.FleetSlugs()]);
        world.Respond(Search(dot), Answer([]));

        var code = await new OwnerActionsCommand(world.Forge, new NoStart(), TextReader.Null)
            .RunAsync(["refresh", "--repo", dot], new StringWriter(), new StringWriter(), Token);

        Assert.Equal(0, code);
        Assert.Equal(0, OwnerActions.ReadEntry(dot)!.Count);
    }

    private sealed class NoStart : IRefreshStarter
    {
        public void Start(IReadOnlyList<string> arguments, string log, SafeFileHandle claim) => throw new InvalidOperationException("refresh starts nothing");
    }

    [Fact]
    public void ACorruptRegistryPropagates()
    {
        var path = AgentPlatform.RegistryPath();
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        File.WriteAllText(path, "{");

        Assert.Throws<PlatformRefusal>(() => OwnerActions.FleetSlugs());
    }

    [Fact]
    public void FleetSlugsStartsNoProcess()
    {
        Register(Checkout(Path.Combine(world.Root, "w"), Slug));
        var empty = Directory.CreateDirectory(Path.Combine(world.Root, "no-programs")).FullName;
        var path = Environment.GetEnvironmentVariable("PATH");
        Environment.SetEnvironmentVariable("PATH", empty);
        try
        {
            // With no program findable, a slug read by running git would be none.
            Assert.Equal(new HashSet<string> { Slug }, (HashSet<string>)[.. OwnerActions.FleetSlugs()]);
        }
        finally
        {
            Environment.SetEnvironmentVariable("PATH", path);
        }

        Assert.Empty(world.Gh.Calls);
    }

    // ---- AnsweredTest ----

    [Fact]
    public async Task AnsweredItemsAreCountedApartFromNeedsYou()
    {
        world.Respond(Search(), Answer([
            Node(["owner-answered"], [("owner-answered", Time(1))]),
            Node(["owner-answered", "needs-verification"]),
            Node(["owner-answered", "agent:human-required"], [("agent:human-required", "2026-10-20T00:00:00Z")]),
            Node(["owner-answered", "owner-action"], [("owner-action", Time(3))]),
        ]));

        Assert.Equal(new OwnerActionsEntry(Slug, 2, "2026-10-20T00:00:00Z", 2), await RefreshAsync());
        Assert.Equal(2, OwnerActions.ReadEntry(Slug)!.Answered);
    }

    [Fact]
    public async Task TheSearchAsksForTheAnsweredLabelToo()
    {
        world.Respond(Search(), Answer([]));

        await RefreshAsync();

        Assert.Contains(
            $"search=repo:{Slug} is:open label:owner-action,agent:human-required,owner-answered",
            Assert.Single(world.Gh.Calls));
    }

    // ---- RefreshTest ----

    [Fact]
    public async Task CountsOnlyOwnerActionLabels()
    {
        world.Respond(Search(), Answer([
            Node(["agent:human-required"], [("agent:human-required", "2026-10-27T08:00:00Z")]),
            Node(["owner-action", "in-progress"], [("owner-action", Time(1))]),
            Node(["needs-verification"], [("needs-verification", "2026-01-01T00:00:00Z")]),
            Node(["verification-failed", "in-progress"], [("in-progress", "2026-01-02T00:00:00Z")]),
        ]));

        Assert.Equal(new OwnerActionsEntry(Slug, 2, "2026-10-27T08:00:00Z", 0), await RefreshAsync());
        Assert.Equal(2, OwnerActions.ReadEntry(Slug)!.Count);
        Assert.Equal([Search()], world.Gh.Calls);
        Assert.Equal($"{world.Home}/.agents/state/owner-actions/octo/widgets.json", OwnerActions.CachePath(Slug));
        Assert.Equal(["widgets.json"], Directory.GetFiles(Path.GetDirectoryName(OwnerActions.CachePath(Slug))!).Select(Path.GetFileName));
    }

    [Fact]
    public async Task LabelTimeIsTheLatestApplicationOfACurrentLabel()
    {
        world.Respond(Search(), Answer([
            Node(["agent:human-required"], [("agent:human-required", "2026-10-01T00:00:00Z"), ("agent:human-required", Time(2))]),
            Node(["owner-action", "agent:human-required"], [("agent:human-required", Time(4)), ("owner-action", Time(3))]),
        ]));

        Assert.Equal(Time(2), (await RefreshAsync()).Oldest);
    }

    [Fact]
    public async Task AnItemWithoutALabelEventCountsWithNoTime()
    {
        world.Respond(Search(), Answer([Node(["owner-action"])]));

        Assert.Equal(new OwnerActionsEntry(Slug, 1, null, 0), await RefreshAsync());
    }

    [Fact]
    public async Task ZeroItems()
    {
        world.Respond(Search(), Answer([]));

        Assert.Equal(0, (await RefreshAsync()).Count);
    }

    [Fact]
    public async Task CreatesTheOwnerActionLabelWhenMissing()
    {
        world.Respond(Search(), Answer([], labelExists: false));
        world.Respond(CreateOwnerActionLabel(), new JsonObject { ["name"] = "owner-action" });

        await RefreshAsync();

        Assert.Equal([Search(), CreateOwnerActionLabel()], world.Gh.Calls);
        Assert.NotNull(OwnerActions.ReadEntry(Slug));
    }

    [Fact]
    public async Task CreatesNoLabelWhenTheFirstPageNamesIt()
    {
        world.Respond(Search(), Answer([Node(["owner-action"])]));

        await RefreshAsync();

        Assert.Equal([Search()], world.Gh.Calls);
    }

    [Fact]
    public async Task TheSearchNamesTheRepoAndTheThreeLabels()
    {
        world.Respond(Search(), Answer([], nextCursor: "Y3Vy"));
        world.Respond(Search(after: "Y3Vy"), Answer([]));

        await RefreshAsync();

        var first = world.Gh.Calls[0];
        Assert.Equal(["api", "graphql"], first.Take(2));
        foreach (var pair in new[] { "owner=octo", "name=widgets", $"search=repo:{Slug} is:open label:owner-action,agent:human-required,owner-answered" })
        {
            Assert.Equal("-f", first[first.ToList().IndexOf(pair) - 1]);
        }

        Assert.DoesNotContain(first, argument => argument.StartsWith("after=", StringComparison.Ordinal));
        Assert.Equal(["-f", "after=Y3Vy"], world.Gh.Calls[1].TakeLast(2));
    }

    [Fact]
    public async Task FollowsSearchPagesToACompleteCount()
    {
        world.Respond(Search(), Answer(
            [Node(["owner-action"], [("owner-action", Time(1))]), Node(["owner-action"], [("owner-action", Time(2))])],
            nextCursor: "cursor-1",
            total: 3));
        world.Respond(Search(after: "cursor-1"), Answer(
            [Node(["agent:human-required"], [("agent:human-required", "2026-10-15T00:00:00Z")])],
            labelExists: false,
            total: 3));

        var entry = await RefreshAsync();

        Assert.Equal(new OwnerActionsEntry(Slug, 3, "2026-10-15T00:00:00Z", 0), entry);
        Assert.Equal(entry, OwnerActions.ReadEntry(Slug));
        // Page 2 says the label is missing, but only the first page is read for it.
        Assert.Equal([Search(), Search(after: "cursor-1")], world.Gh.Calls);
    }

    [Fact]
    public async Task ALabelCheckedByTheFirstPageIsNotCreatedWhateverThePagesAfterSay()
    {
        world.Respond(Search(), Answer([Node(["owner-action"])], nextCursor: "c1", total: 2));
        world.Respond(Search(after: "c1"), Answer([Node(["owner-action"])], labelExists: false, total: 2));

        await RefreshAsync();

        Assert.DoesNotContain(CreateOwnerActionLabel(), world.Gh.Calls);
    }

    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public async Task TruncatedItemConnectionsAreIncomplete(bool events)
    {
        OwnerActions.WriteEntry(Slug, 3, "2026-10-01T00:00:00Z");
        var before = File.ReadAllBytes(OwnerActions.CachePath(Slug));
        var node = events
            ? Node(["owner-action"], [("in-progress", Time(1))], eventTotal: 101)
            : Node(["owner-action"], labelTotal: 101);
        world.Respond(Search(), Answer([node], labelExists: false));

        var error = await Assert.ThrowsAsync<ForgeError>(() => RefreshAsync());

        Assert.Equal("payload_incomplete", error.Code);
        Assert.Equal(before, File.ReadAllBytes(OwnerActions.CachePath(Slug)));
        Assert.Equal([Search()], world.Gh.Calls); // a failed check creates no label, though the page called it missing
    }

    [Fact]
    public async Task AFoundEventNeedsNoCompleteTimeline()
    {
        world.Respond(Search(), Answer([Node(["owner-action"], [("owner-action", Time(1))], eventTotal: 500)]));

        Assert.Equal(Time(1), (await RefreshAsync()).Oldest);
    }

    [Fact]
    public async Task ASearchPastThePageCapIsIncomplete()
    {
        // Ten pages, each naming a next cursor: the tenth is still paging.
        for (var page = 1; page <= 10; page++)
        {
            world.Respond(
                Search(after: page == 1 ? null : $"c{page - 1}"),
                Answer([Node(["owner-action"])], labelExists: false, nextCursor: $"c{page}", total: 10));
        }

        var error = await Assert.ThrowsAsync<ForgeError>(() => RefreshAsync());

        Assert.Equal("payload_incomplete", error.Code);
        Assert.Equal(10, world.Gh.Calls.Count);
        Assert.DoesNotContain(CreateOwnerActionLabel(), world.Gh.Calls);
        Assert.Null(OwnerActions.ReadEntry(Slug));
    }

    [Fact]
    public async Task ASearchCappedBelowItsIssueCountIsIncomplete()
    {
        OwnerActions.WriteEntry(Slug, 3, "2026-10-01T00:00:00Z");
        var before = File.ReadAllBytes(OwnerActions.CachePath(Slug));
        world.Respond(Search(), Answer(Enumerable.Range(0, 1000).Select(_ => Node(["owner-action"])), total: 1101));

        var error = await Assert.ThrowsAsync<ForgeError>(() => RefreshAsync());

        Assert.Equal("payload_incomplete", error.Code);
        Assert.Equal(before, File.ReadAllBytes(OwnerActions.CachePath(Slug)));
    }

    [Fact]
    public async Task TheSearchAsksForItsIssueCountAndRequiresOne()
    {
        Assert.Contains("issueCount", Query);
        foreach (var count in new JsonNode?[] { null, true, "1", 1.5 })
        {
            var payload = Answer([Node(["owner-action"])]);
            var search = payload["data"]!["search"]!.AsObject();
            if (count is null)
            {
                search.Remove("issueCount");
            }
            else
            {
                search["issueCount"] = count;
            }

            world.Respond(Search(), payload);

            var error = await Assert.ThrowsAsync<ForgeError>(() => RefreshAsync());

            Assert.Equal("payload_invalid", error.Code);
        }

        Assert.Null(OwnerActions.ReadEntry(Slug));
    }

    [Fact]
    public async Task AMissingOrNonBooleanHasNextPageIsInvalid()
    {
        OwnerActions.WriteEntry(Slug, 3, "2026-10-01T00:00:00Z");
        var before = File.ReadAllBytes(OwnerActions.CachePath(Slug));
        foreach (var info in new[] { "{}", "{\"hasNextPage\": null}", "{\"hasNextPage\": \"false\"}", "{\"hasNextPage\": 0}", "{\"endCursor\": \"c1\"}" })
        {
            var payload = Answer([]);
            payload["data"]!["search"]!["pageInfo"] = JsonNode.Parse(info);
            world.Respond(Search(), payload);

            var error = await Assert.ThrowsAsync<ForgeError>(() => RefreshAsync());

            Assert.Equal("payload_invalid", error.Code);
            Assert.Equal(before, File.ReadAllBytes(OwnerActions.CachePath(Slug)));
        }
    }

    [Fact]
    public async Task AMalformedApiTimestampIsInvalidAndWritesNothing()
    {
        OwnerActions.WriteEntry(Slug, 3, "2026-10-01T00:00:00Z");
        var before = File.ReadAllBytes(OwnerActions.CachePath(Slug));
        foreach (var at in new[] { "yesterday", "2026-13-45T00:00:00Z", "2026-11-01T00:00:00", "", "9999-W52-6T00:00Z" })
        {
            world.Respond(Search(), Answer([Node(["owner-action"], [("owner-action", at)])], labelExists: false));

            var error = await Assert.ThrowsAsync<ForgeError>(() => RefreshAsync());

            Assert.Equal("payload_invalid", error.Code);
            Assert.Equal(before, File.ReadAllBytes(OwnerActions.CachePath(Slug)));
        }

        Assert.DoesNotContain(CreateOwnerActionLabel(), world.Gh.Calls);
    }

    [Fact]
    public async Task ALoneSurrogateEscapeInATimestampIsInvalidNotACrash()
    {
        var payload = Answer([Node(["owner-action"], [("owner-action", "SURROGATE")])], labelExists: false);
        world.Gh.Respond(Search(), stdout: payload.ToJsonString().Replace("\"SURROGATE\"", "\"\\ud800\"", StringComparison.Ordinal));

        var error = await Assert.ThrowsAsync<ForgeError>(() => RefreshAsync());

        Assert.Equal("payload_invalid", error.Code);
        Assert.DoesNotContain(CreateOwnerActionLabel(), world.Gh.Calls);
    }

    [Fact]
    public async Task ALoneSurrogateEscapeInALabelNameIsAnotherLabel()
    {
        var payload = Answer([Node(["owner-action", "SURROGATE"], [("owner-action", Time(3))])]);
        world.Gh.Respond(Search(), stdout: payload.ToJsonString().Replace("\"SURROGATE\"", "\"\\ud800\"", StringComparison.Ordinal));

        Assert.Equal(Time(3), (await RefreshAsync()).Oldest);
    }

    [Fact]
    public async Task ARepeatedCursorIsInvalid()
    {
        world.Respond(Search(), Answer([], nextCursor: "c1"));
        world.Respond(Search(after: "c1"), Answer([], nextCursor: "c1"));

        var error = await Assert.ThrowsAsync<ForgeError>(() => RefreshAsync());

        Assert.Equal("payload_invalid", error.Code);
    }

    [Fact]
    public async Task AMissingCursorOnAPageThatPagesOnIsInvalid()
    {
        var payload = Answer([]);
        payload["data"]!["search"]!["pageInfo"] = JsonNode.Parse("{\"hasNextPage\": true, \"endCursor\": null}");
        world.Respond(Search(), payload);

        var error = await Assert.ThrowsAsync<ForgeError>(() => RefreshAsync());

        Assert.Equal("payload_invalid", error.Code);
    }

    [Fact]
    public async Task AnUnexpectedPayloadWritesNothing()
    {
        world.Respond(Search(), new JsonObject { ["data"] = new JsonObject { ["search"] = null } });

        var error = await Assert.ThrowsAsync<ForgeError>(() => RefreshAsync());

        Assert.Equal("payload_invalid", error.Code);
        Assert.Null(OwnerActions.ReadEntry(Slug));
    }

    [Fact]
    public async Task AnItemTimeIsTheEarliestOfItsCountedLabels()
    {
        world.Respond(Search(), Answer([
            Node(["owner-action", "agent:human-required"], [("owner-action", Time(4)), ("agent:human-required", Time(3))])]));

        Assert.Equal(Time(3), (await RefreshAsync()).Oldest);
    }

    [Fact]
    public async Task ABooleanTotalOrAMalformedPageIsInvalid()
    {
        var payloads = new[]
        {
            Answer([Node(["owner-action"], labelTotal: true)]),
            Answer([Node(["owner-action"], eventTotal: true)]),
            new JsonObject { ["data"] = new JsonObject { ["search"] = new JsonObject { ["nodes"] = new JsonArray(), ["pageInfo"] = null } } },
        };
        foreach (var payload in payloads)
        {
            world.Respond(Search(), payload);

            var error = await Assert.ThrowsAsync<ForgeError>(() => RefreshAsync());

            Assert.Equal("payload_invalid", error.Code);
        }

        Assert.Null(OwnerActions.ReadEntry(Slug));
    }

    // ---- the label is created after the checks and before the entry ----

    [Fact]
    public async Task AFailedLabelCreationFailsTheRefreshBeforeTheEntryIsWritten()
    {
        OwnerActions.WriteEntry(Slug, 3, "2026-10-01T00:00:00Z");
        var before = File.ReadAllBytes(OwnerActions.CachePath(Slug));
        world.Respond(Search(), Answer([Node(["owner-action"])], labelExists: false));
        world.Gh.Respond(CreateOwnerActionLabel(), exit: 1, stderr: "gh: Bad Gateway (HTTP 502)");

        var error = await Assert.ThrowsAsync<ForgeError>(() => RefreshAsync());

        Assert.Equal("gh_failed", error.Code);
        Assert.Equal(before, File.ReadAllBytes(OwnerActions.CachePath(Slug)));
    }

    [Fact]
    public async Task ARepeatedLabelCreationIsTolerated()
    {
        world.Respond(Search(), Answer([Node(["owner-action"])], labelExists: false));
        world.Gh.Respond(CreateOwnerActionLabel(), exit: 1, stderr: "gh: Validation Failed (HTTP 422)");

        Assert.Equal(1, (await RefreshAsync()).Count);
    }
}
