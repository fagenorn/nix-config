namespace AgentTools.Claims;

/// <summary>The one clock the land lock reads its time and takes its pauses through: a monotonic reading in seconds and a sleep.
/// A wait's bound, polls and the read-back pause all go through it, so a replay or a test moves time without waiting.</summary>
public interface ILandClock
{
    /// <summary>A monotonic reading, in seconds (the Python's <c>forge_land_lock.monotonic</c>).</summary>
    double Now { get; }

    /// <summary>Pauses for <paramref name="delay"/> (the Python's <c>forge_land_lock.sleep</c>).</summary>
    Task SleepAsync(TimeSpan delay, CancellationToken cancellationToken);
}
