namespace AgentTools.Hosts.Tests.Architecture;

public static class SolutionTree
{
    private const string SolutionFile = "AgentTools.slnx";

    public static string Root()
    {
        for (var directory = new DirectoryInfo(AppContext.BaseDirectory); directory is not null; directory = directory.Parent)
        {
            if (File.Exists(Path.Combine(directory.FullName, SolutionFile)))
            {
                return directory.FullName;
            }
        }

        throw new InvalidOperationException($"no ancestor of {AppContext.BaseDirectory} holds {SolutionFile}");
    }

    public static string Guide(string root) =>
        Path.GetFullPath(Path.Combine(root, "..", "docs", "guides", "architecture.md"));

    internal static IReadOnlyList<string> Files(string root)
    {
        var files = new List<string>();
        var pending = new Stack<string>();
        pending.Push(root);
        while (pending.Count > 0)
        {
            var directory = pending.Pop();
            files.AddRange(Directory.EnumerateFiles(directory));
            foreach (var child in new DirectoryInfo(directory).EnumerateDirectories())
            {
                // A folder link can leave the tree or loop back into it, so it is never entered.
                // `.devenv` holds tool state, not solution files.
                if (child.Name is not ("bin" or "obj" or ".devenv") && !child.Attributes.HasFlag(FileAttributes.ReparsePoint))
                {
                    pending.Push(Path.Combine(directory, child.Name));
                }
            }
        }

        files.Sort(StringComparer.Ordinal);
        return files;
    }

    internal static string Relative(string root, string path) =>
        Path.GetRelativePath(root, path).Replace(Path.DirectorySeparatorChar, '/');
}
