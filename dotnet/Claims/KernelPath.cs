namespace AgentTools.Claims;

/// <summary>A path component that must be a directory is a file (<c>ENOTDIR</c>).</summary>
public sealed class NotADirectoryException(string path) : IOException($"not a directory: {path}");

/// <summary>
/// A path as the kernel resolves it. <c>Path.GetFullPath</c>, which every .NET file open applies, collapses
/// <c>x/..</c> lexically, so <c>missing/../body.md</c> opens <c>body.md</c> and <c>link/../body.md</c> opens
/// the file beside the link, where <c>open(2)</c> fails on the missing directory and follows the link first.
/// A path with a <c>..</c> component is therefore walked here, one component at a time, and the result holds
/// no <c>..</c> and no symbolic link, so opening it opens what the kernel would.
/// </summary>
public static class KernelPath
{
    private const int MaxLinks = 40;

    public static string Resolve(string path)
    {
        if (!path.Split('/').Contains(".."))
        {
            return path;
        }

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

            if (segment == "..")
            {
                var directory = Join(resolved);
                if (!Directory.Exists(directory))
                {
                    throw File.Exists(directory) ? new NotADirectoryException(directory) : new DirectoryNotFoundException(directory);
                }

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
                    throw new IOException($"too many levels of symbolic links: {path}");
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

    private static IEnumerable<string> Segments(string path) => path.Split('/', StringSplitOptions.RemoveEmptyEntries);

    private static string Join(IEnumerable<string> segments) => "/" + string.Join('/', segments);
}
