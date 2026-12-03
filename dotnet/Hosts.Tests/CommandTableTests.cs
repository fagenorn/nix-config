using System.Text.Json.Nodes;
using AgentTools.Claims;
using AgentTools.Console;
using AgentTools.Hosts;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;
using Xunit;

namespace AgentTools.Hosts.Tests;

public sealed class CommandTableTests
{
    // Records copied from tests/fixtures/forge-issue-dependencies.json: number 555 (id 6170576511) and created 701.
    private const string B1 =
        """{"id": 6170576511, "node_id": "I_kwDOOfxdDc8AAAABb8uGfw", "number": 555, "state": "closed", "repository_url": "https://api.github.com/repos/fagenorn/nix-config"}""";

    private const string Child =
        """{"id": 6300000001, "node_id": "I_kwDOOfxdDc8AAAABd9xAAQ", "number": 701, "state": "open", "repository_url": "https://api.github.com/repos/fagenorn/nix-config"}""";

    [Fact]
    public void ForgeClaimReadsHolderLivenessThroughConsole()
    {
        var host = Assert.IsType<ClaimHost>(CommandTable.ForgeClaimHost());

        Assert.IsType<SessionRegistry>(host.Liveness);
    }

    [Fact]
    public void CommandsJsonPrintsTheTable()
    {
        var output = new StringWriter();

        var code = CommandTable.Build(output).Parse(["commands", "--json"]).Invoke();

        Assert.Equal(0, code);
        Assert.Equal("[\"commands\",\"forge-claim\",\"forge-issue\"]\n", output.ToString());
    }

    [Fact]
    public void CommandsPrintsOneIdPerLine()
    {
        var output = new StringWriter();

        var code = CommandTable.Build(output).Parse(["commands"]).Invoke();

        Assert.Equal(0, code);
        Assert.Equal("commands\nforge-claim\nforge-issue\n", output.ToString());
    }

    [Fact]
    public void AnUnknownCommandFails()
    {
        var code = CommandTable.Build(new StringWriter()).Parse(["nope"]).Invoke();

        Assert.NotEqual(0, code);
    }

    [Fact]
    public void TheTableHoldsTheListingAndTheForgeCommands()
    {
        Assert.Equal(new[] { "commands", "forge-claim", "forge-issue" }, CommandTable.Ids);
    }

    [Fact]
    public async Task AForgeClaimRunReachesItVerbatim()
    {
        var gh = new InMemoryGh();
        var help = new StringWriter();
        var usage = new StringWriter();

        var helpCode = await CommandTable.RunAsync(["forge-claim", "--help"], help, gh, NullLoggerFactory.Instance, TestContext.Current.CancellationToken);
        var usageCode = await CommandTable.RunAsync(["forge-claim", "steal"], usage, gh, NullLoggerFactory.Instance, TestContext.Current.CancellationToken);

        Assert.Equal((0, 2), (helpCode, usageCode));
        Assert.StartsWith("usage: forge-claim [-h]\n", help.ToString());
        Assert.Contains("\"error\": \"usage\"", usage.ToString());
        Assert.Empty(gh.Calls);
    }

    [Fact]
    public async Task AForgeIssueRunPrintsOneJsonLine()
    {
        using var folder = new Folder();
        var gh = new InMemoryGh();
        const string repo = "repos/fagenorn/nix-config";
        gh.Respond(["api", $"{repo}/issues/555"], stdout: B1);
        gh.Respond(["api", "-X", "POST", $"{repo}/issues", "-f", "title=Wire the widget", "-f", $"body={folder.Body}"], stdout: Child);
        gh.Respond(["api", $"{repo}/issues/701"], stdout: Child);
        gh.Respond(
            ["api", "--method", "POST", $"{repo}/issues/701/dependencies/blocked_by", "-F", "issue_id=6170576511"],
            stdout: Child);
        gh.Respond(["api", "--paginate", "--slurp", $"{repo}/issues/701/dependencies/blocked_by?per_page=100"], stdout: $"[[{B1}]]");
        gh.Respond(["api", "--paginate", "--slurp", $"{repo}/issues/701/dependencies/blocking?per_page=100"], stdout: "[[]]");
        var writer = new StringWriter();

        var code = await CommandTable.RunAsync(
            ["forge-issue", "create", "--repo", "fagenorn/nix-config", "--title", "Wire the widget", "--body-file", folder.BodyFile, "--blocked-by", "555"],
            writer,
            gh,
            NullLoggerFactory.Instance,
            TestContext.Current.CancellationToken);

        Assert.Equal(0, code);
        var text = writer.ToString();
        Assert.Equal(text.Length - 1, text.IndexOf('\n'));
        Assert.Equal("created", ((JsonObject)JsonNode.Parse(text)!)["verdict"]!.GetValue<string>());
    }

    [Fact]
    public async Task TheForgeIssueTokensReachItVerbatim()
    {
        using var folder = new Folder();
        var help = new StringWriter();

        var helpCode = await CommandTable.RunAsync(
            ["forge-issue", "--help"], help, new InMemoryGh(), NullLoggerFactory.Instance, TestContext.Current.CancellationToken);

        Assert.Equal(0, helpCode);
        Assert.StartsWith("usage: forge-issue [-h] {create,link,read} ...\n", help.ToString());

        var gh = new InMemoryGh();
        gh.Respond(["api", "-X", "POST", "repos/o/r/issues", "-f", "title=@notes", "-f", $"body={folder.Body}"], stdout: """{"number":1}""");
        gh.Respond(["api", "--paginate", "--slurp", "repos/o/r/issues/1/dependencies/blocked_by?per_page=100"], stdout: "[[]]");
        gh.Respond(["api", "--paginate", "--slurp", "repos/o/r/issues/1/dependencies/blocking?per_page=100"], stdout: "[[]]");

        await CommandTable.RunAsync(
            ["forge-issue", "create", "--repo", "o/r", "--title", "@notes", "--body-file", folder.BodyFile],
            new StringWriter(),
            gh,
            NullLoggerFactory.Instance,
            TestContext.Current.CancellationToken);

        Assert.Contains(gh.Calls, argv => argv.Contains("title=@notes"));
    }

    [Fact]
    public async Task ACancelledForgeIssueRunWritesNothing()
    {
        var gh = new InMemoryGh();
        var writer = new StringWriter();
        using var source = new CancellationTokenSource();
        await source.CancelAsync();

        await Assert.ThrowsAnyAsync<OperationCanceledException>(() => CommandTable.RunAsync(
            ["forge-issue", "read", "--repo", "o/r", "--issue", "1"], writer, gh, NullLoggerFactory.Instance, source.Token));

        Assert.Equal("", writer.ToString());
        Assert.Empty(gh.Calls);
    }

    private sealed class Folder : IDisposable
    {
        private readonly string directory = Directory.CreateTempSubdirectory("hosts-forge-issue-").FullName;

        public Folder()
        {
            BodyFile = Path.Combine(directory, "body.md");
            File.WriteAllText(BodyFile, Body);
        }

        public string Body => "## Blocked by\n\n- #555\n";

        public string BodyFile { get; }

        public void Dispose() => Directory.Delete(directory, recursive: true);
    }
}
