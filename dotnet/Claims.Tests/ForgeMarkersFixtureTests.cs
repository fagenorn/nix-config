using global::System.Globalization;
using global::System.Numerics;
using global::System.Text.Json;
using AgentTools.Claims;
using AgentTools.System;
using Xunit;

namespace AgentTools.Claims.Tests;

/// <summary>The cases of tests/fixtures/forge-markers-grammar.json, the file the Python case reads too.</summary>
public sealed class ForgeMarkersFixtureTests
{
    private const string Listed = "2026-11-06T10:00:00Z";

    [Fact]
    public void EveryFixtureCaseHolds()
    {
        var fixture = Fixture();
        var ids = new List<string>();
        var failures = new List<string>();

        foreach (var (section, check) in new (string, Action<JsonElement>)[]
        {
            ("render", CheckRender), ("parse", CheckParse), ("body_markers", CheckBodyMarkers), ("liveness", CheckLiveness),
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

        var path = Path.GetFullPath(Path.Combine(root, "..", "tests", "fixtures", "forge-markers-grammar.json"));
        return JsonDocument.Parse(FileBytes.Read(path)).RootElement.Clone();
    }

    private static List<KeyValuePair<string, string>> Pairs(JsonElement array) =>
        [.. array.EnumerateArray().Select(pair => KeyValuePair.Create(pair[0].GetString()!, pair[1].GetString()!))];

    private static void CheckRender(JsonElement found)
    {
        var fields = Pairs(found.GetProperty("fields"));
        var kind = found.GetProperty("kind").GetString()!;
        var sentence = found.GetProperty("sentence").GetString()!;
        var extra = found.GetProperty("extra").GetString()!;

        if (found.TryGetProperty("refused", out var refused) && refused.GetBoolean())
        {
            Assert.Throws<ArgumentException>(() => ForgeMarkers.Render(kind, fields, sentence, extra));
            return;
        }

        Assert.Equal(found.GetProperty("body").GetString(), ForgeMarkers.Render(kind, fields, sentence, extra));
    }

    private static void CheckParse(JsonElement found)
    {
        var comment = JsonDocument.Parse(
            $"{{\"id\":{found.GetProperty("comment_id").GetString()},\"body\":{found.GetProperty("body").GetRawText()},\"updated_at\":{found.GetProperty("updated_at").GetRawText()}}}")
            .RootElement;
        var expect = found.GetProperty("expect");

        if (expect.ValueKind == JsonValueKind.Object && expect.TryGetProperty("refused", out var code))
        {
            Assert.Equal(code.GetString(), Assert.Throws<ForgeError>(() => ForgeMarkers.Parse(comment)).Code);
            return;
        }

        var marker = ForgeMarkers.Parse(comment);
        if (expect.ValueKind == JsonValueKind.Null)
        {
            Assert.Null(marker);
            return;
        }

        Assert.NotNull(marker);
        Assert.Equal(BigInteger.Parse(found.GetProperty("comment_id").GetString()!, CultureInfo.InvariantCulture), marker.CommentId);
        Assert.Equal(expect.GetProperty("kind").GetString(), marker.Kind);
        Assert.Equal(Pairs(expect.GetProperty("fields")), marker.Fields);
        Assert.Equal(found.GetProperty("body").GetString(), marker.Body);
        Assert.Equal(DateTimeOffset.Parse(expect.GetProperty("updated_at").GetString()!, CultureInfo.InvariantCulture), marker.UpdatedAt);
        Assert.Equal(TimeSpan.Zero, marker.UpdatedAt.Offset);
    }

    private static void CheckBodyMarkers(JsonElement found)
    {
        var expected = found.GetProperty("expect").EnumerateArray().Select(Pairs).ToList();
        var actual = ForgeMarkers.BodyMarkers(found.GetProperty("body").GetString()!, found.GetProperty("kind").GetString()!);

        Assert.Equal(expected.Count, actual.Count);
        for (var i = 0; i < expected.Count; i++)
        {
            Assert.Equal(expected[i], actual[i]);
        }
    }

    private static void CheckLiveness(JsonElement found)
    {
        var markers = found.GetProperty("listing").EnumerateArray()
            .Select(item => ForgeMarkers.Parse(JsonDocument.Parse(
                $"{{\"id\":{item.GetProperty("id").GetRawText()},\"body\":{item.GetProperty("body").GetRawText()},\"updated_at\":\"{Listed}\"}}").RootElement))
            .ToList();
        Assert.DoesNotContain(null, markers);
        var all = markers.Select(marker => marker!).ToList();

        Assert.Equal(
            found.GetProperty("ended").EnumerateArray().Select(id => id.GetInt32()).ToList(),
            ForgeMarkers.Ended(all).Select(id => (int)id).Order().ToList());
        Assert.Equal(
            found.GetProperty("live").EnumerateArray().Select(flag => flag.GetBoolean()).ToList(),
            all.Select(marker => ForgeMarkers.IsLive(marker, all)).ToList());

        var contest = found.GetProperty("contest");
        Assert.Equal(
            contest.GetProperty("winners").EnumerateArray().Select(id => id.GetInt32()).ToList(),
            ForgeMarkers.Contest(all, contest.GetProperty("kind").GetString()!, Pairs(contest.GetProperty("match"))).Select(marker => (int)marker.CommentId).ToList());
    }
}
