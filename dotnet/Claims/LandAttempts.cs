namespace AgentTools.Claims;

/// <summary>What earlier tries of one retried <c>acquire</c> may have written. <see cref="Unsure"/> is true once a try sent a
/// create or a swap that was not refused and then raised, so its effect is unknown: a later try that finds the lock at its sha
/// cannot tell its own write from a lock already held, and answers <c>acquired</c>, which the programs recheck before they
/// merge, never <c>already_held</c>. Lives for one invocation.</summary>
public sealed class LandAttempts
{
    /// <summary>The running try has sent a write not yet known to be refused.</summary>
    public bool Wrote { get; set; }

    public bool Unsure { get; private set; }

    /// <summary>The running try raised: a write it sent may have taken effect.</summary>
    public void Failed()
    {
        Unsure = Unsure || Wrote;
        Wrote = false;
    }
}
