using global::System.Numerics;
using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;
using Xunit;
using static AgentTools.Claims.Tests.ForgeClaimWorld;

namespace AgentTools.Claims.Tests;

/// <summary>PostTest, RecommendedTest's post cases and DecisionBoxTest's post, round, supersede and untrusted cases of
/// tests/test_forge_owner_action.py, over the forge-claim world: the gh calls <c>owner-action post</c> makes and the one JSON
/// line it prints. Python's <c>labels=[]</c> store (posted comments carry the OWNER association, so a trusted listing sees
/// them) is <see cref="ForgeMarkersWorld.PostedAssociation"/> here.</summary>
public sealed class OwnerActionPostTests : IDisposable
{
    private static readonly (string Question, string[] Options)[] Questions = OwnerActionKit.Questions;

    private readonly string directory = Directory.CreateTempSubdirectory("owner-action-post-").FullName;
    private int files;

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    public void Dispose() => Directory.Delete(directory, recursive: true);

    private static KeyValuePair<string, string> F(string key, string value) => KeyValuePair.Create(key, value);

    private static JsonObject Comment(int id, string body, string association = "OWNER") =>
        ForgeMarkersWorld.Comment(id, body, association: association);

    private static ForgeClaimWorld Store(params JsonObject[] comments) => new(comments);

    /// <summary>A world whose posted comments carry OWNER, as Python's <c>comment_store(..., labels=[])</c>.</summary>
    private static ForgeClaimWorld TrustedStore(params JsonObject[] comments)
    {
        var world = new ForgeClaimWorld(comments);
        world.Store.PostedAssociation = "OWNER";
        return world;
    }

    private static string MarkerBody(string reason = "decision", params string[] items) => OwnerActionKit.MarkerBody(reason, items);

    private static string BoxBody(
        (string Question, string[] Options)[]? questions = null,
        IReadOnlyCollection<(int, int)>? ticks = null,
        string? clears = null,
        int round = 1,
        string? rec = null,
        bool digest = true) => OwnerActionKit.BoxBody(questions, ticks, round, rec, clears, digest);

    private static string Ended(int of, string reason) => ForgeMarkers.EndBody(of, reason);

    private string File(JsonNode? value) => File(value?.ToJsonString() ?? "null");

    private string File(string text)
    {
        var path = Path.Combine(directory, $"file-{files++}.json");
        global::System.IO.File.WriteAllText(path, text);
        return path;
    }

    private static JsonArray QuestionsJson((string Question, string[] Options)[] questions, string?[]? recommended = null) =>
        new([.. questions.Select((q, at) =>
        {
            var node = new JsonObject { ["question"] = q.Question, ["options"] = new JsonArray([.. q.Options.Select(option => (JsonNode?)option)]) };
            if (recommended?[at] is { } value)
            {
                node["recommended"] = value;
            }

            return (JsonNode?)node;
        })]);

    private static string[] Action(string name, string reason, params string[] extra) =>
        ["owner-action", name, "--repo", Slug, "--issue", Issue.ToString(), "--reason", reason, .. extra];

    // The text of the last line printed, as the command wrote it.
    private string printed = "";

    private async Task<(int Exit, JsonObject Line)> Run(IGh gh, params string[] argv)
    {
        var forge = new Forge(gh, NullLogger<Forge>.Instance);
        var command = new ForgeClaimCommand(new ForgeClaim(forge, new ClaimHost(_ => null, new StubLiveness())), NullLogger<ForgeClaimCommand>.Instance);
        var output = new StringWriter();

        var exit = await command.RunAsync(argv, output, Token);

        var text = output.ToString();
        Assert.Equal(text.Length - 1, text.IndexOf('\n')); // exactly one JSON object, one line
        printed = text;
        return (exit, (JsonObject)JsonNode.Parse(text)!);
    }

    private static string Str(JsonObject line, string key) => line[key]!.GetValue<string>();

    private static int? Id(JsonObject line) => line["comment_id"]?.GetValue<int>();

    private static IReadOnlyList<BigInteger> LiveIds(ForgeClaimWorld world) => [.. world.Live("owner-action").Select(marker => marker.CommentId)];

    private static IReadOnlyList<IReadOnlyList<string>> LabelCalls => [OwnerActionEnsure, OwnerActionAdd];

    private Task<(int Exit, JsonObject Line)> PostItems(ForgeClaimWorld world, string reason = "conflict", params string[] items) =>
        Run(world, Action("post", reason, "--holder", Me, "--items-file", File(new JsonArray([.. (items.Length == 0 ? ["Which flag?"] : items).Select(item => (JsonNode?)item)]))));

    private Task<(int Exit, JsonObject Line)> PostQuestions(ForgeClaimWorld world, JsonNode? value = null, params string[] extra) =>
        Run(world, Action("post", "decision", ["--holder", Me, "--questions-file", File(value ?? QuestionsJson(Questions)), .. extra]));

    // PostTest

    [Fact]
    public async Task APostWritesOneMarkerWithItsItemsAndTheLabel()
    {
        var world = Store();

        var (exit, line) = await PostItems(world, "conflict", "Which flag?", "Which  host?\n now");

        Assert.Equal((0, "posted", 40, Me), (exit, Str(line, "verdict"), Id(line), Str(line, "holder")));
        var body = MarkerBody("conflict", "Which flag?", "Which host? now");
        Assert.StartsWith($"<!-- agent:owner-action v1 issue={Issue} reason=conflict holder={Me} -->\n", body);
        Assert.Equal([Post(body), .. LabelCalls], world.Mutations());
        Assert.Equal(
            """{"action": "post", "command": "owner-action", "comment_id": 40, "holder": "mbp/session-a", "issue": 7, "reason": "conflict", "repo": "octo/widgets", "verdict": "posted"}""" + "\n",
            printed);
    }

    [Fact]
    public async Task APostReAdoptsALiveMarkerOfTheSameReason()
    {
        var world = Store(Comment(30, MarkerBody("conflict")));

        var (exit, line) = await PostItems(world);

        Assert.Equal((0, "already_posted", 30), (exit, Str(line, "verdict"), Id(line)));
        Assert.Equal(LabelCalls, world.Mutations());
    }

    [Fact]
    public async Task APostAfterAnEndedMarkerPostsAgain()
    {
        var world = Store(Comment(30, MarkerBody("conflict")), Comment(31, Ended(30, "resolved")));

        var (exit, line) = await PostItems(world);

        Assert.Equal((0, "posted", 40), (exit, Str(line, "verdict"), Id(line)));
    }

    [Fact]
    public async Task EachReasonHasItsOwnMarker()
    {
        var world = Store(Comment(30, MarkerBody("needs-label")));

        var (exit, line) = await PostItems(world, "conflict", "Merge conflict in a.py");

        Assert.Equal((0, "posted", 40), (exit, Str(line, "verdict"), Id(line)));
        Assert.Equal<BigInteger>([30, 40], LiveIds(world));
    }

    [Fact]
    public async Task BadItemsAreUsageErrorsBeforeAnyGhCall()
    {
        var world = Store();
        var cases = new[]
        {
            File("not json"), File("[]"), File("[\"\"]"), File("[\"  \"]"), File("[1]"), File("{\"a\": \"b\"}"),
            File(new JsonArray([.. Enumerable.Range(0, 21).Select(_ => (JsonNode?)"q")])), Path.Combine(directory, "missing.json"),
        };

        foreach (var path in cases)
        {
            var (exit, line) = await Run(world, Action("post", "conflict", "--holder", Me, "--items-file", path));

            Assert.Equal((2, "error", "usage", "owner-action"), (exit, Str(line, "verdict"), Str(line, "error"), Str(line, "command")));
            Assert.Equal(Me, Str(line, "holder")); // a file refusal keeps the request's keys
        }

        Assert.Empty(world.Calls);
    }

    [Theory]
    [InlineData("conflict", "--items-file", "", "items")]
    [InlineData("decision", "--questions-file", "", "questions")]
    [InlineData("conflict", "--items-file=", null, "items")]
    [InlineData("decision", "--questions-file=", null, "questions")]
    public async Task AnEmptyFilePathIsUsageNamingTheCurrentDirectoryLikePython(string reason, string flag, string? value, string what)
    {
        var world = Store();
        string[] given = value is null ? [flag] : [flag, value];

        var (exit, line) = await Run(world, Action("post", reason, ["--holder", Me, .. given]));

        Assert.Equal((2, "usage", $"{what} file '' is unreadable: [Errno 21] Is a directory: '.'"), (exit, Str(line, "error"), Str(line, "detail")));
        Assert.Empty(world.Calls);
    }

    [Theory]
    [InlineData("conflict", "--items-file")]
    [InlineData("decision", "--questions-file")]
    public async Task ADotDotAfterAMissingDirectoryIsUsageNotTheFileBeside(string reason, string flag)
    {
        var world = Store();
        var beside = File(reason == "conflict" ? "[\"x\"]" : QuestionsJson(Questions).ToJsonString());
        var path = Path.Combine(Path.GetDirectoryName(beside)!, "missing", "..", Path.GetFileName(beside));

        var (exit, line) = await Run(world, Action("post", reason, "--holder", Me, flag, path));

        Assert.Equal((2, "usage"), (exit, Str(line, "error")));
        Assert.EndsWith($"is unreadable: [Errno 2] No such file or directory: '{path}'", Str(line, "detail"));
        Assert.Empty(world.Calls);
    }

    [Theory]
    [InlineData("conflict", "--items-file", "items")]
    [InlineData("decision", "--questions-file", "questions")]
    public async Task AFileThatIsNotUtf8IsUsageNamingTheByteAndPositionLikePython(string reason, string flag, string what)
    {
        var world = Store();
        var path = File("");
        global::System.IO.File.WriteAllBytes(path, [0xFF, (byte)'[']);

        var (exit, line) = await Run(world, Action("post", reason, "--holder", Me, flag, path));

        Assert.Equal(
            (2, "usage", $"{what} file '{path}' is unreadable: 'utf-8' codec can't decode byte 0xff in position 0: invalid start byte"),
            (exit, Str(line, "error"), Str(line, "detail")));
        Assert.Empty(world.Calls);
    }

    [Fact]
    public async Task AQuestionKeyThatIsALoneSurrogateIsTheUnknownKeyUsageError()
    {
        var world = Store();
        var path = File("[{\"question\": \"q\", \"options\": [\"a\"], \"\\ud800\": 1}]");

        var (exit, line) = await Run(world, Action("post", "decision", "--holder", Me, "--questions-file", path));

        Assert.Equal((2, "usage", "a question needs exactly a string `question` and an array of string `options`"), (exit, Str(line, "error"), Str(line, "detail")));
        Assert.Empty(world.Calls);
    }

    // RecommendedTest

    [Fact]
    public async Task APostRecordsTheRecommendedOption()
    {
        var world = Store();

        var (exit, _) = await PostQuestions(world, QuestionsJson(Questions, ["Run it on host two.", null]));

        Assert.Equal(0, exit);
        Assert.Equal([Post(BoxBody(rec: "2.0")), .. LabelCalls], world.Mutations());
    }

    [Theory]
    [InlineData("Run it on host three.")]
    [InlineData("Run it on host two")]
    [InlineData("")]
    public async Task ARecommendationThatMatchesNoOptionIsDroppedAndThePromptStillPosts(string value)
    {
        var world = Store();

        var (exit, line) = await PostQuestions(world, QuestionsJson(Questions, [value, null]));

        Assert.Equal((0, "posted"), (exit, Str(line, "verdict")));
        Assert.Equal(Post(BoxBody()), world.Mutations()[0]);
    }

    [Fact]
    public async Task ARecommendationThatIsNotAStringIsAUsageError()
    {
        var world = Store();
        var questions = QuestionsJson(Questions);
        questions[0]!["recommended"] = 2;

        var (exit, line) = await PostQuestions(world, questions);

        Assert.Equal((2, "usage"), (exit, Str(line, "error")));
        Assert.Empty(world.Calls);
    }

    // DecisionBoxTest

    [Fact]
    public async Task ADecisionPostRendersEachQuestionWithOneBoxPerOptionAndAddsTheLabel()
    {
        var world = Store();

        var (exit, line) = await PostQuestions(world);

        Assert.Equal((0, "posted", 40), (exit, Str(line, "verdict"), Id(line)));
        Assert.Equal([Post(BoxBody()), .. LabelCalls], world.Mutations());
        Assert.Equal(
            """{"action": "post", "command": "owner-action", "comment_id": 40, "holder": "mbp/session-a", "issue": 7, "reason": "decision", "repo": "octo/widgets", "verdict": "posted"}""" + "\n",
            printed);
    }

    [Fact]
    public async Task ClearsIsRecordedOnTheMarker()
    {
        var world = Store();

        await PostQuestions(world, null, "--clears", "agent:human-required");

        Assert.Equal(Post(BoxBody(clears: "agent:human-required")), world.Mutations()[0]);
    }

    [Fact]
    public async Task ADecisionUsageErrorComesBeforeAnyGhCall()
    {
        var world = Store();
        var options9 = new JsonArray([.. Enumerable.Range(0, OwnerActionPrompt.MaxOptions + 1).Select(i => (JsonNode?)i.ToString())]);
        JsonNode[] bad =
        [
            new JsonArray(),
            JsonNode.Parse("""[{"question": "Q?", "options": []}]""")!,
            JsonNode.Parse("""[{"question": "Q?", "options": ["a", "a"]}]""")!,
            JsonNode.Parse("""[{"question": " ", "options": ["a"]}]""")!,
            JsonNode.Parse("""[{"question": "Q?", "options": ["a"], "x": 1}]""")!,
            new JsonArray(new JsonObject { ["question"] = "Q?", ["options"] = options9 }),
            JsonNode.Parse("""["Q?"]""")!,
        ];

        foreach (var value in bad)
        {
            var (exit, line) = await PostQuestions(world, value);

            Assert.Equal((2, "usage"), (exit, Str(line, "error")));
        }

        var questions = File(QuestionsJson(Questions));
        var items = File(new JsonArray("x"));
        string[][] argvs =
        [
            Action("post", "decision", "--holder", Me, "--items-file", File(new JsonArray("Which?"))),
            Action("post", "conflict", "--holder", Me, "--questions-file", questions),
            Action("post", "conflict", "--holder", Me, "--items-file", items, "--clears", "a"),
            Action("post", "decision", "--holder", Me, "--questions-file", questions, "--clears", "a b"),
            Action("post", "decision", "--holder", Me, "--questions-file", questions, "--items-file", items),
            Action("post", "conflict", "--holder", Me, "--questions-file", questions, "--items-file", items),
        ];
        foreach (var argv in argvs)
        {
            Assert.Equal(2, (await Run(world, argv)).Exit);
        }

        Assert.Empty(world.Calls);
    }

    [Fact]
    public async Task AnUnansweredPromptOfOtherQuestionsIsEndedAndANewRoundPosted()
    {
        var world = TrustedStore(Comment(30, BoxBody([Questions[0]])));

        var (exit, line) = await PostQuestions(world, QuestionsJson([Questions[1]]));

        Assert.Equal((0, "posted", 41), (exit, Str(line, "verdict"), Id(line))); // 40 is the end marker
        Assert.Equal(Post(Ended(30, "superseded")), world.Mutations()[0]);
        Assert.Equal(Post(BoxBody([Questions[1]], round: 2)), world.Mutations()[1]);
        Assert.Equal<BigInteger>([41], LiveIds(world));
    }

    [Fact]
    public async Task ALaterRoundIsPostedBesideAnAnsweredPrompt()
    {
        var world = TrustedStore(Comment(30, BoxBody(ticks: [(0, 0), (1, 0)])));

        var (exit, line) = await PostQuestions(world, QuestionsJson([Questions[1]]));

        Assert.Equal((0, "posted", 40), (exit, Str(line, "verdict"), Id(line)));
        Assert.Equal(Post(BoxBody([Questions[1]], round: 2)), world.Mutations()[0]);
        Assert.Equal<BigInteger>([30, 40], LiveIds(world));
    }

    [Fact]
    public async Task ALivePartlyTickedPromptIsReAdopted()
    {
        var world = Store(Comment(30, BoxBody(ticks: [(0, 0)])));

        var (exit, line) = await PostQuestions(world);

        Assert.Equal((0, "already_posted", 30), (exit, Str(line, "verdict"), Id(line)));
        Assert.Equal(LabelCalls, world.Mutations());
    }

    [Fact]
    public async Task ALiveLegacyPromptIsSupersededByANewRound() =>
        await Supersedes(MarkerBody(), 1);

    [Fact]
    public async Task ALivePromptWithoutItsOptionsDigestIsSupersededByANewRound() =>
        await Supersedes(BoxBody(digest: false), 2);

    // A prompt that carries no options digest can never be answered, so re-adopting it would keep the new questions off the
    // forge for good: it is ended and a new round posted.
    private async Task Supersedes(string body, int round)
    {
        var world = TrustedStore(Comment(30, body));

        var (exit, line) = await PostQuestions(world);

        Assert.Equal((0, "posted", 41), (exit, Str(line, "verdict"), Id(line)));
        Assert.Equal(Post(Ended(30, "superseded")), world.Mutations()[0]);
        Assert.Equal(Post(BoxBody(round: round)), world.Mutations()[1]);
        Assert.Equal<BigInteger>([41], LiveIds(world));
    }

    [Fact]
    public async Task UntrustedMarkersNeverSuppressOrRoundAPost()
    {
        var world = Store(
            Comment(30, BoxBody(ticks: [(0, 0), (1, 0)])),
            Comment(31, BoxBody(round: 7), "NONE"), // an untrusted unanswered prompt
            Comment(32, Ended(30, "resolved"), "NONE")); // an untrusted end of the real one

        var (exit, line) = await PostQuestions(world);

        Assert.Equal((0, "posted", 40), (exit, Str(line, "verdict"), Id(line)));
        Assert.Equal(Post(BoxBody(round: 2)), world.Mutations()[0]);
    }

    [Fact]
    public async Task AnUntrustedSameRoundPromptNeverWinsTheContest()
    {
        var world = Store(Comment(31, BoxBody(round: 1), "NONE")); // smaller than the new comment, same round

        var (exit, line) = await PostQuestions(world);

        Assert.Equal((0, "posted", 40), (exit, Str(line, "verdict"), Id(line)));
        Assert.DoesNotContain(world.Mutations(), argv => argv.SequenceEqual(ForgeMarkersWorld.Delete(40)));
    }

    [Fact]
    public async Task TheRoundCountsEndedPromptsToo()
    {
        var world = Store(Comment(30, BoxBody(ticks: [(0, 0), (1, 0)], round: 3)), Comment(31, Ended(30, "resolved")));

        await PostQuestions(world);

        Assert.Equal(Post(BoxBody(round: 4)), world.Mutations()[0]);
    }
}
