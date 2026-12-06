using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using Xunit;
using static AgentTools.Claims.Tests.ForgeClaimTakeoverWorld;
using static AgentTools.Claims.Tests.ForgeClaimWorld;

namespace AgentTools.Claims.Tests;

/// <summary>The first half of <c>TakeoverAcquireTest</c> of the removed Python test_forge_claims_takeover, through the whole command over
/// the production <see cref="ClaimHost"/> (<see cref="ForgeClaimTakeoverWorld"/>): the early takeover of a gone holder, the one-line
/// report and the writes behind it. Its ports, one per Python test: <c>test_a_gone_same_host_holder_of_the_same_sprint_is_taken_over_at_once</c>,
/// <c>test_a_holder_whose_record_names_a_dead_process_is_taken_over_too</c>, <c>test_every_other_case_keeps_the_day_and_the_owner_box</c>,
/// <c>test_a_registry_entry_that_cannot_be_read_whole_keeps_the_day_and_the_owner_box</c>,
/// <c>test_a_prunable_registration_is_not_reported_as_the_claimed_worktree</c>, <c>test_acquire_records_the_callers_own_process</c>,
/// <c>test_a_losing_replacement_claim_reports_the_takeover_only_for_its_own_winner</c>, <c>test_uncommitted_edits_are_reported_never_discarded</c>,
/// <c>test_a_takeover_whose_worktree_cannot_be_found_still_takes_over</c> and <c>test_a_worktree_of_another_repository_is_not_reported</c>.
/// The liveness is scripted here, so the registry-level subtests of the Python rows (a malformed record, a hidden or unreadable
/// profile, a redirected accounts root, a caller the registry does not show running, a dangling symlink, a FIFO) arrive at this seam as
/// the reading the registry gives them, <c>unreadable</c> or <c>running</c>; the registry's own reading of each is Console.Tests'.</summary>
public sealed class ForgeClaimTakeoverAcquireTests
{
    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private static KeyValuePair<string, string> F(string key, string value) => KeyValuePair.Create(key, value);

    private static JsonObject Stamped(int id, string body, string at = ForgeMarkersWorld.T0) => ForgeMarkersWorld.Comment(id, body, at);

    private static ForgeClaimTakeoverWorld DeadHolderWorld(SessionReading reading = SessionReading.Gone)
    {
        var world = new ForgeClaimTakeoverWorld(Stamped(5, DeadClaim()));
        world.Liveness.Read(Dead, reading);
        return world;
    }

    private static string Takeover(JsonObject line) => line["takeover"]!.ToJsonString();

    private static string TookFive(string?[] uncommitted, string? worktree = Worktree) =>
        new JsonObject
        {
            ["branch"] = Branch,
            ["claim"] = 5,
            ["holder"] = DeadHolder,
            ["uncommitted"] = new JsonArray([.. uncommitted.Select(path => JsonValue.Create(path))]),
            ["worktree"] = worktree,
        }.ToJsonString();

    [Fact]
    public async Task AGoneSameHostHolderOfTheSameSprintIsTakenOverAtOnce()
    {
        var world = DeadHolderWorld();

        var (exit, line) = await world.AcquireAsync(Token);

        Assert.Equal((0, "acquired", 41, null), (exit, (string?)line["verdict"], (int?)line["comment_id"], (string?)line["by"]));
        Assert.Equal(TookFive(["a.py", "new.txt"]), Takeover(line));
        Assert.Equal(
            [
                Post(EndBody(5, "holder-gone", F("successor", TakerSession), F("sprint", Sprint))),
                Patch(5, ClaimBody(DeadHolder, F("branch", Branch), F("session", Dead), F("sprint", Sprint), F("pid", "2165"), F("pstart", "976"), F("released", "holder-gone"))),
                Post(ClaimBody(Taker, F("branch", Branch), F("session", TakerSession), F("sprint", Sprint), F("pid", "2164"), F("pstart", "976"), F("took", "5"))),
                Ensure,
                Add,
            ],
            world.Gh.Mutations());
        Assert.Equal([Taker], world.Gh.Live().Select(marker => marker.Fields.Single(pair => pair.Key == "holder").Value));
    }

    [Fact]
    public async Task AHolderWhoseRecordNamesADeadProcessIsTakenOverToo()
    {
        var world = new ForgeClaimTakeoverWorld(Stamped(5, DeadClaim()));
        world.Liveness.ReadPid(2165, SessionReading.Gone); // the session is not what proves it: the process the claim records is gone

        var (exit, line) = await world.AcquireAsync(Token);

        Assert.Equal((0, "acquired", 41, null), (exit, (string?)line["verdict"], (int?)line["comment_id"], (string?)line["by"]));
        Assert.Equal(TookFive(["a.py", "new.txt"]), Takeover(line));
        Assert.Equal(Post(EndBody(5, "holder-gone", F("successor", TakerSession), F("sprint", Sprint))), world.Gh.Mutations()[0]);
        Assert.Equal(5, world.Gh.Mutations().Count);
    }

    [Theory]
    [InlineData("other host")]
    [InlineData("liveness unreadable")]
    [InlineData("holder still runs")]
    [InlineData("holder's process runs under a new session id")]
    [InlineData("claim has no session and no process")]
    [InlineData("claim has no sprint")]
    [InlineData("taker has no session")]
    [InlineData("taker has no sprint")]
    [InlineData("taker of another sprint")]
    public async Task EveryOtherCaseKeepsTheDayAndTheOwnerBox(string label)
    {
        var holder = label == "other host" ? $"not-{ThisHost}/session-dead" : DeadHolder;
        List<KeyValuePair<string, string>> fields = [F("branch", Branch), F("session", Dead), F("sprint", Sprint), F("pid", label == "holder's process runs under a new session id" ? "2166" : "2165"), F("pstart", "976")];
        switch (label)
        {
            case "other host":
                fields.RemoveAll(pair => pair.Key is "pid" or "pstart");
                break;
            case "claim has no session and no process":
                fields.RemoveAll(pair => pair.Key is "session" or "pid" or "pstart");
                break;
            case "claim has no sprint":
                fields.RemoveAll(pair => pair.Key == "sprint");
                break;
        }

        var world = new ForgeClaimTakeoverWorld(Stamped(5, ClaimBody(holder, [.. fields]), StaleOnly), Stamped(30, OwnerActionBody(5, holder)));
        world.StatusReady();
        world.Liveness.Read(Dead, label switch
        {
            "liveness unreadable" => SessionReading.Unreadable,
            "holder still runs" => SessionReading.Running,
            _ => SessionReading.Gone,
        });
        if (label == "holder's process runs under a new session id")
        {
            world.Liveness.ReadPid(2166, SessionReading.Running);
        }

        switch (label)
        {
            case "taker has no session":
                world.Environment.Remove("CLAUDE_CODE_SESSION_ID");
                break;
            case "taker has no sprint":
                world.Environment.Remove("CONSOLE_SPRINT_ID");
                break;
            case "taker of another sprint":
                world.Environment["CONSOLE_SPRINT_ID"] = "fedcba9876543210";
                break;
        }

        var (exit, line) = await world.AcquireAsync(Token);

        Assert.Equal((3, "held_by", holder), (exit, (string?)line["verdict"], (string?)line["by"]));
        Assert.Null(line["takeover"]);
        Assert.Empty(world.Gh.Mutations());

        var (statusExit, status) = await world.StatusAsync(Token);

        Assert.Equal((0, "stale", 5), (statusExit, (string?)status["verdict"], (int?)status["comment_id"]));
        Assert.Empty(status["released_abandoned"]!.AsArray());
        Assert.DoesNotContain(world.Gh.Mutations(), argv => argv.SequenceEqual(OwnerActionAdd)); // a stale verdict posts no prompt
        Assert.Empty(world.Gh.Live("owner-action")); // and withdraws the one posted before
        Assert.Single(world.Gh.Live()); // the claim itself stays live
        Assert.Empty(world.Git.Calls);
    }

    [Fact]
    public async Task ARegistryEntryThatCannotBeReadWholeKeepsTheDayAndTheOwnerBox()
    {
        var world = DeadHolderWorld(SessionReading.Unreadable); // a dangling symlink or a FIFO named for the holder reads unreadable

        var (exit, line) = await world.AcquireAsync(Token);

        Assert.Equal((3, "held_by", DeadHolder), (exit, (string?)line["verdict"], (string?)line["by"]));
        Assert.Null(line["takeover"]);
        Assert.Empty(world.Gh.Mutations());
    }

    [Fact]
    public async Task APrunableRegistrationIsNotReportedAsTheClaimedWorktree()
    {
        var world = DeadHolderWorld();
        world.Git.Listing = Listing.Replace("branch refs/heads/issue-7-x\0", "branch refs/heads/issue-7-x\0prunable gitdir file is gone\0");

        var (exit, line) = await world.AcquireAsync(Token);

        Assert.Equal((0, "acquired"), (exit, (string?)line["verdict"]));
        Assert.Null(line["takeover"]!["worktree"]);
        Assert.Null(line["takeover"]!["uncommitted"]);
        Assert.Equal([OriginCall, ListCall], world.Git.Calls);
    }

    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public async Task AcquireRecordsTheCallersOwnProcess(bool registryShowsItRunning)
    {
        var world = new ForgeClaimTakeoverWorld();
        if (!registryShowsItRunning)
        {
            world.Liveness.ProcessOf(Taker); // no running record names the session: no process fields
        }

        await world.AcquireAsync(Token, branch: null);

        List<KeyValuePair<string, string>> process = registryShowsItRunning ? [F("pid", "2164"), F("pstart", "976")] : [];
        Assert.Equal(Post(ClaimBody(Taker, [F("session", TakerSession), F("sprint", Sprint), .. process])), world.Gh.Mutations()[0]);
    }

    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public async Task ALosingReplacementClaimReportsTheTakeoverOnlyForItsOwnWinner(bool winnerIsTheCallersTakeover)
    {
        var batch = $"{ThisHost}/{ThisHost}-20261127-1310";
        var world = DeadHolderWorld();
        world.Liveness.ProcessOf(batch, F("pid", "2164"), F("pstart", "976"));
        var winning = winnerIsTheCallersTakeover
            ? new[] { F("branch", Branch), F("session", TakerSession), F("sprint", Sprint), F("pid", "2164"), F("pstart", "976"), F("took", "5") }
            : [F("branch", Branch), F("session", "0f0f0f0f-other"), F("sprint", Sprint), F("pid", "2166"), F("pstart", "976")];
        // The winner lands after the caller's end and release edit, before its own replacement claim, and holds the smaller comment id.
        global::System.Numerics.BigInteger winner = 0;
        world.Gh.After(
            argv => argv.SequenceEqual(ForgeMarkersWorld.List),
            3,
            async () => winner = (await ForgeMarkers.WriteAsync(world.Gh.Store.Forge, Slug, Issue, "claim", [.. ForgeMarkersWorld.Match, F("holder", batch), .. winning], $"Claimed by {batch}.", ForgeMarkersWorld.Match, cancellationToken: Token)).OwnId);

        var (exit, line) = await world.AcquireAsync(Token, holder: batch);

        Assert.NotEqual(0, winner);
        Assert.Equal((0, "already_held", (int)winner), (exit, (string?)line["verdict"], (int?)line["comment_id"])); // the winner's comment, not the caller's deleted one
        Assert.Equal(winnerIsTheCallersTakeover ? TookFive(["a.py", "new.txt"]) : null, line["takeover"]?.ToJsonString());
    }

    [Fact]
    public async Task UncommittedEditsAreReportedNeverDiscarded()
    {
        var world = DeadHolderWorld();
        world.Git.Status = " M a.py\0?? new.txt\0R  moved.py\0old.py\0";

        var (_, line) = await world.AcquireAsync(Token);

        Assert.Equal(TookFive(["a.py", "new.txt", "moved.py"]), Takeover(line));
        Assert.Equal([OriginCall, ListCall, StatusCall], world.Git.Calls);
        Assert.All(world.Git.MutationsBefore, mutations => Assert.Equal(0, mutations)); // git is read before the end is posted
    }

    [Fact]
    public async Task ATakeoverWhoseWorktreeCannotBeFoundStillTakesOver()
    {
        var world = DeadHolderWorld();
        world.Git.Listing = "worktree /srv/repo\0branch refs/heads/main\0\0";
        world.Git.Status = null;

        var (exit, line) = await world.AcquireAsync(Token);

        Assert.Equal((0, "acquired"), (exit, (string?)line["verdict"]));
        Assert.Null(line["takeover"]!["worktree"]);
        Assert.Null(line["takeover"]!["uncommitted"]);
        Assert.Equal([OriginCall, ListCall], world.Git.Calls);
    }

    [Fact]
    public async Task AWorktreeOfAnotherRepositoryIsNotReported()
    {
        var world = DeadHolderWorld();
        world.Git.Origin = "git@github.com:octo/other.git\n";

        var (exit, line) = await world.AcquireAsync(Token);

        Assert.Equal((0, "acquired"), (exit, (string?)line["verdict"]));
        Assert.Null(line["takeover"]!["worktree"]);
        Assert.Null(line["takeover"]!["uncommitted"]);
        Assert.Equal([OriginCall], world.Git.Calls);
    }
}
