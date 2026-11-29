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
/// <remarks>
/// A run ends within its timeout plus <c>drainGrace</c>: after a kill the process is reaped, then its output
/// pipes get <c>drainGrace</c> to reach end of file, because a descendant that outlives it and keeps a pipe open
/// would otherwise hold the run for as long as it lives. Output not yet read at that point is dropped.
/// </remarks>
public sealed class ProcessRunner(ILogger<ProcessRunner> logger, TimeSpan? drainGrace = null)
{
    private static readonly TimeSpan DefaultDrainGrace = TimeSpan.FromSeconds(5);

    private readonly TimeSpan grace = drainGrace ?? DefaultDrainGrace;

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
        cancellationToken.ThrowIfCancellationRequested(); // a run cancelled while its input was prepared starts nothing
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
            return new ProcessResult(-1, await Finished(stdout), await Finished(stderr), true);
        }

        return new ProcessResult(process.ExitCode, await stdout, await stderr, false);
    }

    private static async Task<string> Finished(Task<string> read) => read.IsCompletedSuccessfully ? await read : "";

    private async Task KillAndReap(Process process, Task<string> stdout, Task<string> stderr)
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
        try
        {
            await Task.WhenAll(stdout, stderr).WaitAsync(grace);
        }
        catch (TimeoutException)
        {
            logger.LogWarning("a process's output pipes stayed open {Grace} after it was reaped", grace);
            Observe(stdout);
            Observe(stderr);
        }
    }

    // The abandoned read ends with an error when the process object is disposed; nothing waits on it.
    private static void Observe(Task read) =>
        _ = read.ContinueWith(static task => _ = task.Exception, TaskContinuationOptions.OnlyOnFaulted);
}
