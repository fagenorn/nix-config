using global::System.Buffers;
using global::System.Text;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;

namespace AgentTools.Claims;

/// <summary>Runs a program with every git repository selector cleared from its environment, so a hook's or a worktree's
/// <c>GIT_DIR</c> cannot point a read-only git command at another repository.</summary>
public static class RepositoryProgram
{
    private static readonly string[] RepositoryEnvironment =
    [
        "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_PREFIX", "GIT_IMPLICIT_WORK_TREE",
    ];

    private static readonly TimeSpan CommandTimeout = TimeSpan.FromSeconds(30);

    private static readonly UTF8Encoding Strict = new(false, throwOnInvalidBytes: true);

    /// <summary>Runs <paramref name="program"/> with the arguments, no repository selector in its environment; its standard
    /// output when it exits 0 within thirty seconds, else null. The output is read as Python's <c>os.fsdecode</c> does: each
    /// byte that is not UTF-8 becomes the lone surrogate U+DC80 to U+DCFF of its value, so a path of raw bytes is not
    /// collapsed into replacement characters. A process argument is UTF-8, so one holding such a surrogate cannot be
    /// passed unchanged and nothing runs (null).</summary>
    public static string? Run(string program, IReadOnlyList<string> arguments)
    {
        if (arguments.Any(argument => !Passable(argument)))
        {
            return null;
        }

        try
        {
            var result = new ProcessRunner(NullLogger<ProcessRunner>.Instance)
                .RunAsync(program, arguments, RepositoryEnvironment, CommandTimeout, CancellationToken.None, Encoding.Latin1)
                .GetAwaiter()
                .GetResult();
            return result.ExitCode == 0 && !result.TimedOut ? Fsdecode(Encoding.Latin1.GetBytes(result.Stdout)) : null;
        }
        catch (ProcessNotStarted)
        {
            return null;
        }
    }

    private static bool Passable(string argument)
    {
        try
        {
            Strict.GetByteCount(argument);
            return true;
        }
        catch (EncoderFallbackException)
        {
            return false;
        }
    }

    private static string Fsdecode(ReadOnlySpan<byte> bytes)
    {
        var text = new StringBuilder(bytes.Length);
        while (bytes.Length > 0)
        {
            var status = Rune.DecodeFromUtf8(bytes, out var rune, out var used);
            if (status == OperationStatus.Done)
            {
                text.Append(rune.ToString());
            }
            else
            {
                foreach (var raw in bytes[..used])
                {
                    text.Append((char)(0xDC00 + raw));
                }
            }

            bytes = bytes[used..];
        }

        return text.ToString();
    }
}
