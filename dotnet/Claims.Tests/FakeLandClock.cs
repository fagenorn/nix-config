namespace AgentTools.Claims.Tests;

/// <summary>The land lock's clock in a test: the Python <c>FakeClock</c> of the removed Python test_forge_land_lock, with the jump of
/// <c>ReadingClock</c> of the removed Python test_forge_land_deadline. It starts at 1000 s, a sleep moves it forward without waiting and
/// is recorded, <c>onSleep</c> runs after each sleep with the seconds elapsed since the start, and the reading numbered
/// <c>jumpAt</c> (from 1) finds the clock <c>late</c> seconds past <c>bound</c> and runs <c>onJump</c>.</summary>
internal sealed class FakeLandClock(Action<double>? onSleep = null, int? jumpAt = null, Action? onJump = null, double late = 5, double bound = 3000) : ILandClock
{
    public const double Start = 1000;

    private double now = Start;

    /// <summary>How many times <see cref="Now"/> was read.</summary>
    public int Reads { get; private set; }

    /// <summary>For every sleep, how many times <see cref="Now"/> had been read when it was asked (the Python <c>before_sleep</c>).</summary>
    public List<int> ReadsBeforeSleep { get; } = [];

    /// <summary>Every sleep asked of the clock, in order.</summary>
    public List<TimeSpan> Slept { get; } = [];

    public double Now
    {
        get
        {
            Reads++;
            if (Reads == jumpAt)
            {
                now = Start + bound + late;
                onJump?.Invoke();
            }

            return now;
        }
    }

    public Task SleepAsync(TimeSpan delay, CancellationToken cancellationToken)
    {
        cancellationToken.ThrowIfCancellationRequested();
        ArgumentOutOfRangeException.ThrowIfLessThan(delay, TimeSpan.Zero);
        ReadsBeforeSleep.Add(Reads);
        Slept.Add(delay);
        now += delay.TotalSeconds;
        onSleep?.Invoke(now - Start);
        return Task.CompletedTask;
    }
}
