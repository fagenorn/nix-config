using global::System.Runtime.InteropServices;

namespace AgentTools.System;

/// <summary>A detached child's own session: the host entry of a process started by <see cref="ProcessRunner.StartDetached"/>.</summary>
public static class Session
{
    [DllImport("libc", EntryPoint = "setsid")]
    private static extern int SetSid();

    /// <summary>
    /// When <see cref="ProcessRunner.DetachedMarker"/> is set, makes this process the leader of a session of its own,
    /// so a hang-up on the caller's terminal or its process group never reaches it, and clears the marker so nothing
    /// this process starts repeats it. Returns whether the marker was set. Run first, before anything touches the console.
    /// </summary>
    public static bool DetachWhenMarked()
    {
        if (OperatingSystem.IsWindows() || Environment.GetEnvironmentVariable(ProcessRunner.DetachedMarker) is null)
        {
            return false;
        }

        Environment.SetEnvironmentVariable(ProcessRunner.DetachedMarker, null);
        _ = SetSid();
        return true;
    }
}
