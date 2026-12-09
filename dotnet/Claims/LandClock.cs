using global::System.Diagnostics;
using global::System.Globalization;

namespace AgentTools.Claims;

/// <summary>The production <see cref="ILandClock"/>. Under replay (<c>CLAIMS_PARITY_CLOCK</c> names the start, in seconds) it
/// starts there and a sleep advances it without waiting, as the removed Python launcher claims_parity_clock moves the Python's. Otherwise it is
/// the host's monotonic clock and <see cref="Task.Delay(TimeSpan, CancellationToken)"/>. It is the only place the land lock
/// names a host clock.</summary>
public sealed class LandClock(Func<string, string?> environment) : ILandClock
{
    public const string ClockEnv = "CLAIMS_PARITY_CLOCK";

    private readonly double? replay = environment(ClockEnv) is { Length: > 0 } start ? double.Parse(start, CultureInfo.InvariantCulture) : null;

    private double advanced;

    public double Now => replay is { } start ? start + advanced : Stopwatch.GetTimestamp() / (double)Stopwatch.Frequency;

    public Task SleepAsync(TimeSpan delay, CancellationToken cancellationToken)
    {
        if (replay is null)
        {
            return Task.Delay(delay, cancellationToken);
        }

        cancellationToken.ThrowIfCancellationRequested();
        advanced += Math.Max(0, delay.TotalSeconds);
        return Task.CompletedTask;
    }
}
