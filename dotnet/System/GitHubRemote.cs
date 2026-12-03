using global::System.Text;
using global::System.Text.RegularExpressions;

namespace AgentTools.System;

public static class GitHubRemote
{
    private static readonly Regex Pattern = new(
        @"^(?:git@github\.com:|https://github\.com/|ssh://git@github\.com/)(?<slug>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?\z",
        RegexOptions.CultureInvariant);

    public static string? Slug(string url)
    {
        var match = Pattern.Match(url.Trim());
        if (!match.Success)
        {
            return null;
        }

        var slug = match.Groups["slug"].Value;
        return slug.Contains("..", StringComparison.Ordinal) ? null : slug;
    }

    /// <summary>
    /// A repository slug <c>owner/name</c>. A name may begin with a dot (<c>org/.github</c>) but is never <c>.</c> or
    /// <c>..</c>; an owner never begins with one.
    /// </summary>
    public static readonly Regex SlugPattern = new(
        @"\A[A-Za-z0-9_-][A-Za-z0-9_.-]*/(?!\.{1,2}\z)[A-Za-z0-9_.-]+\z",
        RegexOptions.CultureInvariant);

    private static readonly UTF8Encoding StrictUtf8 = new(false, true);

    /// <summary>
    /// The GitHub <c>owner/name</c> of <c>origin</c> for the checkout containing <paramref name="path"/>, or null. The
    /// checkout's config is decoded in-process with git's syntax and no process starts, so a statusline can ask on every
    /// render at no cost (issue 2187 P1, P2). A malformed or unreadable file gives null.
    /// </summary>
    public static string? CheckoutSlug(string path)
    {
        try
        {
            var gitDir = GitDir(path);
            if (gitDir is null)
            {
                return null;
            }

            foreach (var entry in GitConfig.Entries(ReadText(ConfigPath(gitDir))))
            {
                if (entry is { Section: "remote", Subsection: "origin", Key: "url", Value: { } value }
                    && Slug(value) is { } slug && SlugPattern.IsMatch(slug))
                {
                    return slug;
                }
            }

            return null;
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException or ArgumentException or NotSupportedException or FormatException)
        {
            return null;
        }
    }

    private static string ReadText(string file) => StrictUtf8.GetString(File.ReadAllBytes(file));

    /// <summary>The git dir of the checkout containing <paramref name="start"/>: the first <c>.git</c> found walking upward (a directory, or a <c>gitdir:</c> file).</summary>
    private static string? GitDir(string start)
    {
        var here = Resolve(Path.GetFullPath(start), 0);
        if (File.Exists(here))
        {
            here = Path.GetDirectoryName(here)!;
        }

        for (var directory = here; directory is not null; directory = Path.GetDirectoryName(directory))
        {
            var dotGit = Path.Combine(directory, ".git");
            if (Directory.Exists(dotGit))
            {
                return dotGit;
            }

            if (File.Exists(dotGit))
            {
                var first = ReadText(dotGit).Split('\n', 2)[0].Trim();
                return first.StartsWith("gitdir:", StringComparison.Ordinal)
                    ? Path.Combine(directory, first["gitdir:".Length..].Trim())
                    : null;
            }

            if (new FileInfo(dotGit).LinkTarget is not null)
            {
                return null;
            }
        }

        return null;
    }

    /// <summary><c>&lt;gitDir&gt;/config</c>, or the common dir's config for a linked worktree.</summary>
    private static string ConfigPath(string gitDir)
    {
        var common = Path.Combine(gitDir, "commondir");
        return File.Exists(common)
            ? Path.Combine(gitDir, ReadText(common).Trim(), "config")
            : Path.Combine(gitDir, "config");
    }

    /// <summary>The path with every symlink in it followed (a path that does not exist keeps its tail as written), as Python's <c>Path.resolve</c> does.</summary>
    private static string Resolve(string full, int depth)
    {
        if (depth > 40)
        {
            throw new IOException("too many levels of symbolic links");
        }

        var root = Path.GetPathRoot(full)!;
        var current = root;
        foreach (var part in full[root.Length..].Split(Path.DirectorySeparatorChar, StringSplitOptions.RemoveEmptyEntries))
        {
            current = Path.Combine(current, part);
            if (new FileInfo(current).LinkTarget is { } target)
            {
                current = Resolve(Path.GetFullPath(target, Path.GetDirectoryName(current)!), depth + 1);
            }
        }

        return current;
    }
}
