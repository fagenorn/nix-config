using AgentTools.System;
using global::System.Numerics;
using global::System.Text.Json;
using System.Text.RegularExpressions;
using AgentTools.Claims;
using Xunit;

namespace AgentTools.Claims.Tests;

/// <summary>The cases of tests/fixtures/owner-action-prompts.json, the file tests/test_forge_owner_action.py reads too.</summary>
public sealed class OwnerActionPromptFixtureTests
{
    [Fact]
    public void EveryFixtureCaseHolds()
    {
        var fixture = Fixture();
        var ids = new List<string>();
        var failures = new List<string>();

        Assert.Equal(
            fixture.GetProperty("sentences").EnumerateObject().ToDictionary(pair => pair.Name, pair => pair.Value.GetString()!),
            OwnerActionPrompt.Sentences);
        Assert.Equal(fixture.GetProperty("trusted").EnumerateArray().Select(item => item.GetString()!), OwnerActionPrompt.Trusted);

        foreach (var (section, check) in new (string, Action<JsonElement>)[]
        {
            ("render", CheckRender), ("digest", CheckDigest), ("read", CheckRead), ("verify", CheckVerify),
            ("recommended", CheckRecommended), ("tick", CheckTick), ("round", CheckRound),
        })
        {
            Assert.NotEmpty(fixture.GetProperty(section).EnumerateArray());
            foreach (var found in fixture.GetProperty(section).EnumerateArray())
            {
                var id = found.GetProperty("id").GetString()!;
                ids.Add(id);
                try
                {
                    check(found);
                }
#pragma warning disable CA1031 // Every failure of a fixture case, whatever its type, is recorded under its id so one run names all failing cases.
                catch (Exception error)
#pragma warning restore CA1031
                {
                    failures.Add($"{id}: {error.Message}");
                }
            }
        }

        Assert.Equal(ids.Count, ids.Distinct().Count());
        Assert.Empty(failures);
    }

    private static JsonElement Fixture()
    {
        var root = AppContext.BaseDirectory;
        while (!global::System.IO.File.Exists(Path.Combine(root, "AgentTools.slnx")))
        {
            root = Path.GetDirectoryName(root.TrimEnd(Path.DirectorySeparatorChar))
                ?? throw new DirectoryNotFoundException("no AgentTools.slnx above " + AppContext.BaseDirectory);
        }

        var path = Path.GetFullPath(Path.Combine(root, "..", "tests", "fixtures", "owner-action-prompts.json"));
        return JsonDocument.Parse(FileBytes.Read(path)).RootElement.Clone();
    }

    private static List<PromptQuestion> Asked(JsonElement array) =>
        [.. array.EnumerateArray().Select(item => new PromptQuestion(
            item.GetProperty("question").GetString()!,
            [.. item.GetProperty("options").EnumerateArray().Select(option => option.GetString()!)],
            item.TryGetProperty("recommended", out var recommended) ? recommended.GetString() : null))];

    private static Marker MarkerOf(JsonElement fields, string body, string kind = "owner-action") =>
        new(1, kind, [.. fields.EnumerateObject().Select(pair => KeyValuePair.Create(pair.Name, pair.Value.GetString()!))],
            body, new DateTimeOffset(2026, 11, 6, 0, 0, 0, TimeSpan.Zero));

    private static string Shape(string question, IEnumerable<string> options, string? chosen) =>
        JsonSerializer.Serialize(new object?[] { question, options.ToArray(), chosen });

    private static List<string> Read(JsonElement array) =>
        [.. array.EnumerateArray().Select(item => Shape(
            item.GetProperty("question").GetString()!,
            item.GetProperty("options").EnumerateArray().Select(option => option.GetString()!),
            item.GetProperty("chosen").GetString()))];

    private static List<string> Read(IEnumerable<PromptQuestion> questions) =>
        [.. questions.Select(question => Shape(question.Question, question.Options, question.Chosen))];

    private static void CheckRender(JsonElement found) =>
        Assert.Equal(found.GetProperty("text").GetString(), OwnerActionPrompt.RenderQuestions(Asked(found.GetProperty("questions"))));

    private static void CheckDigest(JsonElement found) =>
        Assert.Equal(found.GetProperty("digest").GetString(), OwnerActionPrompt.OptionsDigest(Asked(found.GetProperty("questions"))));

    private static void CheckRead(JsonElement found) =>
        Assert.Equal(Read(found.GetProperty("questions")), Read(OwnerActionPrompt.ReadQuestions(found.GetProperty("body").GetString()!)));

    private static void CheckVerify(JsonElement found)
    {
        var marker = MarkerOf(found.GetProperty("fields"), found.GetProperty("body").GetString()!,
            found.TryGetProperty("kind", out var kind) ? kind.GetString()! : "owner-action");

        Assert.Equal(Read(found.GetProperty("verified")), Read(OwnerActionPrompt.VerifiedQuestions(marker)));
        Assert.Equal(found.GetProperty("answered").GetBoolean(), OwnerActionPrompt.Answered(marker));
    }

    private static void CheckRecommended(JsonElement found) =>
        Assert.Equal(
            found.GetProperty("recommended").EnumerateArray().Select(item => item.GetString()).ToList(),
            OwnerActionPrompt.Recommended(MarkerOf(found.GetProperty("fields"), found.GetProperty("body").GetString()!)));

    private static void CheckTick(JsonElement found)
    {
        var refused = found.TryGetProperty("refused", out var flag) && flag.GetBoolean();
        var body = found.GetProperty("body").GetString()!;

        // A choice that is no integer (a boolean, a float, a string, null) has no int to hand over: TickBody takes ints, so no
        // .NET input reaches it and nothing here runs. These cases are Python-only, and a case that is not named is an error.
        var choices = new List<int>();
        foreach (var choice in found.GetProperty("choices").EnumerateArray())
        {
            if (choice.ValueKind != JsonValueKind.Number || !Regex.IsMatch(choice.GetRawText(), "^-?[0-9]+$"))
            {
                Assert.True(refused);
                Assert.Contains(found.GetProperty("id").GetString(), PythonOnlyChoices);
                return;
            }

            choices.Add(choice.GetInt32());
        }

        if (refused)
        {
            Assert.Throws<ArgumentException>(() => OwnerActionPrompt.TickBody(body, choices));
            return;
        }

        Assert.Equal(found.GetProperty("ticked").GetString(), OwnerActionPrompt.TickBody(body, choices));
    }

    private static readonly string[] PythonOnlyChoices =
    [
        "tick-refuses-a-boolean-choice", "tick-refuses-a-float-choice", "tick-refuses-a-string-choice", "tick-refuses-a-null-choice",
    ];

    private static void CheckRound(JsonElement found) =>
        Assert.Equal(
            (BigInteger)found.GetProperty("next").GetInt32(),
            OwnerActionPrompt.NextRound(found.GetProperty("markers").EnumerateArray().Select(fields => MarkerOf(fields, "")).ToList()));
}
