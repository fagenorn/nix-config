using global::System.Buffers;
using global::System.Text;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;

namespace AgentTools.Claims;

/// <summary>Runs a program with no repository selector in its environment, so a git command reads the repository its working
/// directory or <c>-C</c> names and never one this process's own environment points at. Its output is read as bytes: what is
/// UTF-8 decodes as text and every byte that is not becomes the lone surrogate U+DC00 plus the byte (Python's
/// <c>surrogateescape</c>), so two different file names never read as one.</summary>
public static class RepositoryProgram
{
    private static readonly string[] RepositoryEnvironment =
    [
        "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_PREFIX", "GIT_IMPLICIT_WORK_TREE",
    ];

    private static readonly TimeSpan CommandTimeout = TimeSpan.FromSeconds(30);

    /// <summary>Runs <paramref name="program"/> with the arguments; its standard output when it exits 0 within thirty seconds, else null.</summary>
    public static string? Run(string program, IReadOnlyList<string> arguments)
    {
        try
        {
            // Latin-1 maps each byte to one char, so the bytes arrive exactly.
            var result = new ProcessRunner(NullLogger<ProcessRunner>.Instance)
                .RunAsync(program, arguments, RepositoryEnvironment, CommandTimeout, CancellationToken.None, Encoding.Latin1)
                .GetAwaiter()
                .GetResult();
            return result.ExitCode == 0 && !result.TimedOut ? Decode(Encoding.Latin1.GetBytes(result.Stdout)) : null;
        }
        catch (ProcessNotStarted)
        {
            return null;
        }
    }

    /// <summary>Whether <paramref name="text"/> holds a byte <see cref="Run"/> could not read as UTF-8, so it cannot be passed back
    /// to a program as the bytes it came from.</summary>
    public static bool HasEscapedBytes(string text)
    {
        for (var i = 0; i < text.Length; i++)
        {
            if (char.IsLowSurrogate(text[i]) && (i == 0 || !char.IsHighSurrogate(text[i - 1])))
            {
                return true;
            }
        }

        return false;
    }

    private static string Decode(ReadOnlySpan<byte> bytes)
    {
        var text = new StringBuilder(bytes.Length);
        while (!bytes.IsEmpty)
        {
            var status = Rune.DecodeFromUtf8(bytes, out var rune, out var consumed);
            if (status == OperationStatus.Done)
            {
                text.Append(rune.ToString());
            }
            else
            {
                foreach (var invalid in bytes[..consumed])
                {
                    text.Append((char)(0xDC00 + invalid));
                }
            }

            bytes = bytes[consumed..];
        }

        return text.ToString();
    }
}
