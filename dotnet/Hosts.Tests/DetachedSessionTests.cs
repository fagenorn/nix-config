using global::System.Diagnostics;
using Xunit;

namespace AgentTools.Hosts.Tests;

/// <summary>The host entry of a detached child: a refused <c>setsid</c> is a failed start, said on stderr, not a child that runs on in its caller's group.</summary>
[global::System.Runtime.Versioning.UnsupportedOSPlatform("windows")]
public sealed class DetachedSessionTests
{
    [Fact]
    public async Task AProcessThatCannotStartASessionSaysSoAndExits()
    {
        var host = Path.GetFileNameWithoutExtension(Environment.ProcessPath) == "dotnet"
            ? Environment.ProcessPath!
            : Environment.GetEnvironmentVariable("DOTNET_HOST_PATH") ?? "dotnet";
        // With job control on, a background job leads its own process group, and a group leader's own session is refused. Bash
        // enables it with no terminal, where a dash given as /bin/sh (Ubuntu's) does not.
        var info = new ProcessStartInfo("bash", ["-c", "set -m; \"$0\" \"$1\" owner-actions refresh --help </dev/null & wait $!", host, Path.Combine(AppContext.BaseDirectory, "agent-tools.dll")])
        {
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            UseShellExecute = false,
        };
        info.Environment[AgentTools.System.ProcessRunner.DetachedMarker] = "1";
        using var process = Process.Start(info)!;
        try
        {
            var error = process.StandardError.ReadToEndAsync(TestContext.Current.CancellationToken);
            var output = process.StandardOutput.ReadToEndAsync(TestContext.Current.CancellationToken);
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(20));
            await process.WaitForExitAsync(timeout.Token);

            Assert.Contains("detach failed", await error, StringComparison.Ordinal);
            Assert.DoesNotContain("usage", await output, StringComparison.OrdinalIgnoreCase);
            Assert.Equal(1, process.ExitCode); // the shell passes the child's status on
        }
        finally
        {
            if (!process.HasExited)
            {
                // A shell that outlived the wait leaves its child running: both go.
                process.Kill(entireProcessTree: true);
                await process.WaitForExitAsync(CancellationToken.None);
            }
        }
    }
}
