using Xunit;

namespace AgentTools.System.Tests;

public sealed class GitHubRemoteTests
{
    [Theory]
    [InlineData("git@github.com:o/r.git", "o/r")]
    [InlineData("https://github.com/o/r", "o/r")]
    [InlineData("ssh://git@github.com/o/r.git", "o/r")]
    [InlineData("  https://github.com/o/r.git\n", "o/r")]
    [InlineData("https://github.com/o/r.git.git", "o/r.git")]
    [InlineData("https://github.com.evil/o/r", null)]
    [InlineData("https://gitlab.com/o/r", null)]
    [InlineData("https://github.com/o/r/x", null)]
    [InlineData("https://github.com/../r", null)]
    public void SlugReadsOnlyTheThreeGitHubSpellings(string url, string? expected)
    {
        Assert.Equal(expected, GitHubRemote.Slug(url));
    }
}
