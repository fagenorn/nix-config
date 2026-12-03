using Xunit;

namespace AgentTools.Claims.Tests;

/// <summary><c>WorktreeReportTest</c> of <c>tests/test_claim_takeover_readings.py</c>: the worktree report of <see cref="ClaimHost"/>
/// over a scripted git runner. Every command carries <c>--no-optional-locks</c>, which the Python sets as <c>GIT_OPTIONAL_LOCKS=0</c>.</summary>
public sealed class WorktreeReportTests
{
    private const string Slug = "octo/widgets";
    private const string Branch = "issue-7-x";
    private const string Worktree = "/srv/repo/.worktrees/issue-7-x";
    private const string OriginUrl = "git@github.com:octo/widgets.git\n";
    private const string StatusOut = " M a.py\0?? new.txt\0R  moved.py\0old.py\0";
    private const string Marked = "branch refs/heads/issue-7-x\0";

    private static readonly string[] Origin = ["--no-optional-locks", "remote", "get-url", "origin"];
    private static readonly string[] ListWorktrees = ["--no-optional-locks", "worktree", "list", "--porcelain", "-z"];

    private static readonly string Listing =
        "worktree /srv/repo\0HEAD " + new string('a', 40) + "\0branch refs/heads/main\0\0worktree " + Worktree
        + "\0HEAD " + new string('b', 40) + "\0" + Marked + "\0";

    private static string[] Status(string worktree = Worktree) =>
        ["--no-optional-locks", "-C", worktree, "status", "--porcelain", "-z", "--untracked-files=all"];

    private sealed class Git(string? origin = OriginUrl, string? listing = null, string? status = StatusOut)
    {
        private readonly string? listing = listing ?? Listing;

        public List<string[]> Calls { get; } = [];

        public string? Run(string program, IReadOnlyList<string> arguments)
        {
            Assert.Equal("git", program);
            Calls.Add([.. arguments]);
            if (arguments.SequenceEqual(Origin))
            {
                return origin;
            }

            if (arguments.SequenceEqual(ListWorktrees))
            {
                return listing;
            }

            return arguments.Contains("status") ? status : null;
        }

        public ClaimHost Host() => new(new StubLiveness(), _ => null, Run);
    }

    [Fact]
    public void TheReportRunsThreeReadOnlyGitCommands()
    {
        var git = new Git();

        var report = git.Host().WorktreeReport(Slug, Branch);

        Assert.Equal(Worktree, report.Worktree);
        Assert.Equal(["a.py", "new.txt", "moved.py"], report.Uncommitted);
        Assert.Equal(new[] { Origin, ListWorktrees, Status() }, git.Calls);
    }

    [Fact]
    public void ACleanWorktreeReportsNoPaths()
    {
        var report = new Git(status: "").Host().WorktreeReport(Slug, Branch);

        Assert.Equal(Worktree, report.Worktree);
        Assert.Empty(report.Uncommitted!);
    }

    [Theory]
    [InlineData("https://github.com/octo/other.git\n")]
    [InlineData("git@example.com:octo/widgets.git\n")]
    [InlineData(null)]
    public void AWorktreeOfAnotherRepositoryIsNeverRead(string? origin)
    {
        var git = new Git(origin);

        var report = git.Host().WorktreeReport(Slug, Branch);

        Assert.Null(report.Worktree);
        Assert.Null(report.Uncommitted);
        Assert.Equal(new[] { Origin }, git.Calls);
    }

    [Fact]
    public void ADifferentlyCasedSlugStillMatches()
    {
        var report = new Git("git@github.com:Octo/Widgets.git\n").Host().WorktreeReport(Slug, Branch);

        Assert.Equal(Worktree, report.Worktree);
        Assert.Equal(["a.py", "new.txt", "moved.py"], report.Uncommitted);
    }

    [Theory]
    [InlineData("prunable\0")]
    [InlineData("prunable gitdir file points to non-existent location\0")]
    public void APrunableRegistrationIsNeverRead(string line)
    {
        var git = new Git(listing: Listing.Replace(Marked, Marked + line, StringComparison.Ordinal));

        var report = git.Host().WorktreeReport(Slug, Branch);

        Assert.Null(report.Worktree);
        Assert.Null(report.Uncommitted);
        Assert.Equal(new[] { Origin, ListWorktrees }, git.Calls);
    }

    [Fact]
    public void NoBranchRunsNoGit()
    {
        var git = new Git();

        var report = git.Host().WorktreeReport(Slug, null);

        Assert.Null(report.Worktree);
        Assert.Null(report.Uncommitted);
        Assert.Empty(git.Calls);
    }

    [Fact]
    public void NoListingNamesNoWorktree()
    {
        var git = new Git();
        var host = new ClaimHost(new StubLiveness(), _ => null, (program, arguments) => arguments.SequenceEqual(ListWorktrees) ? null : git.Run(program, arguments));

        var report = host.WorktreeReport(Slug, Branch);

        Assert.Null(report.Worktree);
        Assert.Null(report.Uncommitted);
    }

    [Fact]
    public void AnUnlistedBranchNamesNoWorktree()
    {
        var report = new Git(listing: Listing.Replace("issue-7-x\0", "other\0", StringComparison.Ordinal)).Host().WorktreeReport(Slug, Branch);

        Assert.Null(report.Worktree);
        Assert.Null(report.Uncommitted);
    }

    [Fact]
    public void NoStatusLeavesTheWorktreeWithUnknownPaths()
    {
        var report = new Git(status: null).Host().WorktreeReport(Slug, Branch);

        Assert.Equal(Worktree, report.Worktree);
        Assert.Null(report.Uncommitted);
    }

    [Fact]
    public void AMalformedStatusEntryLeavesTheWorktreeWithUnknownPaths()
    {
        var report = new Git(status: "X\0").Host().WorktreeReport(Slug, Branch);

        Assert.Equal(Worktree, report.Worktree);
        Assert.Null(report.Uncommitted);
    }

    [Fact]
    public void ANewlineInAPathSurvives()
    {
        var listing = "worktree /srv/re\npo\0" + Marked + "\0";
        var git = new Git(listing: listing, status: "?? caf\\xe9.txt\0 M a\nb.txt\0");

        var report = git.Host().WorktreeReport(Slug, Branch);

        Assert.Equal("/srv/re\npo", report.Worktree);
        Assert.Equal(["caf\\xe9.txt", "a\nb.txt"], report.Uncommitted);
        Assert.Equal(Status("/srv/re\npo"), git.Calls[2]);
    }

    [Fact]
    public void TheClaimsRunnerRemovesTheRepositorySelectors()
    {
        // The nine variables of the Python's REPOSITORY_ENV (python/agent_tools/delivery/landing.py).
        string[] selectors =
        [
            "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_PREFIX", "GIT_IMPLICIT_WORK_TREE",
        ];
        var held = selectors.ToDictionary(name => name, name => Environment.GetEnvironmentVariable(name));
        Environment.SetEnvironmentVariable("CLAIMS_RUNNER_PROBE", "kept");
        try
        {
            foreach (var name in selectors)
            {
                Environment.SetEnvironmentVariable(name, "/elsewhere");
            }

            var printed = RepositoryProgram.Run("env", []);

            Assert.NotNull(printed);
            var names = printed.Split('\n').Select(line => line.Split('=', 2)[0]).ToHashSet();
            Assert.Contains("CLAIMS_RUNNER_PROBE", names);
            Assert.Empty(names.Intersect(selectors));
        }
        finally
        {
            Environment.SetEnvironmentVariable("CLAIMS_RUNNER_PROBE", null);
            foreach (var (name, value) in held)
            {
                Environment.SetEnvironmentVariable(name, value);
            }
        }
    }
}
