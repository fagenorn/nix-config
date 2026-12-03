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
    public async Task AForgeClaimRunReadsTheCallersProcessThroughConsolesRegistry()
    {
        var home = Directory.CreateTempSubdirectory("hosts-forge-claim-home-").FullName;
        var held = new Dictionary<string, string?>();
        try
        {
            Directory.CreateDirectory(Path.Combine(home, ".claude", "sessions"));
            foreach (var name in new[] { "HOME", "CLAUDE_ACCOUNTS_DIR", "CLAUDE_CODE_SESSION_ID", "CONSOLE_SPRINT_ID" })
            {
                held[name] = Environment.GetEnvironmentVariable(name);
            }

            Environment.SetEnvironmentVariable("HOME", home);
            Environment.SetEnvironmentVariable("CLAUDE_ACCOUNTS_DIR", Path.Combine(home, "accounts"));
            Environment.SetEnvironmentVariable("CLAUDE_CODE_SESSION_ID", "s-caller");
            Environment.SetEnvironmentVariable("CONSOLE_SPRINT_ID", "0123456789abcdef");

            var without = await AcquireBody();
            Assert.DoesNotContain("pid=", without);

            File.WriteAllText(
                Path.Combine(home, ".claude", "sessions", $"{Environment.ProcessId}.json"),
                $$"""{"pid": {{Environment.ProcessId}}, "sessionId": "s-caller", "cwd": "/x", "procStart": "{{OwnStart()}}", "pidDomain": "{{OwnDomain()}}"}""");
            var through = await AcquireBody();

            Assert.Contains($"pid={Environment.ProcessId}", through);
        }
        finally
        {
            foreach (var (name, value) in held)
            {
                Environment.SetEnvironmentVariable(name, value);
            }

            Directory.Delete(home, recursive: true);
        }
    }

    // The body forge-claim acquire posts for an issue nobody holds, as the command table runs it.
    private static async Task<string> AcquireBody()
    {
        var gh = new PostRecordingGh();

        await CommandTable.RunAsync(
            ["forge-claim", "acquire", "--repo", "o/r", "--issue", "1", "--holder", "mbp/session-caller"],
            new StringWriter(),
            gh,
            NullLoggerFactory.Instance,
            TestContext.Current.CancellationToken);

        return gh.Posted;
    }

    // The process start time and pid domain the registry names for this process: the real ones where /proc exists, else any.
    private static string OwnStart() =>
        File.Exists("/proc/self/stat")
            ? File.ReadAllText("/proc/self/stat")[(File.ReadAllText("/proc/self/stat").LastIndexOf(')') + 1)..].Split(' ', StringSplitOptions.RemoveEmptyEntries)[19]
            : "1";

    private static string OwnDomain() =>
        File.Exists("/proc/self/stat")
            ? $"linux:{File.ReadAllText("/etc/machine-id").Trim()}:{new FileInfo("/proc/self/ns/pid").LinkTarget}"
            : "none";

    private sealed class PostRecordingGh : IGh
    {
        public string Posted { get; private set; } = "";

        public Task<ProcessResult> RunAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken)
        {
            if (argv.Contains("--paginate"))
            {
                return Task.FromResult(new ProcessResult(0, "[[]]", "", false));
            }

            if (argv.Contains("POST") && argv.Any(token => token.EndsWith("/comments", StringComparison.Ordinal)))
            {
                Posted = argv.Single(token => token.StartsWith("body=", StringComparison.Ordinal));
                return Task.FromResult(new ProcessResult(0, "{\"id\": 40}", "", false));
            }

            return Task.FromResult(new ProcessResult(0, "{}", "", false));
        }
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
