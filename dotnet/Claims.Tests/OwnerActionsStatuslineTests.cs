using global::System.Diagnostics;
using global::System.Globalization;
using global::System.Text;
using global::System.Text.Json;
using AgentTools.ProjectContract;
using AgentTools.System;
using Microsoft.Win32.SafeHandles;
using Xunit;
using static AgentTools.Claims.Tests.OwnerActionsWorld;

namespace AgentTools.Claims.Tests;

/// <summary>The owner-actions <c>statusline</c> verb as tests/test_owner_actions.py <c>StatuslineTest</c> runs it through
/// <c>main</c>: a two-repository fleet with a fixture cache (<see cref="Slug"/> has 2 items, oldest 3 days 1 hour;
/// <see cref="Other"/> has 0), and a third checkout with an entry that is not registered. The start of the detached
/// refresh goes through <see cref="IRefreshStarter"/>, here a recording fake in place of Python's <c>Popen</c> mock.</summary>
[Collection(OwnerActionsWorld.Name)]
public sealed class OwnerActionsStatuslineTests : IDisposable
{
    private const string Stranger = "octo/stranger";
    private const double Day = 86400;
    private const string Printed = "owner 2 (oldest 3d)\n";

    private static readonly CancellationToken Token = TestContext.Current.CancellationToken;

    // The one instant every time of a test comes from, fixed when the test starts. Its fraction is 0.6 ms, the worst case for a
    // time rounded to the millisecond: rounded to the nearest it is later than the instant, truncated it is not.
    private readonly double instant = Math.Floor(WallClock()) + 0.0006;

    private readonly OwnerActionsWorld world = new();
    private readonly RecordingStarter starter = new();
    private readonly string widgets;
    private readonly string gadgets;
    private readonly string stranger;

    private string err = "";

    public OwnerActionsStatuslineTests()
    {
        widgets = Checkout(Path.Combine(world.Root, "widgets"), Slug);
        gadgets = Checkout(Path.Combine(world.Root, "gadgets"), Other);
        stranger = Checkout(Path.Combine(world.Root, "stranger"), Stranger);
        Register(widgets, gadgets);
        OwnerActions.WriteEntry(Slug, 2, Iso((3 * Day) + 3600));
        OwnerActions.WriteEntry(Other, 0, null);
        OwnerActions.WriteEntry(Stranger, 5, Iso(9 * Day));
    }

    public void Dispose() => world.Dispose();

    /// <summary>The statusline's stdout for <paramref name="payload"/> (a string is sent as written, anything else as JSON); its stderr in <see cref="err"/>.</summary>
    private async Task<string> Line(object payload, int code = 0)
    {
        var text = payload as string ?? JsonSerializer.Serialize(payload);
        var output = new StringWriter();
        var error = new StringWriter();

        var exit = await new OwnerActionsCommand(world.Forge, starter, new StringReader(text)).RunAsync(["statusline"], output, error, Token);

        Assert.Equal(code, exit);
        Assert.Empty(world.Gh.Calls);
        err = error.ToString();
        return output.ToString();
    }

    private string Iso(double secondsAgo) =>
        DateTimeOffset.FromUnixTimeSeconds((long)Math.Floor(Now() - secondsAgo)).UtcDateTime.ToString("yyyy-MM-dd'T'HH:mm:ss'Z'", CultureInfo.InvariantCulture);

    private static double WallClock() => (DateTime.UtcNow - DateTime.UnixEpoch).TotalSeconds;

    private double Now() => instant;

    private void Age(string path, double seconds) => File.SetLastWriteTimeUtc(path, DateTime.UnixEpoch.AddSeconds(Now() - seconds));

    /// <summary>Records a refresh attempt <paramref name="secondsAgo"/> in the claim file, as the claim would: truncated to the
    /// millisecond, so never later than the clock that took it.</summary>
    private void Attempted(string slug, double secondsAgo) => Recorded(slug, Math.Floor((Now() - secondsAgo) * 1000) / 1000);

    private static void Recorded(string slug, double at)
    {
        var path = OwnerActions.ClaimPath(slug);
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        FileBytes.Write(path, at.ToString("F3", CultureInfo.InvariantCulture) + "\n");
    }

    private static bool ClaimFree(string slug)
    {
        try
        {
            using var _ = File.OpenHandle(OwnerActions.ClaimPath(slug), FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
            return true;
        }
        catch (IOException)
        {
            return false;
        }
    }

    private sealed record Start(IReadOnlyList<string> Arguments, string Log, bool ClaimHeld);

    private sealed class RecordingStarter : IRefreshStarter
    {
        private readonly List<Start> starts = [];

        public void Clear()
        {
            lock (starts)
            {
                starts.Clear();
            }
        }

        public Action? Meanwhile { get; set; }

        public Exception? Fails { get; set; }

        public IReadOnlyList<Start> Starts
        {
            get
            {
                lock (starts)
                {
                    return [.. starts];
                }
            }
        }

        public void Start(IReadOnlyList<string> arguments, string log, SafeFileHandle claim)
        {
            lock (starts)
            {
                starts.Add(new Start([.. arguments], log, claim is { IsInvalid: false, IsClosed: false }));
            }

            Meanwhile?.Invoke();
            if (Fails is not null)
            {
                throw Fails;
            }
        }
    }

    [Fact]
    public async Task PrintsCountAndAgeForTheCwdRepoOnly()
    {
        Directory.CreateDirectory(Path.Combine(widgets, "src"));

        Assert.Equal(Printed, await Line(new { cwd = Path.Combine(widgets, "src") }));
        Assert.Equal(Printed, await Line(new { workspace = new { current_dir = widgets } }));
        Assert.Equal("", err);
        Assert.Empty(starter.Starts);
    }

    [Fact]
    public async Task PrintsAnsweredApartFromNeedsYou()
    {
        OwnerActions.WriteEntry(Slug, 2, Iso((3 * Day) + 3600), 1);
        Assert.Equal("owner 2 (oldest 3d), answered 1\n", await Line(new { cwd = widgets }));

        OwnerActions.WriteEntry(Slug, 0, null, 2);
        Assert.Equal("answered 2\n", await Line(new { cwd = widgets }));
    }

    [Fact]
    public async Task CountWithoutALabelTime()
    {
        OwnerActions.WriteEntry(Slug, 1, null);

        Assert.Equal("owner 1\n", await Line(new { cwd = widgets }));
    }

    [Fact]
    public async Task BlankForZeroNonFleetNonGitAndBadInput()
    {
        var plain = Directory.CreateDirectory(Path.Combine(world.Root, "plain")).FullName;
        foreach (var payload in new object[] { new { cwd = gadgets }, new { cwd = stranger }, new { cwd = plain }, "not json", "[]", new { cwd = 7 }, new { } })
        {
            Assert.Equal("", await Line(payload));
            Assert.Equal("", err);
        }

        Assert.Empty(starter.Starts);
    }

    [Fact]
    public async Task ACorruptRegistryIsBlankAndReported()
    {
        File.WriteAllText(AgentPlatform.RegistryPath(), "{");

        Assert.Equal("", await Line(new { cwd = widgets }, code: 1));
        Assert.Contains("PlatformRefusal", err);
        Assert.Empty(starter.Starts);
    }

    [Fact]
    public async Task AnUnexpectedFailureIsBlankAndReported()
    {
        Age(OwnerActions.CachePath(Slug), 16 * 60);
        starter.Fails = new InvalidOperationException("boom");

        Assert.Equal("", await Line(new { cwd = widgets }, code: 1));
        Assert.Contains("InvalidOperationException: boom", err);
    }

    [Fact]
    public async Task AFreshEntryStartsNothing()
    {
        Age(OwnerActions.CachePath(Slug), 14 * 60);

        await Line(new { cwd = widgets });

        Assert.Empty(starter.Starts);
    }

    [Fact]
    public async Task StaleEntrySpawnsOneDetachedRefreshAndPrintsFast()
    {
        // A first stale call of the other repository warms the code paths, as the Python's first call has its imports done.
        File.Delete(OwnerActions.CachePath(Other));
        await Line(new { cwd = gadgets });
        starter.Clear();
        Age(OwnerActions.CachePath(Slug), 16 * 60);

        var watch = Stopwatch.StartNew();
        var printed = await Line(new { cwd = widgets });
        watch.Stop();

        Assert.Equal(Printed, printed);
        Assert.True(watch.Elapsed < TimeSpan.FromSeconds(0.1), $"the call took {watch.Elapsed}");
        var start = Assert.Single(starter.Starts);
        Assert.Equal(["refresh", "--repo", Slug], start.Arguments);
        Assert.Equal(OwnerActions.LogPath(Slug), start.Log);
        Assert.True(start.ClaimHeld, "the starter is handed the claim's open descriptor");
        Assert.Equal($"{world.Home}/.agents/state/owner-actions/octo/widgets.log", start.Log);
        Assert.True(ClaimFree(Slug), "the parent must release its claim");
    }

    [Fact]
    public async Task AFailedAttemptSpacesRetries()
    {
        Age(OwnerActions.CachePath(Slug), 16 * 60);
        await Line(new { cwd = widgets });
        Assert.Single(starter.Starts);

        // The fake child refreshed nothing: the entry is still stale and the claim is free.
        for (var i = 0; i < 3; i++)
        {
            Assert.Equal(Printed, await Line(new { cwd = widgets }));
        }

        Assert.Single(starter.Starts);
        Attempted(Slug, 120 + 1);
        await Line(new { cwd = widgets });
        Assert.Equal(2, starter.Starts.Count);
    }

    [Fact]
    public async Task AHeldClaimBlocksTheStart()
    {
        Age(OwnerActions.CachePath(Slug), 16 * 60);
        Attempted(Slug, 10 * 60);
        using (new FileStream(OwnerActions.ClaimPath(Slug), FileMode.Open, FileAccess.ReadWrite, FileShare.None))
        {
            Assert.Equal(Printed, await Line(new { cwd = widgets }));
            Assert.Equal("", err);
            Assert.Empty(starter.Starts);
        }

        await Line(new { cwd = widgets });
        Assert.Single(starter.Starts);
    }

    [Fact]
    public async Task GarbageOrFutureAttemptTimesExpire()
    {
        Age(OwnerActions.CachePath(Slug), 16 * 60);
        Directory.CreateDirectory(Path.GetDirectoryName(OwnerActions.ClaimPath(Slug))!);
        File.WriteAllText(OwnerActions.ClaimPath(Slug), "not a time\n");
        await Line(new { cwd = widgets });

        Attempted(Slug, -3600);
        await Line(new { cwd = widgets });

        Assert.Equal(2, starter.Starts.Count);
    }

    [Fact]
    public async Task EightConcurrentCallsStartOnce()
    {
        Age(OwnerActions.CachePath(Slug), 16 * 60);
        using var rivalsReturned = new ManualResetEventSlim();
        var returned = 0;
        // The winner's start holds the claim until seven calls have returned, which only rivals can do while it is held.
        starter.Meanwhile = () => Assert.True(rivalsReturned.Wait(TimeSpan.FromSeconds(10), Token), "the other calls did not return while the first start held the claim");
        var payload = JsonSerializer.Serialize(new { cwd = widgets });
        var reported = new StringWriter();
        var gate = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);

        var calls = Enumerable.Range(0, 8).Select(_ => Task.Run(
            async () =>
            {
                await gate.Task;
                var line = await OwnerActions.StatuslineAsync(payload, starter, TextWriter.Synchronized(reported), cancellationToken: Token);
                if (Interlocked.Increment(ref returned) == 7)
                {
                    rivalsReturned.Set();
                }

                return line;
            },
            Token)).ToList();
        gate.SetResult();
        var printed = await Task.WhenAll(calls).WaitAsync(TimeSpan.FromSeconds(20), Token);

        Assert.Equal("", reported.ToString());
        Assert.Equal(Enumerable.Repeat(Printed, 8), printed);
        Assert.Single(starter.Starts);
    }

    [Fact]
    public async Task ACallThatSampledItsClockBeforeAnAttemptWasRecordedStartsNothing()
    {
        // The rival's clock was read before the winner recorded its attempt, then the rival got the claim the winner had released
        // while its child had not yet taken it: the recorded time must not look like a future one that has expired.
        Age(OwnerActions.CachePath(Slug), 16 * 60);
        Attempted(Slug, 0);
        var reads = 0;

        var printed = await OwnerActions.StatuslineAsync(
            JsonSerializer.Serialize(new { cwd = widgets }),
            starter,
            TextWriter.Null,
            () => reads++ == 0 ? Now() - 5 : Now(),
            Token);

        Assert.Equal(Printed, printed);
        Assert.Empty(starter.Starts);
    }

    [Fact]
    public async Task AnAttemptRecordedRoundedUpPastTheClockThatTookItReadsAsTheFutureAndExpires()
    {
        // The fault the test above must not have: the instant's 0.6 ms rounded to the nearest millisecond is later than the instant.
        Age(OwnerActions.CachePath(Slug), 16 * 60);
        Recorded(Slug, Math.Round(Now() * 1000) / 1000);
        var reads = 0;

        await OwnerActions.StatuslineAsync(
            JsonSerializer.Serialize(new { cwd = widgets }),
            starter,
            TextWriter.Null,
            () => reads++ == 0 ? Now() - 5 : Now(),
            Token);

        Assert.Single(starter.Starts);
    }

    [Fact]
    public async Task TheRecordedAttemptTimeIsNeverLaterThanTheClockThatTookIt()
    {
        // Rounded to the millisecond, 0.0006 would be written as .001, a time later than the call itself, which a call
        // arriving within that millisecond reads as an attempt from the future that has expired.
        Age(OwnerActions.CachePath(Slug), 16 * 60);
        var taken = Math.Floor(Now()) + 0.0006;

        await OwnerActions.StatuslineAsync(JsonSerializer.Serialize(new { cwd = widgets }), starter, TextWriter.Null, () => taken, Token);

        var recorded = double.Parse(Encoding.UTF8.GetString(FileBytes.Read(OwnerActions.ClaimPath(Slug))), CultureInfo.InvariantCulture);
        Assert.True(recorded <= taken, $"{recorded} is later than {taken}");
    }

    [Fact]
    public async Task AMissingEntryOfAFleetRepoStartsAndPrintsNothing()
    {
        File.Delete(OwnerActions.CachePath(Other));

        Assert.Equal("", await Line(new { cwd = gadgets }));

        var start = Assert.Single(starter.Starts);
        Assert.Equal(["refresh", "--repo", Other], start.Arguments);
    }

    [Fact]
    public async Task ASpawnFailureStillPrintsAndIsReported()
    {
        Age(OwnerActions.CachePath(Slug), 16 * 60);
        starter.Fails = new ProcessNotStarted("exec format error");

        Assert.Equal(Printed, await Line(new { cwd = widgets }));

        Assert.Equal($"owner-actions: refresh spawn for {Slug} failed: exec format error\n", err);
        Assert.True(ClaimFree(Slug));
    }

    /// <summary>A writer that keeps the token of each line it was asked to write.</summary>
    private sealed class TokenRecordingWriter : StringWriter
    {
        public List<CancellationToken> Tokens { get; } = [];

        public override Task WriteLineAsync(ReadOnlyMemory<char> buffer, CancellationToken cancellationToken = default)
        {
            Tokens.Add(cancellationToken);
            return base.WriteLineAsync(buffer, cancellationToken);
        }
    }

    [Fact]
    public async Task ASpawnFailureIsReportedUnderTheCallersToken()
    {
        Age(OwnerActions.CachePath(Slug), 16 * 60);
        starter.Fails = new ProcessNotStarted("exec format error");
        using var source = CancellationTokenSource.CreateLinkedTokenSource(Token);
        var error = new TokenRecordingWriter();

        await OwnerActions.StatuslineAsync(JsonSerializer.Serialize(new { cwd = widgets }), starter, error, cancellationToken: source.Token);

        Assert.Equal([source.Token], error.Tokens);
    }

    [Fact]
    public async Task AClaimFailureIsReportedUnderTheCallersToken()
    {
        Age(OwnerActions.CachePath(Slug), 16 * 60);
        Directory.CreateDirectory(OwnerActions.ClaimPath(Slug));
        using var source = CancellationTokenSource.CreateLinkedTokenSource(Token);
        var error = new TokenRecordingWriter();

        await OwnerActions.StatuslineAsync(JsonSerializer.Serialize(new { cwd = widgets }), starter, error, cancellationToken: source.Token);

        Assert.Equal([source.Token], error.Tokens);
    }

    [Fact]
    public async Task AnUnreadableFreshEntryCountsAsMissing()
    {
        world.WriteEntryText("{");

        Assert.Equal("", await Line(new { cwd = widgets }));

        Assert.Single(starter.Starts);
    }

    [Fact]
    public async Task AMalformedCachedTimestampCountsAsMissingAndSchedulesARefresh()
    {
        foreach (var (oldest, round) in new[] { "not a date", "2026-11-01T00:00:00" }.Select((oldest, i) => (oldest, i)))
        {
            Attempted(Slug, 600);
            world.WriteEntryText($"{{\"answered\": 0, \"count\": 2, \"oldest\": \"{oldest}\", \"repo\": \"{Slug}\", \"schema_version\": 2}}\n");

            Assert.Equal("", await Line(new { cwd = widgets }));
            Assert.Equal("", err);
            Assert.Equal(round + 1, starter.Starts.Count);
        }
    }

    [Fact]
    public async Task AClaimFailureStillPrintsAndIsReported()
    {
        Age(OwnerActions.CachePath(Slug), 16 * 60);
        Directory.CreateDirectory(OwnerActions.ClaimPath(Slug)); // a directory where the claim file goes: it cannot be opened

        Assert.Equal(Printed, await Line(new { cwd = widgets }));

        Assert.StartsWith($"owner-actions: refresh claim for {Slug} failed: ", err);
        Assert.Single(err.TrimEnd('\n').Split('\n'));
        Assert.Empty(starter.Starts);
    }

    [Fact]
    public async Task ARefreshStartedByAStatuslineHoldsTheDescriptorItInheritedUntilItEnds()
    {
        Attempted(Slug, 5);
        var claim = OwnerActions.ClaimPath(Slug);
        var recorded = File.ReadAllBytes(claim);
        world.Respond(Search(), Answer([Node(["owner-action"])]));
        var inherited = File.OpenHandle(claim, FileMode.Open, FileAccess.ReadWrite, FileShare.None);
        // The refresh owns the descriptor from here, as a child owns one it inherited: the handle object must not close it again.
        var descriptor = (int)inherited.DangerousGetHandle();
        inherited.SetHandleAsInvalid();
        Environment.SetEnvironmentVariable(OwnerActions.ClaimVariable, descriptor.ToString(CultureInfo.InvariantCulture));
        try
        {
            Assert.False(ClaimFree(Slug), "the descriptor holds the lock before the refresh");

            var refresh = new OwnerActionsCommand(world.Forge, starter, TextReader.Null)
                .RunAsync(["refresh", "--repo", Slug], new StringWriter(), new StringWriter(), Token);

            Assert.Equal(0, await refresh.WaitAsync(TimeSpan.FromSeconds(10), Token));
        }
        finally
        {
            Environment.SetEnvironmentVariable(OwnerActions.ClaimVariable, null);
        }

        Assert.Equal([Search()], world.Gh.Calls);
        Assert.Equal(recorded, File.ReadAllBytes(claim));
        Assert.True(ClaimFree(Slug), "the refresh releases the claim when it exits");
    }
}
