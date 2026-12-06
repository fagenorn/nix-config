using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using Xunit;
using static AgentTools.Claims.Tests.ForgeClaimTakeoverWorld;
using static AgentTools.Claims.Tests.ForgeClaimWorld;

namespace AgentTools.Claims.Tests;

/// <summary><c>TakeoverStatusTest</c> of the removed Python test_forge_claims_takeover, through the whole command over the production
/// <see cref="ClaimHost"/> (<see cref="ForgeClaimTakeoverWorld"/>): what <c>status</c> answers for a claim whose holder the host
/// reads gone, and what it never does then. Its ports, one per Python test: <c>test_status_reports_a_takeover_eligible_claim</c>,
/// <c>test_a_stale_takeover_eligible_claim_posts_no_owner_prompt</c>, <c>test_status_keeps_its_verdicts_when_the_claim_does_not_qualify</c>,
/// <c>test_a_takeover_eligible_status_is_followed_by_the_takeover</c> and <c>test_the_status_verdict_is_declared_to_the_engine</c>.
/// <see cref="ForgeClaimStatusTests.AClaimTheHostReadsGoneIsTakeoverEligible"/> is the narrower check of the same verdict over a fake host.</summary>
public sealed class ForgeClaimTakeoverStatusTests
{
    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private static KeyValuePair<string, string> F(string key, string value) => KeyValuePair.Create(key, value);

    private static JsonObject Stamped(int id, string body, string at = ForgeMarkersWorld.T0) => ForgeMarkersWorld.Comment(id, body, at);

    private static ForgeClaimTakeoverWorld World(params JsonObject[] comments)
    {
        var world = new ForgeClaimTakeoverWorld(comments);
        world.Liveness.Read(Dead, SessionReading.Gone);
        world.StatusReady();
        return world;
    }

    [Fact]
    public async Task StatusReportsATakeoverEligibleClaim()
    {
        var world = World(Stamped(5, DeadClaim()));

        var (exit, line) = await world.StatusAsync(Token);

        Assert.Equal((0, "takeover-eligible", 5, DeadHolder), (exit, (string?)line["verdict"], (int?)line["comment_id"], (string?)line["by"]));
        Assert.Equal(ForgeMarkersWorld.T0, (string?)line["activity_at"]);
        Assert.Empty(line["released_abandoned"]!.AsArray());
        Assert.Empty(world.Gh.Mutations());
        Assert.Equal([ForgeMarkersWorld.List, Push, Prs, Now], world.Gh.Calls);
        Assert.False(line.ContainsKey("takeover"));
        Assert.False(line.ContainsKey("owner_action_comment_id"));
    }

    [Fact]
    public async Task ATakeoverEligibleClaimWithAPostedPromptIsWithdrawnAt48AndReleasedAt72Hours()
    {
        var early = World(Stamped(5, DeadClaim(), StaleOnly), Stamped(30, OwnerActionBody(5, DeadHolder)));

        var (earlyExit, earlyLine) = await early.StatusAsync(Token);

        Assert.Equal((0, "takeover-eligible"), (earlyExit, (string?)earlyLine["verdict"]));
        Assert.Empty(earlyLine["released_abandoned"]!.AsArray());
        Assert.Equal([Post(EndBody(30, "withdrawn")), OwnerActionRemove], early.Gh.Mutations());
        Assert.Equal<global::System.Numerics.BigInteger>([5], early.Gh.Live().Select(marker => marker.CommentId));

        var late = World(Stamped(5, DeadClaim(), "2026-11-03T10:00:00Z"), Stamped(30, OwnerActionBody(5, DeadHolder)));

        var (lateExit, lateLine) = await late.StatusAsync(Token);

        Assert.Equal((0, "free"), (lateExit, (string?)lateLine["verdict"]));
        Assert.Equal([5], lateLine["released_abandoned"]!.AsArray().Select(id => (int)id!));
        Assert.Contains(late.Gh.Mutations(), argv => argv.SequenceEqual(Post(EndBody(5, "abandoned"))));
        Assert.Contains(late.Gh.Mutations(), argv => argv.SequenceEqual(Post(EndBody(30, "released"))));
        Assert.Empty(late.Gh.Live());
        Assert.Empty(late.Gh.Live("owner-action"));
    }

    [Theory]
    [InlineData("no prompt yet")]
    [InlineData("its own prompt")]
    [InlineData("an obsolete prompt of an older claim")]
    public async Task AStaleTakeoverEligibleClaimPostsNoOwnerPrompt(string label)
    {
        JsonObject[] comments = label switch
        {
            "no prompt yet" => [Stamped(5, DeadClaim(), StaleOnly)],
            "its own prompt" => [Stamped(5, DeadClaim(), StaleOnly), Stamped(30, OwnerActionBody(5, DeadHolder))],
            _ => [Stamped(3, ClaimBody("x/y", F("released", "done"))), Stamped(29, OwnerActionBody(3, "x/y")), Stamped(5, DeadClaim(), StaleOnly)],
        };
        var world = World(comments);

        var (exit, line) = await world.StatusAsync(Token);

        Assert.Equal((0, "takeover-eligible"), (exit, (string?)line["verdict"]));
        IReadOnlyList<IReadOnlyList<string>> expected = label switch
        {
            "its own prompt" => [Post(EndBody(30, "withdrawn")), OwnerActionRemove],
            "an obsolete prompt of an older claim" => [Post(EndBody(29, "released")), OwnerActionRemove],
            _ => [],
        };
        Assert.Equal(expected, world.Gh.Mutations());
    }

    [Theory]
    [InlineData("other host")]
    [InlineData("taker of another sprint")]
    [InlineData("holder still runs")]
    [InlineData("caller not in the registry")]
    [InlineData("holder's session id changed in place")]
    public async Task StatusKeepsItsVerdictsWhenTheClaimDoesNotQualify(string label)
    {
        var otherHost = ClaimBody($"not-{ThisHost}/session-dead", F("branch", Branch), F("session", Dead), F("sprint", Sprint));
        var changed = ClaimBody(DeadHolder, F("branch", Branch), F("session", Dead), F("sprint", Sprint), F("pid", "2166"), F("pstart", "976"));
        var world = label switch
        {
            "other host" => World(Stamped(5, otherHost, StaleOnly), Stamped(30, OwnerActionBody(5, "x/y"))),
            "holder's session id changed in place" => World(Stamped(5, changed)),
            _ => World(Stamped(5, DeadClaim())),
        };
        switch (label)
        {
            case "taker of another sprint":
                world.Environment["CONSOLE_SPRINT_ID"] = "fedcba9876543210";
                break;
            case "holder still runs":
                world.Liveness.Read(Dead, SessionReading.Running);
                break;
            case "caller not in the registry":
                world.Liveness.Read(Dead, SessionReading.Unreadable); // the registry does not show the caller running, so it proves nothing
                break;
            case "holder's session id changed in place":
                world.Liveness.ReadPid(2166, SessionReading.Running); // the recorded process still runs under another session id
                break;
        }

        var (exit, line) = await world.StatusAsync(Token);

        Assert.Equal((0, label == "other host" ? "stale" : "held_by"), (exit, (string?)line["verdict"]));
        Assert.False(line.ContainsKey("owner_action_comment_id"));
        Assert.DoesNotContain(world.Gh.Mutations(), argv => argv.SequenceEqual(OwnerActionAdd)); // a stale verdict posts no prompt
    }

    [Fact]
    public async Task ATakeoverEligibleStatusIsFollowedByTheTakeover()
    {
        var world = World(Stamped(5, DeadClaim()));

        var (statusExit, status) = await world.StatusAsync(Token);
        Assert.Equal((0, "takeover-eligible"), (statusExit, (string?)status["verdict"]));

        var (exit, line) = await world.AcquireAsync(Token);

        Assert.Equal((0, "acquired", 41), (exit, (string?)line["verdict"], (int?)line["comment_id"]));
        var expected = new JsonObject
        {
            ["branch"] = Branch,
            ["claim"] = 5,
            ["holder"] = DeadHolder,
            ["uncommitted"] = new JsonArray("a.py", "new.txt"),
            ["worktree"] = Worktree,
        };
        Assert.Equal(expected.ToJsonString(), line["takeover"]!.ToJsonString());
    }

    [Fact]
    public void TheStatusVerdictIsDeclaredToTheEngine()
    {
        var root = AppContext.BaseDirectory;
        while (!File.Exists(Path.Combine(root, "AgentTools.slnx")))
        {
            root = Path.GetDirectoryName(root.TrimEnd(Path.DirectorySeparatorChar))
                ?? throw new DirectoryNotFoundException("no AgentTools.slnx above " + AppContext.BaseDirectory);
        }

        var path = Path.GetFullPath(Path.Combine(root, "..", "python", "agent_tools", "delivery", "command_verdicts.json"));
        var declared = JsonNode.Parse(File.ReadAllText(path))!["forge-claim"]!["subcommands"]!["status"]!.AsArray().Select(verdict => (string?)verdict);

        Assert.Equal(["free", "held_by", "stale", "takeover-eligible", "error"], declared);
    }
}
