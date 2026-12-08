using global::System.Runtime.InteropServices;

namespace AgentTools.Hosts;

/// <summary>What the host does when it is asked to stop.</summary>
public static class Termination
{
    /// <summary>
    /// Cancels the run and keeps the signal's default action off, so the host unwinds, reaps its child and
    /// exits 130 instead of the runtime ending the process at once with 143.
    /// </summary>
    public static void Handle(PosixSignalContext context, CancellationTokenSource source)
    {
        context.Cancel = true;
        source.Cancel();
    }
}
