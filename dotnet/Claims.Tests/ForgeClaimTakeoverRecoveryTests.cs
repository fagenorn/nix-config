using global::System.Numerics;
using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using Xunit;
using static AgentTools.Claims.Tests.ForgeClaimTakeoverWorld;
using static AgentTools.Claims.Tests.ForgeClaimWorld;

namespace AgentTools.Claims.Tests;

/// <summary><c>TakeoverRecoveryTest</c> of the removed Python test_forge_claims_takeover, through the whole command over the production
/// <see cref="ClaimHost"/> (<see cref="ForgeClaimTakeoverWorld"/>): a takeover or handoff interrupted part-way, finished by its
/// successor and only by it, and the report an already-held acquire gives of it. Its ports, one per Python test:
/// <c>test_a_retried_takeover_still_reports_it</c>, <c>test_a_retry_reports_the_worktree_read_before_the_end</c>,
/// <c>test_only_the_successor_finishes_an_interrupted_takeover</c>, <c>test_an_already_held_acquire_after_a_takeover_reports_it</c>,
/// <c>test_an_older_takeover_is_not_reported_again</c>, <c>test_the_same_session_of_the_same_holder_stays_already_held</c>,
/// <c>test_a_same_holder_claim_that_changed_is_not_refreshed</c>, <c>test_a_handoff_follows_the_claim_that_now_holds</c>,
/// <c>test_a_handoff_overwritten_by_another_session_reports_nothing</c>, <c>test_a_handoff_retires_only_the_prompts_it_found</c>,
/// <c>test_a_handoff_then_a_renewal_by_another_session_reports_nothing</c>,
/// <c>test_a_handoff_keeps_reporting_the_branch_it_found_after_a_renewal_changes_the_branch</c> and
/// <c>test_a_handoff_restores_the_owner_label_for_a_prompt_posted_meanwhile</c>. <c>test_a_new_session_of_the_same_holder_takes_over_a_gone_session</c>
/// is ForgeClaimTakeoverTests.AClaimOfTheCallersHolderRecordingAnotherGoneSessionIsTakenOverInPlace. A batch's holder is the caller's
/// own process (the Python patches its ancestors to [2164]). Another caller's write lands right after a call, as the Python
/// <c>interleave</c> does; the store numbers it after the comments it holds (the Python gave it a chosen id), so the caller's own
/// comments are numbered after it where that matters. A retried call shows in the call log, as the Python's faults of the forge's
/// own functions did not; the registry's record of a session, or the lack of one, arrives as the reading it gives.</summary>
public sealed class ForgeClaimTakeoverRecoveryTests
{
    private const string NetworkDown = "Post \"https://api.github.com/graphql\": dial tcp 20.250.119.72:443: connect: network is unreachable";

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private static string Batch => $"{ThisHost}/{ThisHost}-20261127-1310";

    private static KeyValuePair<string, string> F(string key, string value) => KeyValuePair.Create(key, value);

    private static JsonObject Stamped(int id, string body, string at = ForgeMarkersWorld.T0) => ForgeMarkersWorld.Comment(id, body, at);

    private static KeyValuePair<string, string>[] Dead2165 => [F("pid", "2165"), F("pstart", "976")];

    private static KeyValuePair<string, string>[] Taker2164 => [F("pid", "2164"), F("pstart", "976")];

    private static string End => EndBody(5, "holder-gone", F("successor", TakerSession), F("sprint", Sprint));

    private static string OtherEnd => EndBody(5, "holder-gone", F("successor", "0f0f0f0f-other"), F("sprint", Sprint));

    private static string Released5 => ClaimBody(DeadHolder, [F("branch", Branch), F("session", Dead), F("sprint", Sprint), .. Dead2165, F("released", "holder-gone")]);

    private static string NewClaim => ClaimBody(Taker, [F("branch", Branch), F("session", TakerSession), F("sprint", Sprint), .. Taker2164, F("took", "5")]);

    private static string Plain => ClaimBody(Taker, [F("branch", Branch), F("session", TakerSession), F("sprint", Sprint), .. Taker2164]);

    private static string Gone5 => ClaimBody(Batch, [F("branch", Branch), F("session", Dead), F("sprint", Sprint), .. Dead2165]);

    private static string PlainBatch => ClaimBody(Batch, [F("branch", Branch), F("session", TakerSession), F("sprint", Sprint), .. Taker2164]);

    private static string Handed => ClaimBody(Batch, [F("branch", Branch), F("session", TakerSession), F("sprint", Sprint), .. Taker2164, F("took", "5"), F("tookbranch", Branch)]);

    private static IReadOnlyList<string> End30(string reason) => Post(EndBody(30, reason));

    // The takeover of claim 5 as the user sees it, its holder the dead session's or the batch.
    private static string Report(string holder, string?[]? uncommitted = null, string? branch = Branch, string? worktree = Worktree) =>
        new JsonObject
        {
            ["branch"] = branch,
            ["claim"] = 5,
            ["holder"] = holder,
            ["uncommitted"] = new JsonArray([.. (uncommitted ?? ["a.py", "new.txt"]).Select(path => JsonValue.Create(path))]),
            ["worktree"] = worktree,
        }.ToJsonString();

    private static string Takeover(JsonObject line) => line["takeover"]!.ToJsonString();

    private static (int, string?, int?) Answer(int exit, JsonObject line) => (exit, (string?)line["verdict"], (int?)line["comment_id"]);

    // The world of the Python setUp: the registry shows the caller running and the dead session, whatever its pid, gone.
    private static ForgeClaimTakeoverWorld World(params JsonObject[] comments)
    {
        var world = new ForgeClaimTakeoverWorld(comments);
        world.Liveness.Read(Dead, SessionReading.Gone);
        world.Liveness.ReadPid(2165, SessionReading.Gone);
        world.Liveness.ProcessOf(Batch, [.. Taker2164]);
        return world;
    }

    private static bool IsEdit(IReadOnlyList<string> argv) => argv is ["api", "-X", "PATCH", ..];

    private static bool IsPost(IReadOnlyList<string> argv) => argv is ["api", "-X", "POST", var path, ..] && path.EndsWith("/comments", StringComparison.Ordinal);

    private static IEnumerable<BigInteger> Prompts(ForgeClaimTakeoverWorld world) => world.Gh.Live("owner-action").Select(marker => marker.CommentId);

    [Theory]
    [InlineData("edit fails once")]
    [InlineData("edit reply lost")]
    public async Task ARetriedTakeoverStillReportsIt(string label)
    {
        var world = World(Stamped(5, DeadClaim()));
        if (label == "edit fails once")
        {
            world.Gh.FailNext(IsEdit, NetworkDown);
        }
        else
        {
            world.Gh.LoseReplyNext(IsEdit, NetworkDown);
        }

        var (exit, line) = await world.AcquireAsync(Token);

        Assert.Equal((0, "acquired", 41), Answer(exit, line));
        Assert.Equal(Report(DeadHolder), Takeover(line));
        Assert.Equal([TimeSpan.FromSeconds(20)], world.Slept);
        Assert.Single(world.Gh.Mutations(), argv => argv.SequenceEqual(Post(End)));
        Assert.Equal(Released5, world.Gh.Body(5));
        Assert.Equal([Taker], world.Gh.Live().Select(marker => marker.Fields.Single(pair => pair.Key == "holder").Value));
        Assert.Equal(NewClaim, world.Gh.Body(41));
        Assert.Equal([OriginCall, ListCall, StatusCall], world.Git.Calls);
        if (label == "edit reply lost")
        {
            Assert.Single(world.Gh.Mutations(), argv => argv.SequenceEqual(Patch(5, Released5)));
        }
    }

    [Fact]
    public async Task ARetryReportsTheWorktreeReadBeforeTheEnd()
    {
        var world = World(Stamped(5, DeadClaim()));
        world.Gh.LoseReplyNext(IsEdit, NetworkDown);
        world.AfterListing(3, () =>
        {
            world.Git.Status = "?? later.txt\0"; // the worktree changes after the end was posted
            return Task.CompletedTask;
        });

        var (exit, line) = await world.AcquireAsync(Token);

        Assert.Equal((0, "acquired", 41), Answer(exit, line));
        Assert.Equal([TimeSpan.FromSeconds(20)], world.Slept);
        Assert.Equal(["a.py", "new.txt"], line["takeover"]!["uncommitted"]!.AsArray().Select(path => (string?)path));
        Assert.Equal([OriginCall, ListCall, StatusCall], world.Git.Calls);
        Assert.All(world.Git.MutationsBefore, mutations => Assert.Equal(0, mutations)); // git is read before the end is posted
    }

    [Theory]
    [InlineData("the successor's end")]
    [InlineData("two ends, the caller's first")]
    [InlineData("another successor")]
    [InlineData("another sprint")]
    [InlineData("an ordinary release")]
    [InlineData("two ends, another successor first")]
    [InlineData("an ordinary release first")]
    [InlineData("caller without a session")]
    public async Task OnlyTheSuccessorFinishesAnInterruptedTakeover(string label)
    {
        JsonObject[] ends = label switch
        {
            "the successor's end" => [Stamped(39, End)],
            "two ends, the caller's first" => [Stamped(38, End), Stamped(39, OtherEnd)],
            "another successor" => [Stamped(39, OtherEnd)],
            "another sprint" => [Stamped(39, EndBody(5, "holder-gone", F("successor", TakerSession), F("sprint", "fedcba9876543210")))],
            "an ordinary release" => [Stamped(39, EndBody(5, "holder-gone"))],
            "two ends, another successor first" => [Stamped(38, OtherEnd), Stamped(39, End)],
            "an ordinary release first" => [Stamped(38, EndBody(5, "done")), Stamped(39, End)],
            _ => [Stamped(39, End)],
        };
        var world = World([Stamped(5, DeadClaim(), Old), Stamped(30, OwnerActionBody(5, DeadHolder)), .. ends]);
        if (label == "caller without a session")
        {
            world.Environment.Remove("CLAUDE_CODE_SESSION_ID");
            world.Liveness.ProcessOf(Taker); // no session names a running record: no process fields
        }

        var (exit, line) = await world.AcquireAsync(Token);

        if (label is "the successor's end" or "two ends, the caller's first")
        {
            Assert.Equal((0, "acquired", 41), Answer(exit, line));
            Assert.Equal(Report(DeadHolder), Takeover(line));
            Assert.Equal(
                [Patch(5, Released5), End30("released"), OwnerActionRemove, Post(NewClaim), Ensure, Add],
                world.Gh.Mutations());
        }
        else
        {
            var plain = label == "caller without a session" ? ClaimBody(Taker, F("branch", Branch), F("sprint", Sprint)) : Plain;
            Assert.Equal((0, "acquired", 40), Answer(exit, line));
            Assert.Null(line["takeover"]);
            Assert.Empty(world.Git.Calls);
            Assert.Equal([Post(plain), Ensure, Add], world.Gh.Mutations());
        }
    }

    [Fact]
    public async Task AnAlreadyHeldAcquireAfterATakeoverReportsIt()
    {
        var world = World(Stamped(5, Released5), Stamped(39, End), Stamped(41, NewClaim));

        var (exit, line) = await world.AcquireAsync(Token);

        Assert.Equal((0, "already_held", 41), Answer(exit, line));
        Assert.Equal(Report(DeadHolder), Takeover(line));
        Assert.Equal([Ensure, Add], world.Gh.Mutations());
    }

    [Fact]
    public async Task AnOlderTakeoverIsNotReportedAgain()
    {
        // A later claim was released: the older takeover is behind it. (The ids sit below the next one the store hands out.)
        var later = World(Stamped(5, Released5), Stamped(36, End), Stamped(38, ClaimBody(Taker, F("released", "done"))), Stamped(39, EndBody(38, "done")));

        var (exit, line) = await later.AcquireAsync(Token);

        Assert.Equal((0, "acquired", 40), Answer(exit, line));
        Assert.Null(line["takeover"]);
        Assert.Empty(later.Git.Calls);

        // Another holder holds it now.
        var other = World(Stamped(5, Released5), Stamped(39, End), Stamped(41, ClaimBody("anis-desktop/batch-x")));

        var (heldExit, held) = await other.AcquireAsync(Token);

        Assert.Equal((3, "held_by", "anis-desktop/batch-x"), (heldExit, (string?)held["verdict"], (string?)held["by"]));
        Assert.Null(held["takeover"]);
    }

    [Theory]
    [InlineData("same session")]
    [InlineData("runner still runs")]
    [InlineData("caller not in the registry")]
    [InlineData("after the handoff")]
    [InlineData("same session, another sprint")]
    public async Task TheSameSessionOfTheSameHolderStaysAlreadyHeld(string label)
    {
        var claim = label switch
        {
            "same session" => ClaimBody(Batch, F("branch", Branch), F("session", TakerSession), F("sprint", Sprint)),
            "runner still runs" => ClaimBody(Batch, F("branch", Branch), F("session", Dead), F("sprint", Sprint), F("pid", "2166"), F("pstart", "976")),
            "caller not in the registry" => Gone5,
            _ => Handed,
        };
        var world = World(Stamped(5, claim));
        switch (label)
        {
            case "runner still runs":
                world.Liveness.ReadPid(2166, SessionReading.Running);
                break;
            case "caller not in the registry":
                world.Liveness.ReadPid(2165, SessionReading.Unreadable); // the registry does not show the caller running, so it proves nothing
                break;
            case "same session, another sprint":
                world.Environment["CONSOLE_SPRINT_ID"] = "fedcba9876543210";
                break;
        }

        var (exit, line) = await world.AcquireAsync(Token, holder: Batch);

        Assert.Equal((0, "already_held", 5), Answer(exit, line));
        Assert.Equal([Ensure, Add], world.Gh.Mutations());
        if (label == "after the handoff")
        {
            Assert.Equal(Report(Batch), Takeover(line));
        }
        else
        {
            Assert.Null(line["takeover"]);
            Assert.Empty(world.Git.Calls);
        }
    }

    [Fact]
    public async Task ASameHolderClaimThatChangedIsNotRefreshed()
    {
        var world = World(Stamped(5, Gone5));
        world.AfterListing(1, () => world.RewriteAsync(5, ClaimBody(Batch, F("branch", Branch), F("session", Dead), F("sprint", Sprint), F("renewed", "1")), Token));

        var (exit, line) = await world.AcquireAsync(Token, holder: Batch);

        Assert.Equal((0, "already_held", 5), Answer(exit, line));
        Assert.Null(line["takeover"]);
        Assert.Equal([Ensure, Add], world.Gh.Mutations());
    }

    [Fact]
    public async Task AHandoffFollowsTheClaimThatNowHolds()
    {
        // Released before the fresh listing.
        var released = World(Stamped(5, Gone5));
        released.AfterListing(1, () => released.AppendAsync(EndBody(5, "done"), Token));

        var (exit, line) = await released.AcquireAsync(Token, holder: Batch);

        Assert.Equal((0, "acquired", 41), Answer(exit, line)); // the release is comment 40
        Assert.Null(line["takeover"]);
        Assert.Equal([Post(PlainBatch), Ensure, Add], released.Gh.Mutations());

        // Replaced by another holder.
        var replaced = World(Stamped(5, Gone5));
        replaced.AfterListing(1, async () =>
        {
            await replaced.AppendAsync(EndBody(5, "done"), Token);
            await replaced.AppendAsync(ClaimBody("anis-desktop/batch-x"), Token);
        });

        var (replacedExit, other) = await replaced.AcquireAsync(Token, holder: Batch);

        Assert.Equal((3, "held_by", 41, "anis-desktop/batch-x"), (replacedExit, (string?)other["verdict"], (int?)other["comment_id"], (string?)other["by"])); // the end is 40
        Assert.Null(other["takeover"]);
        Assert.Empty(replaced.Gh.Mutations());

        // Released after the edit.
        var after = World(Stamped(5, Gone5));
        after.AfterListing(2, () => after.AppendAsync(EndBody(5, "done"), Token));

        var (afterExit, late) = await after.AcquireAsync(Token, holder: Batch);

        Assert.Equal((0, "acquired", 41), Answer(afterExit, late));
        Assert.Null(late["takeover"]);
        Assert.Equal([Patch(5, Handed), Post(PlainBatch), Ensure, Add], after.Gh.Mutations());
    }

    [Fact]
    public async Task AHandoffOverwrittenByAnotherSessionReportsNothing()
    {
        var world = World(Stamped(5, Gone5, Old), Stamped(30, OwnerActionBody(5, Batch)));
        // The edit lands, and another session's claim overwrites it before the caller reads it back.
        world.Gh.After(IsEdit, 1, () => world.RewriteAsync(5, ClaimBody(Batch, F("branch", Branch), F("session", "0f0f0f0f-other"), F("sprint", Sprint), F("took", "5")), Token));

        var (exit, line) = await world.AcquireAsync(Token, holder: Batch);

        Assert.Equal((0, "already_held", 5), Answer(exit, line));
        Assert.Null(line["takeover"]);
        Assert.Equal([Patch(5, Handed), Ensure, Add], world.Gh.Mutations());
        Assert.Equal<BigInteger[]>([30], [.. Prompts(world)]);
    }

    [Fact]
    public async Task AHandoffRetiresOnlyThePromptsItFound()
    {
        var unrelated = ForgeMarkers.Render("owner-action", [.. ForgeMarkersWorld.Match, F("reason", "conflict"), F("holder", Batch)], "Resolve the conflict.");

        // The handoff.
        var handoff = World(Stamped(5, Gone5, Old), Stamped(30, OwnerActionBody(5, Batch)), Stamped(31, unrelated));

        var (exit, line) = await handoff.AcquireAsync(Token, holder: Batch);

        Assert.Equal((0, "already_held", 5), Answer(exit, line));
        Assert.Equal(Report(Batch), Takeover(line));
        Assert.Equal([Patch(5, Handed), End30("renewed"), Ensure, Add], handoff.Gh.Mutations());
        Assert.Equal<BigInteger[]>([31], [.. Prompts(handoff)]);

        // A retry after a failed retirement: a prompt posted after the fresh listing is not the one it found.
        var failedRetirement = World(Stamped(5, Gone5, Old), Stamped(30, OwnerActionBody(5, Batch)));
        failedRetirement.Gh.FailNext(IsPost, NetworkDown);
        failedRetirement.AfterListing(3, () => failedRetirement.AppendAsync(OwnerActionBody(5, Batch), Token));

        var (retryExit, retry) = await failedRetirement.AcquireAsync(Token, holder: Batch);

        Assert.Equal((0, "already_held", 5), Answer(retryExit, retry));
        Assert.Equal(Report(Batch), Takeover(retry));
        Assert.Equal([TimeSpan.FromSeconds(20)], failedRetirement.Slept);
        Assert.Single(failedRetirement.Gh.Mutations(), argv => argv.SequenceEqual(Patch(5, Handed)));
        Assert.Contains(End30("renewed"), failedRetirement.Gh.Mutations(), new ArgvComparer());
        Assert.DoesNotContain(OwnerActionRemove, failedRetirement.Gh.Mutations(), new ArgvComparer());
        Assert.Equal<BigInteger[]>([40], [.. Prompts(failedRetirement)]);
        Assert.Equal([OriginCall, ListCall, StatusCall], failedRetirement.Git.Calls);

        // A retry after a failed label removal: the removal is tried again.
        var failedLabel = World(Stamped(5, Gone5, Old), Stamped(30, OwnerActionBody(5, Batch)));
        failedLabel.Gh.FailNext(argv => argv.SequenceEqual(OwnerActionRemove), NetworkDown);

        var (labelExit, label) = await failedLabel.AcquireAsync(Token, holder: Batch);

        Assert.Equal((0, "already_held", 5), Answer(labelExit, label));
        Assert.Equal(Report(Batch), Takeover(label));
        Assert.Equal([TimeSpan.FromSeconds(20)], failedLabel.Slept);
        // The call log shows the removal that failed, as the Python's fault of its own function left no call.
        Assert.Equal([Patch(5, Handed), End30("renewed"), OwnerActionRemove, OwnerActionRemove, Ensure, Add], failedLabel.Gh.Mutations());

        // A later call.
        var later = World(Stamped(5, Handed), Stamped(60, OwnerActionBody(5, Batch)));

        var (laterExit, next) = await later.AcquireAsync(Token, holder: Batch);

        Assert.Equal((0, "already_held", 5), Answer(laterExit, next));
        Assert.Equal(Report(Batch), Takeover(next));
        Assert.Equal([Ensure, Add], later.Gh.Mutations());
        Assert.Equal<BigInteger[]>([60], [.. Prompts(later)]);
    }

    [Fact]
    public async Task AHandoffThenARenewalByAnotherSessionReportsNothing()
    {
        var world = World(Stamped(5, Handed));
        world.Environment["CLAUDE_CODE_SESSION_ID"] = "0f0f0f0f-next";

        var (renewExit, renewed) = await world.RenewAsync(Token, Batch);
        Assert.Equal((0, "renewed"), (renewExit, (string?)renewed["verdict"]));

        var (exit, line) = await world.AcquireAsync(Token, holder: Batch);

        Assert.Equal((0, "already_held", 5), Answer(exit, line));
        Assert.Null(line["takeover"]);
        Assert.Empty(world.Git.Calls);
    }

    [Theory]
    [InlineData("a branch")]
    [InlineData("no branch")]
    public async Task AHandoffKeepsReportingTheBranchItFoundAfterARenewalChangesTheBranch(string label)
    {
        const string Other = "issue-7-other";
        var expected = label == "a branch" ? Branch : null;
        var gone = ClaimBody(Batch, [.. expected is null ? Array.Empty<KeyValuePair<string, string>>() : [F("branch", expected)], F("session", Dead), F("sprint", Sprint), .. Dead2165]);
        var world = World(Stamped(5, gone));
        await world.AcquireAsync(Token, holder: Batch);

        var (renewExit, renewed) = await world.RunAsync(["renew", "--repo", Slug, "--issue", Issue.ToString(), "--holder", Batch, "--branch", Other], Token);
        Assert.Equal((0, "renewed"), (renewExit, (string?)renewed["verdict"]));
        var (exit, line) = await world.AcquireAsync(Token, holder: Batch);

        Assert.Equal((0, "already_held", 5), Answer(exit, line));
        Assert.Equal(expected, (string?)line["takeover"]!["branch"]);
        Assert.Equal(expected is null ? null : Worktree, (string?)line["takeover"]!["worktree"]);
        Assert.Contains($"branch={Other}", world.Gh.Body(5), StringComparison.Ordinal);
        Assert.Contains($"tookbranch={expected ?? "-"}", world.Gh.Body(5), StringComparison.Ordinal);
    }

    [Fact]
    public async Task AHandoffRestoresTheOwnerLabelForAPromptPostedMeanwhile()
    {
        var world = World(Stamped(5, Gone5, Old), Stamped(30, OwnerActionBody(5, Batch)));
        // A concurrent status posts and labels a new prompt as the label comes off.
        world.Gh.After(argv => argv.SequenceEqual(OwnerActionRemove), 1, () => world.AppendAsync(OwnerActionBody(5, Batch), Token));

        var (exit, line) = await world.AcquireAsync(Token, holder: Batch);

        Assert.Equal((0, "already_held", 5), Answer(exit, line));
        Assert.Equal(
            [Patch(5, Handed), End30("renewed"), OwnerActionRemove, OwnerActionEnsure, OwnerActionAdd, Ensure, Add],
            world.Gh.Mutations());
        Assert.Equal<BigInteger[]>([41], [.. Prompts(world)]); // the retirement of prompt 30 is comment 40
    }

    private sealed class ArgvComparer : IEqualityComparer<IReadOnlyList<string>>
    {
        public bool Equals(IReadOnlyList<string>? x, IReadOnlyList<string>? y) => x is not null && y is not null && x.SequenceEqual(y);

        public int GetHashCode(IReadOnlyList<string> argv) => string.Join('\0', argv).GetHashCode(StringComparison.Ordinal);
    }
}
