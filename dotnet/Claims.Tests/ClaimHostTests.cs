using AgentTools.Claims;
using Xunit;
using static AgentTools.Claims.Tests.ForgeClaimWorld;

namespace AgentTools.Claims.Tests;

/// <summary>The production <see cref="ClaimHost"/>: its identity, its takeover end to end over a liveness that proves the holder gone,
/// and its worktree report over a script for the programs it runs. Of the <c>ReadingTest</c> of the removed Python test_forge_claims_takeover it ports
/// <c>test_this_host_is_the_short_hostname</c> (ThisHostIsTheShortHostname) and <c>test_identity_fields_take_the_session_and_sprint_only</c>
/// (IdentityTakesTheSessionAndSprintOnly, with its three subtests as the rows of IdentityLeavesOutWhatIsOutsideItsForm and AnEmptyEnvironmentHasNoIdentity);
/// ClaimTakeoverTests ports <c>test_the_sprint_pattern_is_the_consoles</c> and <c>test_qualifies_needs_every_condition</c>.</summary>
public sealed class ClaimHostTests
{
    private const string Sprint = "0123456789abcdef";
    private const string Caller = "caller-1";

    private readonly Dictionary<string, string?> environment = new()
    {
        ["CLAUDE_CODE_SESSION_ID"] = Caller,
        ["CONSOLE_SPRINT_ID"] = Sprint,
    };

    // A liveness that reads the holder gone and names the caller's running process, as the registry does for a dead holder.
    private static readonly StubLiveness Gone = new()
    {
        Session = SessionReading.Gone,
        Fields = new Dictionary<string, string> { ["pid"] = "500", ["pstart"] = "1000" },
    };

    private ClaimHost Host(Func<string, IReadOnlyList<string>, string?>? run = null, IHolderLiveness? liveness = null) =>
        new(name => environment.GetValueOrDefault(name), liveness ?? new StubLiveness(), run ?? ((_, _) => null));

    private static Marker Claim(string host, params KeyValuePair<string, string>[] fields) =>
        new(
            12,
            "claim",
            [KeyValuePair.Create("issue", "7"), KeyValuePair.Create("holder", $"{host}/session-other"), KeyValuePair.Create("sprint", Sprint), KeyValuePair.Create("session", "other-1"), .. fields],
            "",
            DateTimeOffset.UnixEpoch);

    private static Marker Recording(string host, string pid = "4242", string start = "99") =>
        Claim(host, KeyValuePair.Create("pid", pid), KeyValuePair.Create("pstart", start));

    [Theory]
    [InlineData("eleven-m5.local", "eleven-m5")]
    [InlineData("anis-desktop", "anis-desktop")]
    public void ThisHostIsTheShortHostname(string name, string expected) =>
        Assert.Equal(expected, new ClaimHost(_ => null, new StubLiveness(), hostName: () => name).ThisHost);

    [Fact]
    public void IdentityTakesTheSessionAndSprintOnly()
    {
        environment["CONSOLE_SPRINT_SECRET"] = "s3cret";
        environment["CLAUDE_CODE_SESSION_ID"] = "54d279fd-ab94";

        var identity = Host().Identity();

        Assert.Equal(new KeyValuePair<string, string>[] { new("session", "54d279fd-ab94"), new("sprint", Sprint) }, identity.ToArray());
        Assert.DoesNotContain("s3cret", identity.Values);
    }

    [Theory]
    [InlineData("CLAUDE_CODE_SESSION_ID", "a b", "session")]
    [InlineData("CONSOLE_SPRINT_ID", "0123456789ABCDEF", "sprint")]
    public void IdentityLeavesOutWhatIsOutsideItsForm(string variable, string value, string left)
    {
        environment[variable] = value;

        Assert.DoesNotContain(left, Host().Identity().Keys);
    }

    [Fact]
    public void AnEmptyEnvironmentHasNoIdentity() => Assert.Empty(new ClaimHost(_ => null, new StubLiveness()).Identity());

    [Fact]
    public void TheHostAnswersHolderLivenessFromTheLivenessItWasGiven()
    {
        var liveness = new StubLiveness
        {
            Session = SessionReading.Gone,
            Fields = new Dictionary<string, string> { ["pid"] = "7" },
            Held = true,
        };
        var host = new ClaimHost(name => environment.GetValueOrDefault(name), liveness);

        Assert.Equal(SessionReading.Gone, host.SessionReading("other-1", Caller, 4242, "99"));
        Assert.Equal(new Dictionary<string, string> { ["pid"] = "7" }, host.ProcessFields("mbp/session-caller"));
        Assert.True(host.WorktreeHeld("/w/topic", Caller));
    }

    [Fact]
    public void AHolderWhoseRecordedProcessIsGoneIsTakenOverThroughTheProductionHost()
    {
        var host = Host(liveness: Gone);

        Assert.True(ClaimTakeover.Qualifies(Recording(host.ThisHost), host));
    }

    [Fact]
    public async Task AcquireTakesOverAGoneHoldersClaimThroughTheProductionHost()
    {
        var host = Host(liveness: Gone);
        var holder = $"{host.ThisHost}/session-other";
        var world = new ForgeClaimWorld(
            ForgeClaimWorld.Claim(5, holder, KeyValuePair.Create("session", "other-1"), KeyValuePair.Create("sprint", Sprint), KeyValuePair.Create("pid", "4242"), KeyValuePair.Create("pstart", "99")));

        var (result, exit) = await new ForgeClaim(world.Forge, host).RunAsync(new AcquireRequest(Slug, Issue, Me, null), TestContext.Current.CancellationToken);

        Assert.Equal((0, "acquired"), (exit, result.Verdict));
        Assert.Equal((global::System.Numerics.BigInteger)5, result.Acquire!.Takeover!.Claim);
        Assert.Equal(holder, result.Acquire.Takeover.Holder);
        var live = Assert.Single(world.Live());
        Assert.Contains("took=5", live.Body);
        Assert.Contains($"session={Caller}", live.Body);
        Assert.Contains("pid=500", live.Body); // the claim records the caller's own running process
    }

    [Fact]
    public void TheWorktreeReportNamesTheBranchsWorktreeAndItsChangedPaths()
    {
        var calls = new List<string>();
        string? Run(string program, IReadOnlyList<string> arguments)
        {
            calls.Add(program + " " + string.Join(" ", arguments));
            return string.Join(" ", arguments) switch
            {
                "--no-optional-locks remote get-url origin" => "git@github.com:Octo/Widgets.git\n",
                "--no-optional-locks worktree list --porcelain -z" =>
                    "worktree /w/main\0HEAD aaa\0branch refs/heads/main\0\0worktree /w/gone\0branch refs/heads/topic\0prunable gitdir file points to non-existent location\0\0worktree /w/topic\0HEAD bbb\0branch refs/heads/topic\0\0",
                "--no-optional-locks -C /w/topic status --porcelain -z --untracked-files=all" => " M a.txt\0R  new.txt\0old.txt\0?? b.txt\0",
                _ => null,
            };
        }

        var report = Host(Run).WorktreeReport("octo/widgets", "topic");

        Assert.Equal("/w/topic", report.Worktree);
        Assert.Equal(["a.txt", "new.txt", "b.txt"], report.Uncommitted);
        Assert.Equal(
            [
                "git --no-optional-locks remote get-url origin",
                "git --no-optional-locks worktree list --porcelain -z",
                "git --no-optional-locks -C /w/topic status --porcelain -z --untracked-files=all",
            ],
            calls);
    }

    [Theory]
    [InlineData(null)]
    [InlineData("https://gitlab.com/octo/widgets.git")]
    [InlineData("https://github.com.evil.example/octo/widgets")]
    [InlineData("git@github.com:other/repo.git")]
    [InlineData("git@example.com:octo/widgets.git")]
    public void AnotherRepositoryOrHostNamesNoWorktree(string? origin)
    {
        var calls = new List<string>();
        string? Run(string program, IReadOnlyList<string> arguments)
        {
            calls.Add(string.Join(" ", arguments));
            return arguments.Contains("get-url") ? origin : throw new InvalidOperationException("no further git command");
        }

        var report = Host(Run).WorktreeReport("octo/widgets", "topic");

        Assert.Equal(new WorktreeReport(null, null).Worktree, report.Worktree);
        Assert.Null(report.Uncommitted);
        Assert.Equal(["--no-optional-locks remote get-url origin"], calls);
    }

    [Theory]
    [InlineData("prunable")]
    [InlineData("prunable gitdir file points to non-existent location")]
    public void APrunableRegistrationIsNeverRead(string prunable)
    {
        var calls = new List<string>();
        string? Run(string program, IReadOnlyList<string> arguments)
        {
            calls.Add(string.Join(" ", arguments));
            return arguments switch
            {
                [_, "remote", ..] => "https://github.com/octo/widgets\n",
                [_, "worktree", ..] => $"worktree /w/topic\0branch refs/heads/topic\0{prunable}\0\0",
                _ => throw new InvalidOperationException("a prunable registration is never read"),
            };
        }

        var report = Host(Run).WorktreeReport("octo/widgets", "topic");

        Assert.Equal(new WorktreeReport(null, null), report);
        Assert.Equal(["--no-optional-locks remote get-url origin", "--no-optional-locks worktree list --porcelain -z"], calls);
    }

    [Theory]
    [InlineData(null, null, null, false)] // no listing
    [InlineData("worktree /w/main\0branch refs/heads/main\0\0", null, null, false)] // the branch is unlisted
    [InlineData("worktree /w/topic\0branch refs/heads/topic\0\0", "X\0", "/w/topic", false)] // a malformed status entry
    [InlineData("worktree /w/topic\0branch refs/heads/topic\0\0", "", "/w/topic", true)] // a clean status
    public void AReportItCannotReadIsNull(string? listing, string? status, string? worktree, bool hasPaths)
    {
        string? Run(string program, IReadOnlyList<string> arguments) => arguments switch
        {
            [_, "remote", ..] => "https://github.com/octo/widgets\n",
            [_, "worktree", ..] => listing,
            [_, "-C", "/w/topic", "status", ..] => status,
            _ => null,
        };

        var report = Host(Run).WorktreeReport("octo/widgets", "topic");

        Assert.Equal(worktree, report.Worktree);
        if (hasPaths)
        {
            Assert.Equal([], report.Uncommitted);
        }
        else
        {
            Assert.Null(report.Uncommitted);
        }
    }

    [Fact]
    public void PathsHoldingANewlineSurvive()
    {
        var calls = new List<string>();
        string? Run(string program, IReadOnlyList<string> arguments)
        {
            calls.Add(string.Join(" ", arguments));
            return arguments switch
            {
                [_, "remote", ..] => "https://github.com/octo/widgets\n",
                [_, "worktree", ..] => "worktree /srv/re\npo\0branch refs/heads/topic\0\0",
                [_, "-C", ..] => "?? caf\\xe9.txt\0 M a\nb.txt\0",
                _ => null,
            };
        }

        var report = Host(Run).WorktreeReport("octo/widgets", "topic");

        Assert.Equal("/srv/re\npo", report.Worktree);
        Assert.Equal(["caf\\xe9.txt", "a\nb.txt"], report.Uncommitted);
        Assert.Equal("--no-optional-locks -C /srv/re\npo status --porcelain -z --untracked-files=all", calls[^1]);
    }

    [Fact]
    public void PathsOfBytesThatAreNotUtf8StayDistinctAndNeverAddressAnotherDirectory()
    {
        // Git's bytes E9 (not UTF-8) reach the host as U+DCE9 (RepositoryProgram), distinct from the text backslash-x-e-9.
        var calls = new List<string>();
        string? Run(string program, IReadOnlyList<string> arguments)
        {
            calls.Add(string.Join(" ", arguments));
            return arguments switch
            {
                [_, "remote", ..] => "https://github.com/octo/widgets\n",
                [_, "worktree", ..] => "worktree /srv/re\uDCE9po\0branch refs/heads/topic\0\0",
                [_, "-C", "/srv/re\uDCE9po", ..] => throw new InvalidOperationException("a path git cannot be given exactly is never read"),
                _ => null,
            };
        }

        var lossy = Host(Run).WorktreeReport("octo/widgets", "topic");

        Assert.Equal(new WorktreeReport("/srv/re\uDCE9po", null), lossy);
        Assert.Equal(["--no-optional-locks remote get-url origin", "--no-optional-locks worktree list --porcelain -z"], calls);

        string? Status(string program, IReadOnlyList<string> arguments) => arguments switch
        {
            [_, "remote", ..] => "https://github.com/octo/widgets\n",
            [_, "worktree", ..] => "worktree /w/topic\0branch refs/heads/topic\0\0",
            [_, "-C", ..] => "?? caf\uDCE9.txt\0?? caf\\xe9.txt\0",
            _ => null,
        };

        var exact = Host(Status).WorktreeReport("octo/widgets", "topic");

        Assert.Equal(["caf\uDCE9.txt", "caf\\xe9.txt"], exact.Uncommitted);
    }

    [Fact]
    public void ABranchlessClaimRunsNoGit()
    {
        var report = Host((_, _) => throw new InvalidOperationException("no git")).WorktreeReport("octo/widgets", null);

        Assert.Null(report.Worktree);
    }

    [Fact]
    public void AStatusThatCannotBeReadLeavesTheUncommittedPathsUnknown()
    {
        string? Run(string program, IReadOnlyList<string> arguments) => arguments switch
        {
            [_, "remote", ..] => "https://github.com/octo/widgets\n",
            [_, "worktree", ..] => "worktree /w/topic\0branch refs/heads/topic\0\0",
            _ => null,
        };

        var report = Host(Run).WorktreeReport("octo/widgets", "topic");

        Assert.Equal("/w/topic", report.Worktree);
        Assert.Null(report.Uncommitted);
    }
}
