using global::System.Globalization;
using global::System.Text;
using Xunit;

namespace AgentTools.Claims.Tests;

/// <summary>The owner-actions cache entry: tests/test_owner_actions.py <c>test_write_entry_round_trips_as_bytes</c>,
/// <c>test_read_entry_rejects_other_shapes</c>, <c>test_a_version_1_entry_reads_as_missing</c> and both <c>test_render</c>.</summary>
[Collection(OwnerActionsWorld.Name)]
public sealed class OwnerActionsCacheTests : IDisposable
{
    private const string Slug = OwnerActionsWorld.Slug;
    private const string Other = OwnerActionsWorld.Other;
    private const double Day = 86400;

    private readonly OwnerActionsWorld world = new();

    public void Dispose() => world.Dispose();

    [Fact]
    public void PathsLieUnderTheStateRoot()
    {
        var stem = $"{world.Home}/.agents/state/owner-actions/octo/widgets";

        Assert.Equal(stem + ".json", OwnerActions.CachePath(Slug));
        Assert.Equal(stem + ".refresh", OwnerActions.ClaimPath(Slug));
        Assert.Equal(stem + ".log", OwnerActions.LogPath(Slug));
    }

    [Fact]
    public void WriteEntryRoundTripsAsBytes()
    {
        OwnerActions.WriteEntry(Slug, 2, null);

        // The bytes json.dumps({...}, sort_keys=True) + "\n" gives, spelled out from Python's documented output.
        Assert.Equal(
            Encoding.UTF8.GetBytes("{\"answered\": 0, \"count\": 2, \"oldest\": null, \"repo\": \"octo/widgets\", \"schema_version\": 2}\n"),
            File.ReadAllBytes(world.Entry()));
        Assert.Equal(new OwnerActionsEntry(Slug, 2, null, 0), OwnerActions.ReadEntry(Slug));

        OwnerActions.WriteEntry(Slug, 3, "2026-11-01T00:00:00Z", 4);

        Assert.Equal(
            "{\"answered\": 4, \"count\": 3, \"oldest\": \"2026-11-01T00:00:00Z\", \"repo\": \"octo/widgets\", \"schema_version\": 2}\n",
            File.ReadAllText(world.Entry()));
        Assert.Equal(new OwnerActionsEntry(Slug, 3, "2026-11-01T00:00:00Z", 4), OwnerActions.ReadEntry(Slug));
    }

    [Theory]
    [InlineData("{")]
    [InlineData("[]")]
    [InlineData("{\"schema_version\": 2, \"repo\": \"octo/gadgets\", \"count\": 1, \"oldest\": null, \"answered\": 0}")]
    [InlineData("{\"schema_version\": 2, \"repo\": \"octo/widgets\", \"count\": true, \"oldest\": null, \"answered\": 0}")]
    [InlineData("{\"schema_version\": 3, \"repo\": \"octo/widgets\", \"count\": 1, \"oldest\": null, \"answered\": 0}")]
    [InlineData("{\"schema_version\": 2, \"repo\": \"octo/widgets\", \"count\": -1, \"oldest\": null, \"answered\": 0}")]
    [InlineData("{\"schema_version\": 2, \"repo\": \"octo/widgets\", \"count\": 1, \"oldest\": null, \"answered\": 0, \"x\": 1}")]
    [InlineData("{\"schema_version\": 2, \"repo\": \"octo/widgets\", \"count\": 1, \"oldest\": \"not a date\", \"answered\": 0}")]
    [InlineData("{\"schema_version\": 2, \"repo\": \"octo/widgets\", \"count\": 1, \"oldest\": \"2026-11-01T00:00:00\", \"answered\": 0}")]
    [InlineData("{\"schema_version\": 2, \"repo\": \"octo/widgets\", \"count\": 1, \"oldest\": null, \"answered\": -1}")]
    [InlineData("{\"schema_version\": 2, \"repo\": \"octo/widgets\", \"count\": 1, \"oldest\": null, \"answered\": true}")]
    [InlineData("{\"schema_version\": 2, \"repo\": \"octo/widgets\", \"count\": 1.0, \"oldest\": null, \"answered\": 0}")]
    [InlineData("{\"schema_version\": 2, \"repo\": \"octo/widgets\", \"count\": 1, \"oldest\": 5, \"answered\": 0}")]
    public void ReadEntryRejectsOtherShapes(string text)
    {
        world.WriteEntryText(text);

        Assert.Null(OwnerActions.ReadEntry(Slug));
    }

    [Fact]
    public void ReadEntryOfAnAbsentFileIsNull()
    {
        Assert.Null(OwnerActions.ReadEntry(Slug));
        Assert.Null(OwnerActions.ReadEntry(Other));
    }

    [Fact]
    public void AVersion1EntryReadsAsMissing()
    {
        world.WriteEntryText("{\"schema_version\": 1, \"repo\": \"octo/widgets\", \"count\": 1, \"oldest\": null}");

        Assert.Null(OwnerActions.ReadEntry(Slug));
    }

    [Theory]
    [InlineData(2, 1, "owner 2, answered 1")]
    [InlineData(0, 3, "answered 3")]
    [InlineData(1, 0, "owner 1")]
    [InlineData(0, 0, "")]
    public void RenderJoinsTheCountAndTheAnsweredCount(int count, int answered, string expected)
    {
        var entry = new OwnerActionsEntry(Slug, count, null, answered);

        Assert.Equal(expected, OwnerActions.Render(entry, 1_800_000_000.0));
    }

    [Fact]
    public void RenderRoundsTheAgeDownAndNeverShowsANegativeOne()
    {
        var now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0;

        Assert.Equal("", OwnerActions.Render(null, now));
        Assert.Equal("", OwnerActions.Render(new OwnerActionsEntry(Slug, 0, null, 0), now));
        Assert.Equal("owner 4 (oldest 0d)", OwnerActions.Render(Counted(Iso(now, Day - 60)), now));
        Assert.Equal("owner 4 (oldest 10d)", OwnerActions.Render(Counted(Iso(now, 10 * Day + 60)), now));
        Assert.Equal("owner 4 (oldest 0d)", OwnerActions.Render(Counted(Iso(now, -3600)), now));
        Assert.Equal("owner 4 (oldest 3d), answered 2", OwnerActions.Render(Counted(Iso(now, 3 * Day + 3600)) with { Answered = 2 }, now));
    }

    [Theory]
    [InlineData("2026-11-01T00:00:00Z", 1_793_491_200.0 + (3 * Day) + 60, "owner 4 (oldest 3d)")]
    [InlineData("2026-11-01T02:00:00+02:00", 1_793_491_200.0 + Day + 1, "owner 4 (oldest 1d)")]
    [InlineData("2026-11-01T00:00:00.5Z", 1_793_491_200.0 + Day - 0.75, "owner 4 (oldest 0d)")]
    public void RenderReadsOffsetsAndFractions(string oldest, double now, string expected)
    {
        Assert.Equal(expected, OwnerActions.Render(new OwnerActionsEntry(Slug, 4, oldest, 0), now));
    }

    private static OwnerActionsEntry Counted(string oldest) => new(Slug, 4, oldest, 0);

    private static string Iso(double now, double secondsAgo) =>
        DateTimeOffset.FromUnixTimeSeconds((long)Math.Floor(now - secondsAgo)).UtcDateTime
            .ToString("yyyy-MM-dd'T'HH:mm:ss'Z'", CultureInfo.InvariantCulture);
}
