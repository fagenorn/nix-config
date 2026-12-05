using global::System.Runtime.InteropServices;

namespace AgentTools.System;

/// <summary>A detached child's own session: the host entry of a process started by <see cref="ProcessRunner.StartDetached"/>.</summary>
public static class Session
{
    [DllImport("libc", EntryPoint = "setsid", SetLastError = true)]
    private static extern int SetSid();

    /// <summary>
    /// When <see cref="ProcessRunner.DetachedMarker"/> is set, makes this process the leader of a session of its own,
    /// so a hang-up on the caller's terminal or its process group never reaches it, and clears the marker so nothing
    /// this process starts repeats it. Returns whether the marker was set. Run first, before anything touches the console.
    /// </summary>
    /// <exception cref="IOException">The session could not be started: the child would run on in its caller's process group.</exception>
    public static bool DetachWhenMarked()
    {
        if (OperatingSystem.IsWindows() || Environment.GetEnvironmentVariable(ProcessRunner.DetachedMarker) is null)
        {
            return false;
        }

        Environment.SetEnvironmentVariable(ProcessRunner.DetachedMarker, null);
        if (SetSid() == -1)
        {
            throw new IOException($"the session could not be started: errno {Marshal.GetLastPInvokeError()}");
        }

        return true;
    }
}
