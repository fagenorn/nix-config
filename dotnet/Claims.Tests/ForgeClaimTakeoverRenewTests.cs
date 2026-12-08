using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using Xunit;
using static AgentTools.Claims.Tests.ForgeClaimTakeoverWorld;
using static AgentTools.Claims.Tests.ForgeClaimWorld;

namespace AgentTools.Claims.Tests;

/// <summary>The second half of <c>TakeoverAcquireTest</c> of the removed Python test_forge_claims_takeover, through the whole command over
/// the production <see cref="ClaimHost"/> (<see cref="ForgeClaimTakeoverWorld"/>): the takeover of a stale holder, the readings and
/// listings it repeats before it ends a claim, what acquire and renew record of the caller, and the takeover member of every acquire answer.
/// Its ports, one per Python test: <c>test_a_stale_gone_holder_is_taken_over_and_its_owner_prompt_retired</c>,
/// <c>test_a_claim_released_before_the_fresh_listing_is_not_ended_again</c>, <c>test_a_fresh_claim_that_changed_is_not_ended</c>,
/// <c>test_the_registry_is_read_again_after_the_fresh_listing</c>, <c>test_a_takeover_without_a_branch_records_the_former_branch</c>,
/// <c>test_acquire_records_the_session_and_sprint_of_its_environment</c>, <c>test_renew_records_the_renewing_session_and_sprint</c>,
/// <c>test_a_renewal_that_cannot_name_its_session_drops_the_old_one</c>, <c>test_a_renewal_by_another_session_drops_took</c>,
/// <c>test_a_takeover_whose_end_is_not_the_first_is_not_finished</c> and <c>test_every_acquire_answer_carries_a_takeover_member</c>.
/// Another caller's write lands right after a listing, as the Python <c>interleave</c> does; the store numbers it after the comments
/// it holds (the Python gave it id 39), so the caller's own comments are numbered one later than the Python's where it matters.</summary>
public sealed class ForgeClaimTakeoverRenewTests
{
    private const string NetworkDown = "Post \"https://api.github.com/graphql\": dial tcp 20.250.119.72:443: connect: network is unreachable";

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private static KeyValuePair<string, string> F(string key, string value) => KeyValuePair.Create(key, value);

    private static JsonObject Stamped(int id, string body, string at = ForgeMarkersWorld.T0) => ForgeMarkersWorld.Comment(id, body, at);

    private static ForgeClaimTakeoverWorld DeadHolderWorld()
    {
        var world = new ForgeClaimTakeoverWorld(Stamped(5, DeadClaim()));
        world.Liveness.Read(Dead, SessionReading.Gone);
        return world;
    }

    private static IReadOnlyList<string> TakerClaim(params KeyValuePair<string, string>[] extra) =>
        Post(ClaimBody(Taker, [F("branch", Branch), F("session", TakerSession), F("sprint", Sprint), F("pid", "2164"), F("pstart", "976"), .. extra]));

    private static string BatchHolder => $"{ThisHost}/batch-1";

    [Fact]
    public async Task AStaleGoneHolderIsTakenOverAndItsOwnerPromptRetired()
    {
        var world = new ForgeClaimTakeoverWorld(Stamped(5, DeadClaim(), Old), Stamped(30, OwnerActionBody(5, DeadHolder)));
        world.Liveness.Read(Dead, SessionReading.Gone);

        var (exit, line) = await world.AcquireAsync(Token);

        Assert.Equal((0, "acquired", 42), (exit, (string?)line["verdict"], (int?)line["comment_id"]));
        Assert.Equal(
            [
                Post(EndBody(5, "holder-gone", F("successor", TakerSession), F("sprint", Sprint))),
                Patch(5, ClaimBody(DeadHolder, F("branch", Branch), F("session", Dead), F("sprint", Sprint), F("pid", "2165"), F("pstart", "976"), F("released", "holder-gone"))),
                Post(EndBody(30, "released")),
                OwnerActionRemove,
                TakerClaim(F("took", "5")),
                Ensure,
                Add,
            ],
            world.Gh.Mutations());
    }

    [Fact]
    public async Task AClaimReleasedBeforeTheFreshListingIsNotEndedAgain()
    {
        var world = DeadHolderWorld();
        world.AfterListing(1, () => world.AppendAsync(EndBody(5, "done"), Token));

        var (exit, line) = await world.AcquireAsync(Token);

        Assert.Equal((0, "acquired", 41), (exit, (string?)line["verdict"], (int?)line["comment_id"])); // the release is comment 40
        Assert.Null(line["takeover"]);
        Assert.Equal([TakerClaim(), Ensure, Add], world.Gh.Mutations());
    }

    [Theory]
    [InlineData("renewed in place")]
    [InlineData("another session")]
    public async Task AFreshClaimThatChangedIsNotEnded(string label)
    {
        var world = DeadHolderWorld();
        var changed = label == "renewed in place"
            ? ClaimBody(DeadHolder, F("branch", Branch), F("session", Dead), F("sprint", Sprint), F("renewed", "1"))
            : ClaimBody(DeadHolder, F("branch", Branch), F("session", "0f0f0f0f-live"), F("sprint", Sprint));
        if (label == "another session")
        {
            world.Liveness.Read("0f0f0f0f-live", SessionReading.Running);
        }

        world.AfterListing(1, () => world.RewriteAsync(5, changed, Token));

        var (exit, line) = await world.AcquireAsync(Token);

        Assert.Equal((3, "held_by", DeadHolder), (exit, (string?)line["verdict"], (string?)line["by"]));
        Assert.Null(line["takeover"]);
        Assert.Empty(world.Gh.Mutations());
    }

    [Fact]
    public async Task TheRegistryIsReadAgainAfterTheFreshListing()
    {
        var world = DeadHolderWorld();
        world.AfterListing(2, () =>
        {
            world.Liveness.Read(Dead, SessionReading.Running); // the holder's session shows up in the registry after the fresh listing
            return Task.CompletedTask;
        });

        var (exit, line) = await world.AcquireAsync(Token);

        Assert.Equal((3, "held_by", DeadHolder), (exit, (string?)line["verdict"], (string?)line["by"]));
        Assert.Null(line["takeover"]);
        Assert.Empty(world.Gh.Mutations());
        Assert.Equal(2, world.Liveness.Reads);
    }

    [Fact]
    public async Task ATakeoverWithoutABranchRecordsTheFormerBranch()
    {
        var world = DeadHolderWorld();

        var (exit, line) = await world.AcquireAsync(Token, branch: null);

        Assert.Equal((0, "acquired"), (exit, (string?)line["verdict"]));
        Assert.Equal(TakerClaim(F("took", "5")), world.Gh.Mutations()[2]);
    }

    [Fact]
    public async Task AcquireRecordsTheSessionAndSprintOfItsEnvironment()
    {
        var world = new ForgeClaimTakeoverWorld();
        world.Environment["CONSOLE_SPRINT_SECRET"] = "s3cret";

        var (_, line) = await world.AcquireAsync(Token, branch: null);

        Assert.Equal([Post(ClaimBody(Taker, F("session", TakerSession), F("sprint", Sprint), F("pid", "2164"), F("pstart", "976"))), Ensure, Add], world.Gh.Mutations());
        Assert.Null(line["takeover"]);
        Assert.DoesNotContain(world.Gh.Mutations(), argv => argv.Any(part => part.Contains("s3cret", StringComparison.Ordinal)));

        // Values outside their form are not recorded; the registry names no process for a session it cannot match.
        var outside = new ForgeClaimTakeoverWorld();
        outside.Liveness.ProcessOf(Taker);
        outside.Environment["CLAUDE_CODE_SESSION_ID"] = "a b";
        outside.Environment["CONSOLE_SPRINT_ID"] = "0123456789ABCDEF";

        await outside.AcquireAsync(Token, branch: null);

        Assert.Equal([Post(ClaimBody(Taker)), Ensure, Add], outside.Gh.Mutations());
    }

    [Fact]
    public async Task RenewRecordsTheRenewingSessionAndSprint()
    {
        var world = new ForgeClaimTakeoverWorld(Stamped(5, ClaimBody(Taker, F("session", Dead), F("sprint", Sprint))));

        var (exit, line) = await world.RenewAsync(Token, Taker);

        Assert.Equal((0, "renewed"), (exit, (string?)line["verdict"]));
        Assert.Equal(Patch(5, ClaimBody(Taker, F("renewed", "1"), F("session", TakerSession), F("sprint", Sprint), F("pid", "2164"), F("pstart", "976"))), world.Gh.Mutations()[0]);
        Assert.False(line.ContainsKey("takeover"));
    }

    [Fact]
    public async Task ARenewalThatCannotNameItsSessionDropsTheOldOne()
    {
        var world = new ForgeClaimTakeoverWorld(Stamped(5, ClaimBody(BatchHolder, F("branch", Branch), F("session", Dead), F("sprint", Sprint), F("pid", "2165"), F("pstart", "976"))));
        world.Environment.Remove("CLAUDE_CODE_SESSION_ID");

        var (exit, line) = await world.RenewAsync(Token, BatchHolder);

        Assert.Equal((0, "renewed"), (exit, (string?)line["verdict"]));
        Assert.Equal(Patch(5, ClaimBody(BatchHolder, F("branch", Branch), F("renewed", "1"), F("sprint", Sprint))), world.Gh.Mutations()[0]);
        var before = world.Gh.Mutations().Count;

        // The claim names no session and no process now, so nothing proves its holder gone, with the caller's own session back in its environment.
        world.Environment["CLAUDE_CODE_SESSION_ID"] = TakerSession;
        var (heldExit, held) = await world.AcquireAsync(Token);

        Assert.Equal((3, "held_by", BatchHolder, null), (heldExit, (string?)held["verdict"], (string?)held["by"], held["takeover"]));
        Assert.Equal(before, world.Gh.Mutations().Count);
        Assert.Empty(world.Git.Calls);
    }

    [Theory]
    [InlineData("the same session and sprint")]
    [InlineData("another session")]
    [InlineData("no session")]
    [InlineData("another sprint")]
    public async Task ARenewalByAnotherSessionDropsTook(string label)
    {
        // A batch's holder is its runner: none is identifiable here, so no process is recorded.
        var world = new ForgeClaimTakeoverWorld(Stamped(5, ClaimBody(BatchHolder, F("branch", Branch), F("session", TakerSession), F("sprint", Sprint), F("pid", "2165"), F("pstart", "976"), F("took", "5"), F("tookbranch", Branch))));
        var expected = label switch
        {
            "the same session and sprint" => ClaimBody(BatchHolder, F("branch", Branch), F("renewed", "1"), F("session", TakerSession), F("sprint", Sprint), F("took", "5"), F("tookbranch", Branch)),
            "another session" => ClaimBody(BatchHolder, F("branch", Branch), F("renewed", "1"), F("session", "0f0f0f0f-next"), F("sprint", Sprint)),
            "no session" => ClaimBody(BatchHolder, F("branch", Branch), F("renewed", "1"), F("sprint", Sprint)),
            _ => ClaimBody(BatchHolder, F("branch", Branch), F("renewed", "1"), F("session", TakerSession), F("sprint", "fedcba9876543210")),
        };
        switch (label)
        {
            case "another session":
                world.Environment["CLAUDE_CODE_SESSION_ID"] = "0f0f0f0f-next";
                break;
            case "no session":
                world.Environment.Remove("CLAUDE_CODE_SESSION_ID");
                break;
            case "another sprint":
                world.Environment["CONSOLE_SPRINT_ID"] = "fedcba9876543210";
                break;
        }

        var (exit, line) = await world.RenewAsync(Token, BatchHolder);

        Assert.Equal((0, "renewed"), (exit, (string?)line["verdict"]));
        Assert.Equal(Patch(5, expected), world.Gh.Mutations()[0]);
    }

    [Fact]
    public async Task ATakeoverWhoseEndIsNotTheFirstIsNotFinished()
    {
        var world = DeadHolderWorld();
        world.AfterListing(2, () => world.AppendAsync(EndBody(5, "holder-gone", F("successor", "0f0f0f0f-other"), F("sprint", Sprint)), Token));

        var (exit, line) = await world.AcquireAsync(Token);

        Assert.Equal((0, "acquired", 42), (exit, (string?)line["verdict"], (int?)line["comment_id"])); // the other end is comment 40, the caller's 41
        Assert.Null(line["takeover"]);
        Assert.Equal(
            [
                Post(EndBody(5, "holder-gone", F("successor", TakerSession), F("sprint", Sprint))),
                TakerClaim(),
                Ensure,
                Add,
            ],
            world.Gh.Mutations());
    }

    [Fact]
    public async Task EveryAcquireAnswerCarriesATakeoverMember()
    {
        var held = new ForgeClaimTakeoverWorld(Stamped(5, ClaimBody($"not-{ThisHost}/x")));
        var (heldExit, heldLine) = await held.AcquireAsync(Token);
        Assert.Equal((3, "held_by"), (heldExit, (string?)heldLine["verdict"]));
        Assert.True(heldLine.ContainsKey("takeover"));
        Assert.Null(heldLine["takeover"]);

        var (usageExit, usage) = await new ForgeClaimTakeoverWorld().AcquireAsync(Token, holder: "no-slash");
        Assert.Equal((2, "usage"), (usageExit, (string?)usage["error"]));
        Assert.True(usage.ContainsKey("takeover"));
        Assert.Null(usage["takeover"]);

        var outage = new ForgeClaimTakeoverWorld();
        for (var attempt = 0; attempt < 3; attempt++)
        {
            outage.Gh.FailNext(argv => argv.SequenceEqual(ForgeMarkersWorld.List), NetworkDown);
        }

        var (outageExit, exhausted) = await outage.AcquireAsync(Token);
        Assert.Equal((1, true), (outageExit, (bool?)exhausted["transient"]));
        Assert.True(exhausted.ContainsKey("takeover"));
        Assert.Null(exhausted["takeover"]);

        var world = new ForgeClaimTakeoverWorld();
        foreach (var verb in new[] { "status", "renew" })
        {
            var (_, error) = await world.RunAsync([verb, "--repo", Slug], Token);
            Assert.False(error.ContainsKey("takeover"));
        }
    }
}
