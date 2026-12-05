using global::System.Globalization;
using global::System.Text;

namespace AgentTools.Claims;

/// <summary>The claim on one repository's refresh (python <c>claim_refresh</c>, P7): an exclusive lock on <c>&lt;name&gt;.refresh</c>
/// through a <c>FileShare.None</c> open, which .NET maps to a non-blocking <c>flock(LOCK_EX)</c> and so sees the Python's
/// claim. The file's text is the last attempt's time. Only the next claimant rewrites it; it is never deleted.</summary>
internal sealed class OwnerActionsClaim : IDisposable
{
    private const int Attempts = 64;

    // A lock another descriptor holds fails the open with the raw errno EAGAIN (EWOULDBLOCK) as the exception's HResult.
    private static readonly int WouldBlock = OperatingSystem.IsLinux() ? 11 : 35;

    private readonly FileStream stream;

    private OwnerActionsClaim(FileStream stream) => this.stream = stream;

    /// <summary>The claim when the caller should start a refresh, with the time <paramref name="clock"/> gives, read once the
    /// lock is held, recorded as the attempt (read before the lock, a time could precede an attempt a rival recorded meanwhile
    /// and so look like one from the future); null when another holds the lock or the recorded attempt is less than <see cref="OwnerActions.RetryAfter"/> old.
    /// Any other failure to open or write the claim propagates.</summary>
    public static OwnerActionsClaim? TryTake(string path, Func<double> clock)
    {
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        var stream = Open(path);
        if (stream is null)
        {
            return null;
        }

        try
        {
            var now = clock();
            var last = LastAttempt(stream);
            if (last is { } at && 0 <= now - at && now - at < OwnerActions.RetryAfter)
            {
                stream.Dispose();
                return null;
            }

            stream.SetLength(0);
            stream.Position = 0;
            // Truncated to the millisecond, not rounded: a time later than the clock that took it would read as the future.
            stream.Write(Encoding.ASCII.GetBytes((Math.Floor(now * 1000) / 1000).ToString("F3", CultureInfo.InvariantCulture) + "\n"));
            stream.Flush();
            return new OwnerActionsClaim(stream);
        }
        catch
        {
            stream.Dispose();
            throw;
        }
    }

    /// <summary>Takes the lock of <paramref name="path"/>, waiting for its holder to release it, and holds it until disposed.
    /// The file is not read or written: a started refresh holds the claim its statusline recorded.</summary>
    public static async Task<OwnerActionsClaim> HoldAsync(string path, CancellationToken cancellationToken)
    {
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        while (true)
        {
            if (Open(path) is { } stream)
            {
                return new OwnerActionsClaim(stream);
            }

            await Task.Delay(TimeSpan.FromMilliseconds(20), cancellationToken);
        }
    }

    public void Dispose() => stream.Dispose();

    /// <summary>The claim file opened exclusively, or null when another holds its lock.</summary>
    private static FileStream? Open(string path)
    {
        if (OperatingSystem.IsWindows())
        {
            throw new PlatformNotSupportedException("the claim is a POSIX flock");
        }

        try
        {
            return new FileStream(path, new FileStreamOptions
            {
                Mode = FileMode.OpenOrCreate,
                Access = FileAccess.ReadWrite,
                Share = FileShare.None,
                UnixCreateMode = UnixFileMode.UserRead | UnixFileMode.UserWrite,
            });
        }
        catch (IOException failure) when (failure.HResult == WouldBlock)
        {
            return null;
        }
    }

    private static double? LastAttempt(FileStream stream)
    {
        var bytes = new byte[Attempts];
        var read = stream.Read(bytes, 0, bytes.Length);
        var text = Encoding.UTF8.GetString(bytes, 0, read).Trim();
        return double.TryParse(text, NumberStyles.Float, CultureInfo.InvariantCulture, out var at) ? at : null;
    }
}
