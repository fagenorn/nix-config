using global::System.Numerics;
using global::System.Text.Json;
using AgentTools.Claims;
using Xunit;

namespace AgentTools.Claims.Tests;

/// <summary>The pure tests of tests/test_forge_markers.py (GrammarTest, BodyMarkerTest, TrustedAuthorTest, NoHostClockTest), one for one.</summary>
public sealed class ForgeMarkersGrammarTests
{
    private const string T0 = "2026-11-06T10:00:00Z";

    private static readonly KeyValuePair<string, string> Issue = KeyValuePair.Create("issue", "7");

    private static KeyValuePair<string, string>[] Pairs(params string[] flat) =>
        [.. Enumerable.Range(0, flat.Length / 2).Select(i => KeyValuePair.Create(flat[2 * i], flat[(2 * i) + 1]))];

    private static JsonElement Comment(int id, string? body, string updatedAt = T0) =>
        JsonSerializer.SerializeToElement(new Dictionary<string, object?> { ["id"] = id, ["body"] = body, ["updated_at"] = updatedAt });

    private static string ClaimBody(string holder, params string[] extra) =>
        ForgeMarkers.Render("claim", [Issue, KeyValuePair.Create("holder", holder), .. Pairs(extra)], $"Claimed by {holder}.");

    [Fact]
    public void RenderThenParseRoundTrips()
    {
        var body = ForgeMarkers.Render("claim", Pairs("issue", "7", "holder", "mbp/session-a"), "Claimed.", "- [ ] x");
        Assert.Equal("<!-- agent:claim v1 issue=7 holder=mbp/session-a -->\nClaimed.\n- [ ] x", body);

        var marker = ForgeMarkers.Parse(Comment(5, body))!;

        Assert.Equal((new BigInteger(5), "claim"), (marker.CommentId, marker.Kind));
        Assert.Equal(Pairs("issue", "7", "holder", "mbp/session-a"), marker.Fields);
        Assert.Equal(new DateTimeOffset(2026, 11, 6, 10, 0, 0, TimeSpan.Zero), marker.UpdatedAt);
    }

    [Theory]
    [InlineData("plain text")]
    [InlineData("<!-- agent:claim v2 issue=7 -->\nx")]
    [InlineData("<!-- agent:claim v1 issue=7 issue=8 -->\nx")]
    [InlineData("<!-- agent:Claim v1 -->\nx")]
    [InlineData("x\n<!-- agent:claim v1 issue=7 -->")]
    [InlineData(null)]
    public void NonMarkersParseToNull(string? body) => Assert.Null(ForgeMarkers.Parse(Comment(1, body)));

    [Fact]
    public void RenderRefusesBadValues()
    {
        (string Kind, KeyValuePair<string, string>[] Fields, string Sentence)[] bad =
        [
            ("claim", Pairs("holder", "a b"), "x"),
            ("claim", Pairs("Bad", "1"), "x"),
            ("claim", Pairs("k", "v-->"), "x"),
            ("claim", [], "two\nlines"),
            ("claim", [], ""),
            ("Claim", [], "x"),
        ];

        foreach (var (kind, fields, sentence) in bad)
        {
            Assert.Throws<ArgumentException>(() => ForgeMarkers.Render(kind, fields, sentence));
        }
    }

    [Fact]
    public void EveryRenderingPathRefusesARepeatedKey()
    {
        var marker = ForgeMarkers.Parse(Comment(1, ClaimBody("mbp/s")))!;

        Assert.Throws<ArgumentException>(() => ForgeMarkers.Render("claim", Pairs("issue", "7", "issue", "8"), "x"));
        Assert.Throws<ArgumentException>(() => ForgeMarkers.Rewritten(marker, Pairs("issue", "7", "issue", "8")));
    }

    [Fact]
    public void WithFieldsKeepsOrderAndAppends()
    {
        var marker = ForgeMarkers.Parse(Comment(1, ClaimBody("mbp/s") + "\nrest"))!;

        Assert.Equal(
            "<!-- agent:claim v1 issue=7 holder=m5/t renewed=1 -->\nClaimed by mbp/s.\nrest",
            ForgeMarkers.WithFields(marker, Pairs("holder", "m5/t", "renewed", "1")));
    }

    [Fact]
    public void EndMarkersAndReleasedFieldsEndClaims()
    {
        Assert.Equal("<!-- agent:end v1 of=1 reason=done -->\nEnds marker comment 1 (done).", ForgeMarkers.EndBody(1, "done"));
        List<Marker> markers =
        [
            .. new (int, string)[]
            {
                (1, ClaimBody("b/y")), (2, ClaimBody("c/z")), (3, ClaimBody("a/x")),
                (4, ForgeMarkers.EndBody(1, "done")), (5, ClaimBody("d/w", "released", "done")),
            }.Select(item => ForgeMarkers.Parse(Comment(item.Item1, item.Item2))!),
        ];
        var match = new[] { Issue };

        Assert.Equal(new HashSet<BigInteger> { 1 }, ForgeMarkers.Ended(markers));
        Assert.Equal([false, true, true, false, false], markers.Select(marker => ForgeMarkers.IsLive(marker, markers)));
        Assert.Equal([2, 3], ForgeMarkers.Contest(markers, "claim", match).Select(marker => (int)marker.CommentId));
        Assert.Empty(ForgeMarkers.Contest(markers, "claim", Pairs("issue", "8")));
    }

    [Fact]
    public void ABodyMarkerIsAWholeLineOfItsKind()
    {
        const string body = "intro\n<!-- agent:cleanup-fix v1 rule=PY7 -->\r\n"
            + "see <!-- agent:cleanup-fix v1 rule=PY6 --> here\n<!-- agent:cleanup v1 rule=B17 -->\n";

        Assert.Equal([Pairs("rule", "PY7")], ForgeMarkers.BodyMarkers(body, "cleanup-fix"));
        Assert.Equal([Pairs("rule", "B17")], ForgeMarkers.BodyMarkers(body, "cleanup"));
    }

    [Fact]
    public void ARepeatedKeyOrAnotherVersionIsNoBodyMarker()
    {
        Assert.Empty(ForgeMarkers.BodyMarkers("<!-- agent:cleanup v1 rule=A rule=B -->", "cleanup"));
        Assert.Empty(ForgeMarkers.BodyMarkers("<!-- agent:cleanup v2 rule=A -->", "cleanup"));
    }

    [Fact]
    public void ALoginOrAnAssociationIsTrusted()
    {
        string[] logins = ["github-actions[bot]"];
        var bot = JsonDocument.Parse("""{"user": {"login": "github-actions[bot]"}, "author_association": "NONE"}""").RootElement;
        var stranger = JsonDocument.Parse("""{"user": {"login": "mallory"}, "author_association": "NONE"}""").RootElement;
        var owner = JsonDocument.Parse("""{"user": null, "author_association": "OWNER"}""").RootElement;

        Assert.True(ForgeMarkers.TrustedAuthor(bot, logins, []));
        Assert.False(ForgeMarkers.TrustedAuthor(stranger, logins, ["OWNER"]));
        Assert.True(ForgeMarkers.TrustedAuthor(owner, logins, ["OWNER", "MEMBER"]));
    }

    [Fact]
    public void TheMarkerSourceReadsNoHostClock()
    {
        var root = AppContext.BaseDirectory;
        while (!global::System.IO.File.Exists(Path.Combine(root, "AgentTools.slnx")))
        {
            root = Path.GetDirectoryName(root.TrimEnd(Path.DirectorySeparatorChar))
                ?? throw new DirectoryNotFoundException("no AgentTools.slnx above " + AppContext.BaseDirectory);
        }

        var files = Directory.GetFiles(Path.Combine(root, "Claims"), "*.cs").Where(path => Path.GetFileName(path).StartsWith("ForgeMarkers", StringComparison.Ordinal)
            || Path.GetFileName(path) is "Marker.cs" or "WriteResult.cs").ToList();
        Assert.Contains(files, path => path.EndsWith("ForgeMarkers.cs", StringComparison.Ordinal));
        foreach (var path in files)
        {
            var source = global::System.IO.File.ReadAllText(path);
            foreach (var spelling in new[] { "DateTime.Now", "DateTime.UtcNow", "DateTime.Today", "DateTimeOffset.Now", "DateTimeOffset.UtcNow", "TimeProvider", "Stopwatch", "TickCount" })
            {
                Assert.DoesNotContain(spelling, source, StringComparison.Ordinal);
            }
        }
    }
}
