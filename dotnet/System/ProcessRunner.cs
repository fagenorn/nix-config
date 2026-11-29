using global::System.ComponentModel;
using global::System.Diagnostics;
using global::System.Text;
using Microsoft.Extensions.Logging;

namespace AgentTools.System;

/// <summary>
/// The only place in the solution that starts a process. The child inherits this process's
/// environment minus the names in <c>unset</c>, takes its arguments without a shell, and has
/// stdin closed at once.
/// </summary>
public sealed class ProcessRunner(ILogger<ProcessRunner> logger)
{
    public async Task<ProcessResult> RunAsync(
        string program,
        IReadOnlyList<string> arguments,
        IReadOnlyCollection<string> unset,
        TimeSpan timeout,
        CancellationToken cancellationToken)
    {
        var info = new ProcessStartInfo(program)
        {
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8,
            UseShellExecute = false,
        };
        foreach (var argument in arguments)
        {
            info.ArgumentList.Add(argument);
        }

        foreach (var name in unset)
        {
            info.Environment.Remove(name);
        }

        using var process = new Process { StartInfo = info };
        try
        {
            process.Start();
        }
        catch (Exception error) when (error is Win32Exception or InvalidOperationException)
        {
            logger.LogWarning(error, "{Program} did not start", program);
            throw new ProcessNotStarted(error.Message);
        }

        process.StandardInput.Close();
        var stdout = process.StandardOutput.ReadToEndAsync(CancellationToken.None);
        var stderr = process.StandardError.ReadToEndAsync(CancellationToken.None);

        using var linked = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
        linked.CancelAfter(timeout);
        try
        {
            await Task.WhenAll(process.WaitForExitAsync(CancellationToken.None), stdout, stderr).WaitAsync(linked.Token);
        }
        catch (OperationCanceledException)
        {
            await KillAndReap(process, stdout, stderr);
            if (cancellationToken.IsCancellationRequested)
            {
                throw;
            }

            logger.LogWarning("{Program} timed out after {Timeout}", program, timeout);
            return new ProcessResult(-1, await stdout, await stderr, true);
        }

        return new ProcessResult(process.ExitCode, await stdout, await stderr, false);
    }

    private static async Task KillAndReap(Process process, Task<string> stdout, Task<string> stderr)
    {
        try
        {
            process.Kill(entireProcessTree: true);
        }
        catch (InvalidOperationException)
        {
            // The process had already exited.
        }

        await process.WaitForExitAsync(CancellationToken.None);
        await Task.WhenAll(stdout, stderr);
    }
}
