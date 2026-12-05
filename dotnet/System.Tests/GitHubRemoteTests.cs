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

    [Theory]
    [InlineData("[remote \"origin\"]\n\turl = https://github.com/octo/widgets.git # origin\n", "octo/widgets")]
    [InlineData("[remote \"origin\"]\n\turl = git@github.com:octo/widgets.git ; note\n", "octo/widgets")]
    [InlineData("[remote \"origin\"]\n\turl = \"https://github.com/octo/widgets.git\"\n", "octo/widgets")]
    [InlineData("[remote \"origin\"]\n\turl = \"git@github.com:octo/widgets.git\" # \"x\"\n", "octo/widgets")]
    [InlineData("[Remote \"origin\"]\n\tURL = git@github.com:octo/widgets.git\n", "octo/widgets")]
    [InlineData("[remote \"origin\"] url = git@github.com:octo/widgets.git\n", "octo/widgets")]
    [InlineData("[remote.origin]\n\turl = git@github.com:octo/widgets.git\n", "octo/widgets")]
    [InlineData("[remote \"origin\"]\n\turl = https://github.com/octo/\\\nwidgets.git\n", "octo/widgets")]
    [InlineData("[ remote  \"origin\" ]\n\turl=git@github.com:octo/widgets.git\n", "octo/widgets")]
    [InlineData("[remote \"Origin\"]\n\turl = git@github.com:octo/widgets.git\n", null)]
    [InlineData("[remote \"origin\"]\n\turl\n", null)]
    [InlineData("[remote \"origin\"]\n\turl = \"git@github.com:octo/widgets.git\n", null)]
    [InlineData("[remote \"origin\"]\n\turl = git@github.com:octo/\\qwidgets.git\n", null)]
    [InlineData("[remote \"origin\"\n\turl = git@github.com:octo/widgets.git\n", null)]
    [InlineData("[remote \"origin\"]\n#\turl = git@github.com:octo/widgets.git\n", null)]
    [InlineData("[remote \"origin\"]\n\turl = https://gitlab.com/octo/widgets\n\turl = git@github.com:octo/widgets.git\n", null)]
    [InlineData("[remote \"origin\"]\n\turl\n\turl = git@github.com:octo/widgets.git\n", "octo/widgets")]
    [InlineData("[remote \"origin\"]\n\turl = git@github.com:octo/first.git\n\turl = git@github.com:octo/second.git\n", "octo/first")]
    public void GitConfigSyntaxForms(string config, string? expected)
    {
        var root = Directory.CreateTempSubdirectory("github-remote-").FullName;
        try
        {
            Directory.CreateDirectory(Path.Combine(root, ".git"));
            File.WriteAllText(Path.Combine(root, ".git", "config"), config);

            Assert.Equal(expected, GitHubRemote.CheckoutSlug(root));
        }
        finally
        {
            Directory.Delete(root, recursive: true);
        }
    }

    [Fact]
    [global::System.Runtime.Versioning.UnsupportedOSPlatform("windows")]
    public void ADotDotAfterASymlinkLeavesTheLinksTarget()
    {
        var root = Directory.CreateTempSubdirectory("github-remote-link-").FullName;
        try
        {
            Checkout(Path.Combine(root, "near"), "octo/near");
            Checkout(Path.Combine(root, "far"), "octo/far");
            Directory.CreateDirectory(Path.Combine(root, "far", "sub"));
            // near/link leads into far/sub, so near/link/.. is far, though lexically it is near.
            File.CreateSymbolicLink(Path.Combine(root, "near", "link"), Path.Combine(root, "far", "sub"));

            Assert.Equal("octo/far", GitHubRemote.CheckoutSlug(Path.Combine(root, "near", "link", "..")));
            Assert.Equal("octo/far", GitHubRemote.CheckoutSlug(Path.Combine(root, "near", "link")));
        }
        finally
        {
            Directory.Delete(root, recursive: true);
        }
    }

    private static void Checkout(string path, string slug)
    {
        Directory.CreateDirectory(Path.Combine(path, ".git"));
        File.WriteAllText(Path.Combine(path, ".git", "config"), $"[remote \"origin\"]\n\turl = git@github.com:{slug}.git\n");
    }
}
