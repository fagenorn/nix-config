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
}
