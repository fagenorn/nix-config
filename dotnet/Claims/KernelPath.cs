using System.Runtime.InteropServices;

namespace AgentTools.Claims;

/// <summary>A path component that must be a directory is a file (<c>ENOTDIR</c>).</summary>
public sealed class NotADirectoryException(string path) : IOException($"not a directory: {path}");

/// <summary>A path that follows more symbolic links than the kernel allows (<c>ELOOP</c>).</summary>
public sealed class SymbolicLinkLoopException(string path) : IOException($"too many levels of symbolic links: {path}");

/// <summary>
/// A path as the kernel resolves it. <c>Path.GetFullPath</c>, which every .NET file open applies, collapses
/// <c>x/..</c> lexically, so <c>missing/../body.md</c> opens <c>body.md</c> and <c>link/../body.md</c> opens
/// the file beside the link, where <c>open(2)</c> fails on the missing directory and follows the link first.
/// .NET also reports <c>ENOTDIR</c> as a missing directory, <c>ELOOP</c> as an I/O error and an unsearchable
/// directory as a missing one. The path is therefore walked here, one component at a time, and each failure the
/// kernel would report is thrown as its own exception; the result holds no <c>..</c> and no symbolic link, so
/// opening it opens what the kernel would. An empty or <c>.</c> component is dropped, as Python's <c>Path</c> does.
/// </summary>
public static class KernelPath
{
    // The kernel's MAXSYMLINKS: 32 on macOS, 40 on Linux.
    private static readonly int MaxLinks = OperatingSystem.IsMacOS() ? 32 : 40;

    public static string Resolve(string path)
    {
        var resolved = path.StartsWith('/') ? [] : Segments(Environment.CurrentDirectory).ToList();
        var pending = new Stack<string>(path.Split('/').Reverse());
        var links = 0;
        while (pending.Count > 0)
        {
            var segment = pending.Pop();
            if (segment.Length == 0 || segment == ".")
            {
                continue;
            }

            if (resolved.Count > 0)
            {
                Search(Join(resolved));
            }

            if (segment == "..")
            {
                if (resolved.Count > 0)
                {
                    resolved.RemoveAt(resolved.Count - 1);
                }

                continue;
            }

            if (new FileInfo(Join([.. resolved, segment])).LinkTarget is { } target)
            {
                if (++links > MaxLinks)
                {
                    throw new SymbolicLinkLoopException(path);
                }

                if (target.StartsWith('/'))
                {
                    resolved.Clear();
                }

                foreach (var part in target.Split('/').Reverse())
                {
                    pending.Push(part);
                }

                continue;
            }

            resolved.Add(segment);
        }

        return Join(resolved);
    }

    /// <summary>
    /// The kernel looks a name up in <paramref name="directory"/> only when it exists (<c>ENOENT</c>), is a
    /// directory (<c>ENOTDIR</c>) and is searchable (<c>EACCES</c>, here: <c>access(2)</c> grants the caller search
    /// permission), and its own parents were searched before it.
    /// </summary>
    private static void Search(string directory)
    {
        if (!File.GetAttributes(directory).HasFlag(FileAttributes.Directory))
        {
            throw new NotADirectoryException(directory);
        }

        if (!OperatingSystem.IsWindows() && Access(directory, SearchPermission) != 0)
        {
            throw new UnauthorizedAccessException(directory);
        }
    }

    private const int SearchPermission = 1; // X_OK

    // access(2) applies the one permission class the caller belongs to (owner, else group, else other), its ACLs
    // and its privilege, as open(2) does; the execute bits of the other classes do not make a directory searchable.
    [DllImport("libc", EntryPoint = "access", CharSet = CharSet.Ansi)] // UTF-8 on Unix
    private static extern int Access(string path, int mode);

    private static IEnumerable<string> Segments(string path) => path.Split('/', StringSplitOptions.RemoveEmptyEntries);

    private static string Join(IEnumerable<string> segments) => "/" + string.Join('/', segments);
}
