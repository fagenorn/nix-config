using global::System.Diagnostics;
using Xunit;

namespace AgentTools.Claims.Tests;

/// <summary>The land lock's clock under the parity harness's contract (tests/claims_parity.py module docstring, the removed Python launcher claims_parity_clock):
/// <c>CLAIMS_PARITY_CLOCK</c> is where it starts, in seconds, and a sleep advances it without waiting.</summary>
public sealed class LandClockTests
{
    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private static LandClock Replay(string start) => new(name => name == "CLAIMS_PARITY_CLOCK" ? start : null);

    [Fact]
    public async Task AReplayClockStartsAtTheParityClockAndSleepsWithoutWaiting()
    {
        var clock = Replay("1000");
        Assert.Equal(1000, clock.Now);

        var watch = Stopwatch.StartNew();
        await clock.SleepAsync(TimeSpan.FromSeconds(120), Token);

        Assert.Equal(1120, clock.Now);
        Assert.True(watch.Elapsed < TimeSpan.FromSeconds(1), $"the sleep took {watch.Elapsed}");
    }

    [Fact]
    public async Task AReplayClockNeverMovesBackOnANegativeSleep()
    {
        var clock = Replay("1000");

        await clock.SleepAsync(TimeSpan.FromSeconds(-5), Token);

        Assert.Equal(1000, clock.Now);
    }

    [Fact]
    public async Task WithoutTheParityClockTheClockIsTheHostsAndASleepWaits()
    {
        var clock = new LandClock(_ => null);
        var before = clock.Now;

        await clock.SleepAsync(TimeSpan.FromMilliseconds(60), Token);

        Assert.True(clock.Now - before >= 0.05, "a host clock sleep must take its time");
    }
}
