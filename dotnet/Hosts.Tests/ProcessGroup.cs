using global::System.Runtime.InteropServices;

namespace AgentTools.Hosts.Tests;

/// <summary>Reads a process group or session without starting a process: the end-to-end tests run where <c>ps</c> is not on the PATH
/// (the tools directory <c>dotnet test</c> gets, the Linux Nix build sandbox).</summary>
[global::System.Runtime.Versioning.UnsupportedOSPlatform("windows")]
internal static class ProcessGroup
{
    [DllImport("libc", EntryPoint = "getpgid", SetLastError = true)]
    private static extern int GetPgid(int pid);

    [DllImport("libc", EntryPoint = "getsid", SetLastError = true)]
    private static extern int GetSid(int pid);

    /// <summary>The session of <paramref name="pid"/>; <c>0</c> names the calling process. -1 when the process is gone.</summary>
    public static int SessionOf(int pid) => GetSid(pid);

    /// <summary>The group of <paramref name="pid"/>; <c>0</c> names the calling process. -1 when the process is gone.</summary>
    public static int Of(int pid) => GetPgid(pid);
}
