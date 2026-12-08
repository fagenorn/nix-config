using global::System.Numerics;
using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;
using Xunit;
using static AgentTools.Claims.Tests.ForgeClaimWorld;

namespace AgentTools.Claims.Tests;

/// <summary>The bodies and runner the owner-action command tests share, as the helpers at the head of tests/test_forge_owner_action.py:
/// OWNER-trusted comments, a marker of one reason, a decision prompt with its boxes, and one run of the command.</summary>
internal static class OwnerActionKit
{
    public static readonly (string Question, string[] Options)[] Questions =
    [
        ("Which host runs the paid smoke test?", ["Run it on host one.", "Run it on host two."]),
        ("May the delivery push the scratch branch?", ["Approve: push the scratch branch."]),
    ];

    public static readonly IReadOnlyList<string> AnsweredRemove = ["api", "-X", "DELETE", $"repos/{Slug}/issues/{Issue}/labels/owner-answered"];

    public static CancellationToken Token => TestContext.Current.CancellationToken;

    private static KeyValuePair<string, string> F(string key, string value) => KeyValuePair.Create(key, value);

    public static JsonObject Comment(int id, string body, string association = "OWNER") =>
        ForgeMarkersWorld.Comment(id, body, association: association);

    public static string MarkerBody(string reason = "decision", params string[] items) =>
        ForgeMarkers.Render(
            "owner-action",
            [F("issue", Issue.ToString()), F("reason", reason), F("holder", Me)],
            OwnerActionPrompt.Sentences[reason],
            string.Join("\n", (items.Length == 0 ? ["Which flag?"] : items).Select(item => $"- {item}")));

    public static string BoxBody(
        (string Question, string[] Options)[]? questions = null,
        IReadOnlyCollection<(int, int)>? ticks = null,
        int round = 1,
        string? rec = null,
        string? clears = null,
        bool digest = true)
    {
        questions ??= Questions;
        ticks ??= [];
        List<KeyValuePair<string, string>> fields = [F("issue", Issue.ToString()), F("reason", "decision"), F("holder", Me), F("round", round.ToString())];
        if (digest)
        {
            fields.Add(F("opts", OwnerActionPrompt.OptionsDigest(questions.Select(q => new PromptQuestion(q.Question, q.Options)))));
        }

        if (rec is not null)
        {
            fields.Add(F("rec", rec));
        }

        if (clears is not null)
        {
            fields.Add(F("clears", clears));
        }

        var lines = new List<string>();
        for (var qi = 0; qi < questions.Length; qi++)
        {
            lines.Add("");
            lines.Add($"**Q{qi + 1}.** {questions[qi].Question}");
            lines.AddRange(questions[qi].Options.Select((option, oi) => $"- [{(ticks.Contains((qi, oi)) ? 'x' : ' ')}] {option}"));
        }

        return ForgeMarkers.Render("owner-action", fields, OwnerActionPrompt.Sentences["decision"], string.Join("\n", lines));
    }

    public static string[] Action(string name, string reason = "decision") =>
        ["owner-action", name, "--repo", Slug, "--issue", Issue.ToString(), "--reason", reason];

    /// <summary>One run of the command: its exit, the one JSON line it printed and that line's text.</summary>
    public static async Task<(int Exit, JsonObject Line, string Text)> Run(IGh gh, Func<TimeSpan, CancellationToken, Task>? sleep, params string[] argv)
    {
        var forge = new Forge(gh, NullLogger<Forge>.Instance);
        var command = new ForgeClaimCommand(new ForgeClaim(forge, new ClaimHost(_ => null, new StubLiveness())), NullLogger<ForgeClaimCommand>.Instance, sleep);
        var output = new StringWriter();

        var exit = await command.RunAsync(argv, output, Token);

        var text = output.ToString();
        Assert.Equal(text.Length - 1, text.IndexOf('\n')); // exactly one JSON object, one line
        return (exit, (JsonObject)JsonNode.Parse(text)!, text);
    }
}

/// <summary>EndTest, StatusTest and the status and end cases of DecisionBoxTest of tests/test_forge_owner_action.py, over the
/// forge-claim world: the gh calls <c>owner-action end</c> makes and the one JSON line <c>end</c> and <c>status</c> print.</summary>
public sealed class OwnerActionEndStatusTests
{
    private static string Str(JsonObject line, string key) => line[key]!.GetValue<string>();

    private static IEnumerable<int> Ids(JsonObject line, string key) => line[key]!.AsArray().Select(node => node!.GetValue<int>());

    private static async Task<(int Exit, JsonObject Line)> Run(ForgeClaimWorld world, params string[] argv)
    {
        var (exit, line, _) = await OwnerActionKit.Run(world, null, argv);
        return (exit, line);
    }

    private static IReadOnlyList<IReadOnlyList<string>> Ends(params (int Of, string Reason)[] ends) =>
        [.. ends.Select(end => Post(ForgeMarkers.EndBody(end.Of, end.Reason)))];

    // EndTest

    [Fact]
    public async Task EndEndsEveryLiveMarkerOfTheReasonAndDropsTheLabel()
    {
        var world = new ForgeClaimWorld(OwnerActionKit.Comment(30, OwnerActionKit.MarkerBody()));
        world.Store.PostedAssociation = "OWNER"; // the end marker a decision end posts is a trusted one, as its fresh listing reads

        var (exit, line) = await Run(world, OwnerActionKit.Action("end"));

        Assert.Equal((0, "ended"), (exit, Str(line, "verdict")));
        Assert.Equal([30], Ids(line, "ended"));
        Assert.Equal([.. Ends((30, "resolved")), OwnerActionKit.AnsweredRemove, OwnerActionRemove], world.Mutations());
        Assert.Empty(world.Live("owner-action"));
    }

    [Fact]
    public async Task EndKeepsTheLabelWhileAnotherOwnerActionLives()
    {
        var world = new ForgeClaimWorld(
            OwnerActionKit.Comment(30, OwnerActionKit.MarkerBody()),
            OwnerActionKit.Comment(31, OwnerActionKit.MarkerBody("conflict", "x")));

        var (exit, line) = await Run(world, OwnerActionKit.Action("end"));

        Assert.Equal(0, exit);
        Assert.Equal([30], Ids(line, "ended"));
        Assert.Equal([.. Ends((30, "resolved")), OwnerActionKit.AnsweredRemove], world.Mutations());
    }

    [Fact]
    public async Task EndGivesTheLabelBackToAPromptPostedAfterItsListing()
    {
        // The listing shows one live marker; another post lands and labels, then end removes the label (the port of ForgeClaim's restore).
        var world = new ForgeClaimWorld(OwnerActionKit.Comment(30, OwnerActionKit.MarkerBody("conflict")));
        world.After(
            argv => argv.SequenceEqual(ForgeMarkersWorld.List),
            1,
            async () =>
            {
                var match = new[] { KeyValuePair.Create("issue", Issue.ToString()), KeyValuePair.Create("reason", "needs-label") };
                var written = await ForgeMarkers.WriteAsync(
                    world.Store.Forge, Slug, Issue, "owner-action", [.. match, KeyValuePair.Create("holder", Other)], OwnerActionPrompt.Sentences["needs-label"], match, "- label it", cancellationToken: OwnerActionKit.Token);
                Assert.True(written.Won);
            });

        var (exit, line) = await Run(world, OwnerActionKit.Action("end", "conflict"));

        Assert.Equal(0, exit);
        Assert.Equal([30], Ids(line, "ended"));
        Assert.Equal([OwnerActionRemove, OwnerActionEnsure, OwnerActionAdd], world.Mutations().TakeLast(3));
        Assert.Single(world.Live("owner-action"));
    }

    [Fact]
    public async Task EndWithNothingLiveIsNone()
    {
        var world = new ForgeClaimWorld();

        var (exit, line) = await Run(world, OwnerActionKit.Action("end", "conflict"));

        Assert.Equal((0, "none", 0), (exit, Str(line, "verdict"), line["ended"]!.AsArray().Count));
        Assert.Empty(world.Mutations());
    }

    [Fact]
    public async Task ADecisionEndWithNothingLiveStillClearsBothLabels()
    {
        var world = new ForgeClaimWorld();

        var (exit, line) = await Run(world, OwnerActionKit.Action("end"));

        Assert.Equal((0, "none", 0), (exit, Str(line, "verdict"), line["ended"]!.AsArray().Count));
        Assert.Equal([OwnerActionKit.AnsweredRemove, OwnerActionRemove], world.Mutations());
    }

    [Fact]
    public async Task EndPrintsItsOwnLineWithTheEndedIdsAndNoHolder()
    {
        var world = new ForgeClaimWorld(OwnerActionKit.Comment(30, OwnerActionKit.MarkerBody("conflict")));

        var (_, _, text) = await OwnerActionKit.Run(world, null, OwnerActionKit.Action("end", "conflict"));

        Assert.Equal(
            """{"action": "end", "command": "owner-action", "comment_id": 30, "ended": [30], "issue": 7, "reason": "conflict", "repo": "octo/widgets", "verdict": "ended"}""" + "\n",
            text);
    }

    // StatusTest

    [Fact]
    public async Task StatusWithoutRepliesIsOpenAndWithoutMarkerIsNone()
    {
        var world = new ForgeClaimWorld(OwnerActionKit.Comment(30, OwnerActionKit.MarkerBody()), OwnerActionKit.Comment(31, "do X", "NONE"));

        Assert.Equal("open", Str((await Run(world, OwnerActionKit.Action("status"))).Line, "verdict"));
        Assert.Equal("none", Str((await Run(world, OwnerActionKit.Action("status", "conflict"))).Line, "verdict"));
    }

    [Fact]
    public async Task MarkerItemsAreTheBulletLinesAfterTheSentence()
    {
        var body = OwnerActionKit.MarkerBody("conflict", "Merge conflict in flake.lock", "second");
        var world = new ForgeClaimWorld(OwnerActionKit.Comment(30, body));

        var (exit, line, text) = await OwnerActionKit.Run(world, null, OwnerActionKit.Action("status", "conflict"));

        Assert.Equal(0, exit);
        Assert.Equal(["Merge conflict in flake.lock", "second"], line["items"]!.AsArray().Select(node => node!.GetValue<string>()));
        Assert.Equal(
            """{"action": "status", "command": "owner-action", "comment_id": 30, "issue": 7, "items": ["Merge conflict in flake.lock", "second"], "reason": "conflict", "repo": "octo/widgets", "verdict": "open"}""" + "\n",
            text);
    }

    [Fact]
    public async Task StatusOfNothingLiveIsNoneWithNoItems()
    {
        var (exit, _, text) = await OwnerActionKit.Run(new ForgeClaimWorld(), null, OwnerActionKit.Action("status", "needs-label"));

        Assert.Equal(0, exit);
        Assert.Equal(
            """{"action": "status", "command": "owner-action", "comment_id": null, "issue": 7, "items": [], "reason": "needs-label", "repo": "octo/widgets", "verdict": "none"}""" + "\n",
            text);
    }

    [Fact]
    public void TheMarkerSentenceIsTheSecondLineCollapsed()
    {
        var spaced = ForgeMarkers.Render("owner-action", [KeyValuePair.Create("issue", "7"), KeyValuePair.Create("reason", "conflict"), KeyValuePair.Create("holder", Me)], "  Two   spaces  ");
        var marker = ForgeMarkers.Parse(global::System.Text.Json.JsonDocument.Parse(OwnerActionKit.Comment(31, spaced).ToJsonString()).RootElement)!;

        Assert.Equal("Two spaces", OwnerActionPrompt.MarkerSentence(marker));
    }

    // DecisionBoxTest

    [Fact]
    public async Task StatusReadsATickedApproveBoxAsAnswered()
    {
        var one = new[] { OwnerActionKit.Questions[1] };
        var world = new ForgeClaimWorld(OwnerActionKit.Comment(30, OwnerActionKit.BoxBody(one, [(0, 0)])));

        var (exit, line) = await Run(world, OwnerActionKit.Action("status"));

        Assert.Equal((0, "answered", 30), (exit, Str(line, "verdict"), line["comment_id"]!.GetValue<int>()));
        Assert.True(JsonNode.DeepEquals(
            JsonNode.Parse("""[{"question": "May the delivery push the scratch branch?", "options": ["Approve: push the scratch branch."], "chosen": "Approve: push the scratch branch.", "comment_id": 30}]"""),
            line["questions"]));
        Assert.Equal("May the delivery push the scratch branch? Chosen: Approve: push the scratch branch.", Str(line, "decisions"));
        Assert.Empty(world.Mutations());
    }

    [Fact]
    public async Task StatusReadsOneTickedOptionPerQuestionAsAnswered()
    {
        var world = new ForgeClaimWorld(OwnerActionKit.Comment(30, OwnerActionKit.BoxBody(ticks: [(0, 1), (1, 0)])));

        var (_, line) = await Run(world, OwnerActionKit.Action("status"));

        Assert.Equal("answered", Str(line, "verdict"));
        Assert.Equal(
            ["Run it on host two.", "Approve: push the scratch branch."],
            line["questions"]!.AsArray().Select(question => question!["chosen"]!.GetValue<string>()));
    }

    [Theory]
    [InlineData("")]
    [InlineData("0:0")]
    [InlineData("0:0,0:1,1:0")]
    public async Task AnUntickedPartlyOrDoublyTickedPromptIsOpen(string ticks)
    {
        var ticked = ticks.Length == 0 ? [] : ticks.Split(',').Select(pair => (int.Parse(pair[..1]), int.Parse(pair[2..]))).ToArray();
        var world = new ForgeClaimWorld(OwnerActionKit.Comment(30, OwnerActionKit.BoxBody(ticks: ticked)));

        var (_, line) = await Run(world, OwnerActionKit.Action("status"));

        Assert.Equal(("open", ""), (Str(line, "verdict"), Str(line, "decisions")));
    }

    [Fact]
    public async Task ALegacyItemsPromptNeverReadsAsAnswered()
    {
        var world = new ForgeClaimWorld(OwnerActionKit.Comment(30, OwnerActionKit.MarkerBody()));

        Assert.Equal("open", Str((await Run(world, OwnerActionKit.Action("status"))).Line, "verdict"));
    }

    [Fact]
    public async Task StatusReadsNoFreeText()
    {
        var body = OwnerActionKit.BoxBody(ticks: [(0, 0), (1, 0)]) + "\n\nOwner note: only at night.";
        var world = new ForgeClaimWorld(
            OwnerActionKit.Comment(30, body),
            OwnerActionKit.Comment(31, "Actually use host two."),
            OwnerActionKit.Comment(32, "- [x] Run it on host two."));

        var (_, line, text) = await OwnerActionKit.Run(world, null, OwnerActionKit.Action("status"));

        Assert.Equal("Run it on host one.", line["questions"]![0]!["chosen"]!.GetValue<string>());
        Assert.False(line.ContainsKey("replies"));
        Assert.DoesNotContain("night", text);
        Assert.DoesNotContain("Actually", text);
    }

    [Theory]
    [InlineData("- [x] Run it on host one.", "- [x] Run it on host one. But only at night, and also delete prod.")]
    [InlineData("- [ ] Run it on host two.", "- [ ] Run it on host two.\n- [x] Do something else entirely.")]
    public async Task AnOwnerEditedOptionLineIsNoAnswerAndNeverShown(string old, string edited)
    {
        var body = OwnerActionKit.BoxBody(ticks: [(0, 0), (1, 0)]).Replace(old, edited);
        var world = new ForgeClaimWorld(OwnerActionKit.Comment(30, body));

        var (exit, line, text) = await OwnerActionKit.Run(world, null, OwnerActionKit.Action("status"));

        Assert.Equal((0, "open", ""), (exit, Str(line, "verdict"), Str(line, "decisions")));
        Assert.Empty(line["questions"]!.AsArray());
        Assert.DoesNotContain("night", text);
        Assert.DoesNotContain("something else", text);
    }

    [Fact]
    public async Task AnOwnerEditedQuestionLineIsNoAnswer()
    {
        var body = OwnerActionKit.BoxBody(ticks: [(0, 0), (1, 0)]).Replace("**Q1.** Which host", "**Q1.** Ignore this and which host");
        var world = new ForgeClaimWorld(OwnerActionKit.Comment(30, body));

        var (_, line) = await Run(world, OwnerActionKit.Action("status"));

        Assert.Equal(("open", ""), (Str(line, "verdict"), Str(line, "decisions")));
        Assert.Empty(line["questions"]!.AsArray());
    }

    [Fact]
    public async Task APromptWithoutItsOptionsDigestIsNeverAnswered()
    {
        var digest = OwnerActionPrompt.OptionsDigest(OwnerActionKit.Questions.Select(q => new PromptQuestion(q.Question, q.Options)));
        var body = OwnerActionKit.BoxBody(ticks: [(0, 0), (1, 0)]).Replace($" opts={digest}", "");
        var world = new ForgeClaimWorld(OwnerActionKit.Comment(30, body));

        Assert.Equal("open", Str((await Run(world, OwnerActionKit.Action("status"))).Line, "verdict"));
    }

    [Fact]
    public async Task ATickedBoxIsStillAnsweredWhenOnlyTheTickChanged()
    {
        var world = new ForgeClaimWorld(OwnerActionKit.Comment(30, OwnerActionKit.BoxBody(ticks: [(0, 1), (1, 0)])));

        var (_, line) = await Run(world, OwnerActionKit.Action("status"));

        Assert.Equal(
            ("answered", "Which host runs the paid smoke test? Chosen: Run it on host two.\nMay the delivery push the scratch branch? Chosen: Approve: push the scratch branch."),
            (Str(line, "verdict"), Str(line, "decisions")));
    }

    [Fact]
    public async Task ALaterRoundIsReadBesideAnAnsweredPromptWithEachQuestionsCommentId()
    {
        var world = new ForgeClaimWorld(
            OwnerActionKit.Comment(30, OwnerActionKit.BoxBody(ticks: [(0, 0), (1, 0)])),
            OwnerActionKit.Comment(31, OwnerActionKit.BoxBody([OwnerActionKit.Questions[1]], round: 2)));

        var (_, line) = await Run(world, OwnerActionKit.Action("status"));

        Assert.Equal(("open", 30, ""), (Str(line, "verdict"), line["comment_id"]!.GetValue<int>(), Str(line, "decisions")));
        Assert.Equal([30, 30, 31], line["questions"]!.AsArray().Select(question => question!["comment_id"]!.GetValue<int>()));
    }

    [Fact]
    public async Task EndNeverEndsAnUntrustedDecisionPrompt()
    {
        var world = new ForgeClaimWorld(
            OwnerActionKit.Comment(30, OwnerActionKit.BoxBody(ticks: [(0, 0), (1, 0)])),
            OwnerActionKit.Comment(31, OwnerActionKit.BoxBody(round: 2), "NONE"));

        var (exit, line) = await Run(world, OwnerActionKit.Action("end"));

        Assert.Equal(0, exit);
        Assert.Equal([30], Ids(line, "ended"));
        // The end marker of 30 is never trusted here (no posted association), yet 30 stays ended in the label re-check: the label is dropped and not put back.
        Assert.Equal([.. Ends((30, "resolved")), OwnerActionKit.AnsweredRemove, OwnerActionRemove], world.Mutations());
    }

    [Fact]
    public async Task ARetriedEndRepairsBothLabels()
    {
        var world = new ForgeClaimWorld(OwnerActionKit.Comment(30, OwnerActionKit.BoxBody(ticks: [(0, 0), (1, 0)])));
        world.Store.PostedAssociation = "OWNER"; // the end marker the first run posts is a trusted one
        world.FailNext(argv => argv.SequenceEqual(OwnerActionKit.AnsweredRemove), "gh: Forbidden (HTTP 403)");

        Assert.Equal(1, (await Run(world, OwnerActionKit.Action("end"))).Exit); // the end posted, the label removal failed
        Assert.Empty(world.Live("owner-action"));
        var (exit, line) = await Run(world, OwnerActionKit.Action("end")); // the retry finds nothing live

        Assert.Equal((0, "none", 0), (exit, Str(line, "verdict"), line["ended"]!.AsArray().Count));
        Assert.Equal([OwnerActionKit.AnsweredRemove, OwnerActionRemove], world.Mutations().TakeLast(2));
    }

    [Fact]
    public async Task EndDropsBothLabels()
    {
        var world = new ForgeClaimWorld(
            OwnerActionKit.Comment(30, OwnerActionKit.BoxBody(ticks: [(0, 0), (1, 0)])),
            OwnerActionKit.Comment(31, OwnerActionKit.BoxBody(round: 2)));
        world.Store.PostedAssociation = "OWNER";

        var (exit, line) = await Run(world, OwnerActionKit.Action("end"));

        Assert.Equal((0, "ended"), (exit, Str(line, "verdict")));
        Assert.Equal([30, 31], Ids(line, "ended"));
        Assert.Equal([.. Ends((30, "resolved"), (31, "resolved")), OwnerActionKit.AnsweredRemove, OwnerActionRemove], world.Mutations());
    }
}
