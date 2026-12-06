using global::System.ComponentModel;
using global::System.Diagnostics;
using global::System.Runtime.InteropServices;
using global::System.Text;
using Microsoft.Win32.SafeHandles;
using Microsoft.Extensions.Logging;

namespace AgentTools.System;

/// <summary>The only place in the solution that starts a process: no shell, stdin closed, the environment inherited
/// minus <c>unset</c>. A run ends within its timeout plus <c>drainGrace</c>: after a kill the process is reaped, then
/// its output pipes get <c>drainGrace</c> to reach end of file, since a surviving descendant holding a pipe would
/// hold the run; output not yet read then is dropped. It also offers the one detached self-start,
/// <see cref="StartDetached"/>, which starts the tool's own executable and never waits for it. The runner owns no path
/// and keeps no state.</summary>
/// <param name="logger">Where a failed start is logged.</param>
/// <param name="drainGrace">How long a killed run's output pipes get to reach end of file.</param>
/// <param name="self">The command that starts the tool itself, the program first and its fixed arguments after; null
/// for this process's own executable, and under the <c>dotnet</c> muxer that executable plus the entry assembly.</param>
public sealed class ProcessRunner(ILogger<ProcessRunner> logger, TimeSpan? drainGrace = null, IReadOnlyList<string>? self = null)
{
    /// <summary>The environment variable a detached child finds set: its host entry then starts a session of its own.</summary>
    public const string DetachedMarker = "AGENT_TOOLS_DETACHED";

    private const int ExecutePermission = 1; // X_OK

    private static readonly TimeSpan DefaultDrainGrace = TimeSpan.FromSeconds(5);

    private readonly TimeSpan grace = drainGrace ?? DefaultDrainGrace;

    public async Task<ProcessResult> RunAsync(
        string program,
        IReadOnlyList<string> arguments,
        IReadOnlyCollection<string> unset,
        TimeSpan timeout,
        CancellationToken cancellationToken,
        Encoding? outputEncoding = null)
    {
        var info = new ProcessStartInfo(program)
        {
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardOutputEncoding = outputEncoding ?? Encoding.UTF8,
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

    /// <summary>
    /// Starts the tool itself with <paramref name="arguments"/> and returns without waiting for it. The child runs in
    /// <c>/</c> with stdin from <c>/dev/null</c> and its stdout and stderr in <paramref name="log"/>, which is opened
    /// truncating, so the file holds only this child's output. Its environment is this one plus
    /// <paramref name="environment"/> and <see cref="DetachedMarker"/>. A short <c>exec</c> wrapper opens those files,
    /// because a started process cannot be given a file for its streams; the child it execs is the tool itself. The wrapper
    /// ignores a hang-up before it execs, and the disposition outlives the exec, so the child is safe from its caller's
    /// process group until its host entry has made it a session of its own (<see cref="Session"/>). The log is created or
    /// truncated here first and the tool's file is looked for and tested for execute permission, so a failure of any of
    /// those is this method's, not the wrapper's.
    /// <para>
    /// An <paramref name="inherited"/> descriptor is handed to the child as a copy that shares its open file description, and
    /// the copy's number is set in the child's environment under the pair's variable. A lock on that description (the claim
    /// of a refresh) is then held by the parent and the child at once, with no instant between the parent's release and the
    /// child's start in which no process holds it, and it ends when the last of them closes it. The child inherits it
    /// until it exits; the runner's own copy is closed as soon as the start returns. A started child consumes the handle: its descriptor is closed
    /// without unlocking it and the handle is invalid afterwards; a start that failed leaves it as it was.
    /// </para>
    /// <para>
    /// It answers the child's pid. The wrapper <c>exec</c>s the tool, so that pid is the tool's own.
    /// </para>
    /// </summary>
    /// <exception cref="ProcessNotStarted">The tool is missing or is not executable, or the start failed.</exception>
    /// <exception cref="IOException">The log could not be written, or the descriptor could not be copied.</exception>
    /// <exception cref="UnauthorizedAccessException">The log could not be written.</exception>
    public int StartDetached(
        IReadOnlyList<string> arguments,
        string log,
        IReadOnlyDictionary<string, string> environment,
        (string Variable, SafeFileHandle Handle)? inherited = null)
    {
        var command = self ?? SelfCommand();
        if (!Executable(command[0]))
        {
            logger.LogWarning("{Program} was not found or not executable to start detached", command[0]);
            throw new ProcessNotStarted($"{command[0]}: not found or not executable");
        }

        var logPath = Path.GetFullPath(log);
        using (new FileStream(logPath, FileMode.Create, FileAccess.Write, FileShare.ReadWrite))
        {
        }

        var info = new ProcessStartInfo("/bin/sh")
        {
            WorkingDirectory = "/",
            UseShellExecute = false,
        };
        // $0 is a label, $1 the log, the rest the command: the log is opened once, truncating, before the exec.
        foreach (var argument in (string[])["-c", "trap '' HUP; log=$1; shift; exec \"$@\" </dev/null >\"$log\" 2>&1", "detached", Path.GetFullPath(log), .. command, .. arguments])
        {
            info.ArgumentList.Add(argument);
        }

        foreach (var (name, value) in environment)
        {
            info.Environment[name] = value;
        }

        info.Environment[DetachedMarker] = "1";
        var copy = -1;
        try
        {
            if (inherited is { } keep)
            {
                copy = Dup(checked((int)keep.Handle.DangerousGetHandle()));
                if (copy == -1)
                {
                    throw new IOException($"the descriptor could not be copied: errno {Marshal.GetLastPInvokeError()}");
                }

                info.Environment[keep.Variable] = copy.ToString(global::System.Globalization.CultureInfo.InvariantCulture);
            }

            using var process = Process.Start(info) ?? throw new ProcessNotStarted("the detached start returned no process");
            var pid = process.Id;
            if (inherited is { } given)
            {
                // Handed over: a SafeFileHandle's own release would unlock the description the child now shares.
                _ = Close(checked((int)given.Handle.DangerousGetHandle()));
                given.Handle.SetHandleAsInvalid();
            }

            return pid;
        }
        catch (Exception error) when (error is Win32Exception or InvalidOperationException)
        {
            logger.LogWarning(error, "{Program} did not start detached", command[0]);
            throw new ProcessNotStarted(error.Message);
        }
        finally
        {
            if (copy >= 0)
            {
                _ = Close(copy);
            }
        }
    }

    [DllImport("libc", EntryPoint = "dup", SetLastError = true)]
    private static extern int Dup(int descriptor);

    [DllImport("libc", EntryPoint = "close")]
    private static extern int Close(int descriptor);

    [DllImport("libc", EntryPoint = "access", SetLastError = true)]
    private static extern int Access([MarshalAs(UnmanagedType.LPUTF8Str)] string path, int mode);

    /// <summary>Whether <paramref name="program"/> is a file the caller may execute: as written when it has a directory part, else
    /// the first on the PATH that is.</summary>
    private static bool Executable(string program) =>
        (program.Contains('/')
            ? [program]
            : (Environment.GetEnvironmentVariable("PATH") ?? "")
                .Split(Path.PathSeparator, StringSplitOptions.RemoveEmptyEntries)
                .Select(folder => Path.Combine(folder, program)))
        .Any(path => File.Exists(path) && Access(path, ExecutePermission) == 0);

    /// <summary>This executable, and the entry assembly after it when the <c>dotnet</c> muxer hosts it.</summary>
    private static string[] SelfCommand()
    {
        var path = Environment.ProcessPath ?? throw new ProcessNotStarted("the executable of this process is unknown");
        if (!string.Equals(Path.GetFileNameWithoutExtension(path), "dotnet", StringComparison.Ordinal))
        {
            return [path];
        }

        var entry = global::System.Reflection.Assembly.GetEntryAssembly()?.Location;
        return string.IsNullOrEmpty(entry) ? throw new ProcessNotStarted("the entry assembly is unknown") : [path, entry];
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
