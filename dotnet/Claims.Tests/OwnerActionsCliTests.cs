using AgentTools.ProjectContract;
using Microsoft.Win32.SafeHandles;
using Xunit;
using static AgentTools.Claims.Tests.OwnerActionsWorld;

namespace AgentTools.Claims.Tests;

/// <summary>The owner-actions command's <c>refresh</c> verb, as tests/test_owner_actions.py runs it through <c>main</c>: the
/// fleet or one repository, its one result line, its stderr lines and its exits, and the usage and help texts of argparse.</summary>
[Collection(OwnerActionsWorld.Name)]
public sealed class OwnerActionsCliTests : IDisposable
{
    private const string RootUsage = "usage: owner-actions [-h] {refresh,statusline} ...\n";
    private const string RefreshUsage = "usage: owner-actions refresh [-h] [--repo REPO]\n";
    private const string BadGateway = "gh: Bad Gateway (HTTP 502)";

    private static readonly CancellationToken Token = TestContext.Current.CancellationToken;

    private readonly OwnerActionsWorld world = new();

    public void Dispose() => world.Dispose();

    private async Task<(int Code, string Out, string Err)> RunAsync(params string[] argv)
    {
        var output = new StringWriter();
        var error = new StringWriter();

        var code = await new OwnerActionsCommand(world.Forge, new NoStart()).RunAsync(argv, output, error, Token);

        return (code, output.ToString(), error.ToString());
    }

    private sealed class NoStart : IRefreshStarter
    {
        public void Start(IReadOnlyList<string> arguments, string log, SafeFileHandle claim) => throw new InvalidOperationException("refresh starts nothing");
    }

    private void RegisterBoth() => Register(Checkout(Path.Combine(world.Root, "w"), Slug), Checkout(Path.Combine(world.Root, "g"), Other));

    [Fact]
    public async Task WithoutRepoRefreshesEveryFleetRepoEvenAfterAFailure()
    {
        RegisterBoth();
        world.Gh.Respond(Search(Other), exit: 1, stderr: BadGateway);
        world.Respond(Search(), Answer([Node(["owner-action"])]));
        OwnerActions.WriteEntry(Other, 0, null);

        var (code, output, error) = await RunAsync("refresh");

        Assert.Equal(1, code);
        Assert.Equal("{\"failed\": [{\"error\": \"gh_failed\", \"repo\": \"octo/gadgets\"}], \"refreshed\": [\"octo/widgets\"]}\n", output);
        Assert.Equal("owner-actions: octo/gadgets: gh_failed: gh: Bad Gateway (HTTP 502)\n", error);
        Assert.Equal([Search(Other), Search()], world.Gh.Calls); // sorted: gadgets before widgets
        Assert.Equal(1, OwnerActions.ReadEntry(Slug)!.Count);
        Assert.Equal(0, OwnerActions.ReadEntry(Other)!.Count);
    }

    [Fact]
    public async Task ACacheWriteFailureForOneRepoDoesNotStopTheFleet()
    {
        RegisterBoth();
        world.Respond(Search(Other), Answer([]));
        world.Respond(Search(), Answer([Node(["owner-action"])]));
        Directory.CreateDirectory(world.Entry(Other)); // a directory where the entry file goes: the rename over it fails

        var (code, output, error) = await RunAsync("refresh");

        Assert.Equal(1, code);
        Assert.Equal("{\"failed\": [{\"error\": \"cache_write\", \"repo\": \"octo/gadgets\"}], \"refreshed\": [\"octo/widgets\"]}\n", output);
        Assert.StartsWith("owner-actions: octo/gadgets: cache_write: ", error);
        Assert.Single(error.TrimEnd('\n').Split('\n'));
        Assert.Equal(1, OwnerActions.ReadEntry(Slug)!.Count);
        Assert.Empty(Directory.GetFiles(Path.GetDirectoryName(world.Entry(Other))!, ".resolve-project.*.tmp"));
    }

    [Fact]
    public async Task AMalformedTimestampFailsOneRepoNotTheFleet()
    {
        RegisterBoth();
        world.Respond(Search(Other), Answer([Node(["owner-action"], [("owner-action", "not a date")])]));
        world.Respond(Search(), Answer([Node(["owner-action"])]));

        var (code, output, _) = await RunAsync("refresh");

        Assert.Equal(1, code);
        Assert.Equal("{\"failed\": [{\"error\": \"payload_invalid\", \"repo\": \"octo/gadgets\"}], \"refreshed\": [\"octo/widgets\"]}\n", output);
    }

    [Fact]
    public async Task AFailedRefreshKeepsTheEntryAndLogsTheError()
    {
        OwnerActions.WriteEntry(Slug, 3, "2026-10-01T00:00:00Z");
        var before = File.ReadAllBytes(OwnerActions.CachePath(Slug));
        world.Gh.Respond(Search(), exit: 1, stderr: BadGateway);

        var (code, output, error) = await RunAsync("refresh", "--repo", Slug);

        Assert.Equal(1, code);
        Assert.Equal("{\"failed\": [{\"error\": \"gh_failed\", \"repo\": \"octo/widgets\"}], \"refreshed\": []}\n", output);
        Assert.Contains($"owner-actions: {Slug}: gh_failed: gh: Bad Gateway (HTTP 502)", error);
        Assert.Equal(before, File.ReadAllBytes(OwnerActions.CachePath(Slug)));
    }

    [Fact]
    public async Task SuccessExitsZero()
    {
        world.Respond(Search(), Answer([]));

        Assert.Equal((0, "{\"failed\": [], \"refreshed\": [\"octo/widgets\"]}\n", ""), await RunAsync("refresh", "--repo", Slug));
    }

    [Fact]
    public async Task ACorruptRegistry()
    {
        var path = AgentPlatform.RegistryPath();
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        File.WriteAllText(path, "{");

        var (code, output, error) = await RunAsync("refresh");

        Assert.Equal(1, code);
        Assert.Equal("{\"failed\": [{\"error\": \"registry\", \"repo\": null}], \"refreshed\": []}\n", output);
        Assert.StartsWith("owner-actions: registry: ", error);
        Assert.Empty(world.Gh.Calls);
    }

    [Fact]
    public async Task ABadRepoIsAUsageError()
    {
        var (code, output, error) = await RunAsync("refresh", "--repo", "../etc");

        Assert.Equal((2, ""), (code, output));
        Assert.Equal(RefreshUsage + "owner-actions refresh: error: argument --repo: not an owner/name slug: '../etc'\n", error);
        Assert.Empty(world.Gh.Calls);
    }

    // The expected texts are what Python 3.13's argparse prints for the same argv.
    [Theory]
    [InlineData(new string[0], RootUsage + "owner-actions: error: the following arguments are required: command\n")]
    [InlineData(new[] { "-x" }, RootUsage + "owner-actions: error: the following arguments are required: command\n")]
    [InlineData(new[] { "sync" }, RootUsage + "owner-actions: error: argument command: invalid choice: 'sync' (choose from refresh, statusline)\n")]
    [InlineData(new[] { "refresh", "--repo", "no-slash" }, RefreshUsage + "owner-actions refresh: error: argument --repo: not an owner/name slug: 'no-slash'\n")]
    [InlineData(new[] { "refresh", "--repo" }, RefreshUsage + "owner-actions refresh: error: argument --repo: expected one argument\n")]
    [InlineData(new[] { "refresh", "--repo", "-x" }, RefreshUsage + "owner-actions refresh: error: argument --repo: expected one argument\n")]
    [InlineData(new[] { "refresh", "--re=../etc" }, RefreshUsage + "owner-actions refresh: error: argument --repo: not an owner/name slug: '../etc'\n")]
    [InlineData(new[] { "refresh", "--repo", "octo/..", "--repo", "a/b" }, RefreshUsage + "owner-actions refresh: error: argument --repo: not an owner/name slug: 'octo/..'\n")]
    [InlineData(new[] { "refresh", "--bogus" }, RootUsage + "owner-actions: error: unrecognized arguments: --bogus\n")]
    [InlineData(new[] { "refresh", "extra" }, RootUsage + "owner-actions: error: unrecognized arguments: extra\n")]
    [InlineData(new[] { "refresh", "--", "--repo", "a/b" }, RootUsage + "owner-actions: error: unrecognized arguments: -- --repo a/b\n")]
    [InlineData(new[] { "statusline", "--repo", "x" }, RootUsage + "owner-actions: error: unrecognized arguments: --repo x\n")]
    public async Task UsageErrorsAreArgparsesOnStderr(string[] argv, string expected)
    {
        Assert.Equal((2, "", expected), await RunAsync(argv));
        Assert.Empty(world.Gh.Calls);
    }

    [Theory]
    [InlineData(new[] { "-h" }, "usage: owner-actions [-h] {refresh,statusline} ...\n\npositional arguments:\n  {refresh,statusline}\n    refresh             refresh the cached owner-action counts\n    statusline          print the cwd repository's owner actions from the\n                        cache\n\noptions:\n  -h, --help            show this help message and exit\n")]
    [InlineData(new[] { "--help" }, "usage: owner-actions [-h] {refresh,statusline} ...\n\npositional arguments:\n  {refresh,statusline}\n    refresh             refresh the cached owner-action counts\n    statusline          print the cwd repository's owner actions from the\n                        cache\n\noptions:\n  -h, --help            show this help message and exit\n")]
    [InlineData(new[] { "-hx" }, "usage: owner-actions [-h] {refresh,statusline} ...\n\npositional arguments:\n  {refresh,statusline}\n    refresh             refresh the cached owner-action counts\n    statusline          print the cwd repository's owner actions from the\n                        cache\n\noptions:\n  -h, --help            show this help message and exit\n")]
    [InlineData(new[] { "refresh", "-h" }, "usage: owner-actions refresh [-h] [--repo REPO]\n\noptions:\n  -h, --help   show this help message and exit\n  --repo REPO  one owner/name slug; default is the fleet\n")]
    [InlineData(new[] { "refresh", "-h", "x" }, "usage: owner-actions refresh [-h] [--repo REPO]\n\noptions:\n  -h, --help   show this help message and exit\n  --repo REPO  one owner/name slug; default is the fleet\n")]
    [InlineData(new[] { "statusline", "-h" }, "usage: owner-actions statusline [-h]\n\noptions:\n  -h, --help  show this help message and exit\n")]
    public async Task HelpIsArgparsesOnStdout(string[] argv, string expected)
    {
        Assert.Equal((0, expected, ""), await RunAsync(argv));
        Assert.Empty(world.Gh.Calls);
    }
}
