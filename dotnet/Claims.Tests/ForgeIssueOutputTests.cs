using global::System.Text.Json;
using AgentTools.System;
using Xunit;

namespace AgentTools.Claims.Tests;

public sealed class ForgeIssueOutputTests : IDisposable
{
    private readonly ForgeIssueWorld world = new();
    private readonly InMemoryGh gh = new();

    public void Dispose() => world.Dispose();

    // The expected texts below write each backslash they mean literally as ^, so no escape sits in the source.
    private static string Literal(string text) => text.Replace('^', '\\');

    [Fact]
    public void AUsageLineIsTheSortedThirteenKeyLine()
    {
        var line = PythonJson.Line(ForgeIssueResult.Failure(null, null, null, "usage", "the following arguments are required: command"));

        Assert.Equal(
            """{"blocked_by": null, "blocked_by_states": null, "blocks": null, "command": null, "detail": "the following arguments are required: command", "error": "usage", "issue": null, "missing_blocked_by": null, "missing_blocks": null, "repo": null, "unexpected_blocked_by": null, "unexpected_blocks": null, "verdict": "error"}""" + "\n",
            line);
    }

    [Fact]
    public void TheLineEscapesAsJsonDumpsDoes()
    {
        var detail = "\"\\\n\t<'\U000000E9\U0001F600\u0001\u007f";

        var line = PythonJson.Line(ForgeIssueResult.Failure("read", null, null, "usage", detail));

        var token = Literal("\"^\"^^^n^t<'^u00e9^ud83d^ude00^u0001^u007f\"");
        Assert.Contains("\"detail\": " + token + ", ", line, StringComparison.Ordinal);
    }

    [Fact]
    public async Task ARepoReprAndItsEscapesMatchTheCapturedLine()
    {
        var (exit, text) = await world.RunTextAsync(gh, "read", "--repo", "a\u007f\U0000200B\U000000A0\U000000E9\U0001F600b", "--issue", "7");

        Assert.Equal(2, exit);
        Assert.Equal(
            Literal("""{"blocked_by": null, "blocked_by_states": null, "blocks": null, "command": "read", "detail": "argument --repo: repository 'a^^x7f^^u200b^^xa0^u00e9^ud83d^ude00b' is not <owner>/<name>", "error": "usage", "issue": null, "missing_blocked_by": null, "missing_blocks": null, "repo": null, "unexpected_blocked_by": null, "unexpected_blocks": null, "verdict": "error"}""") + "\n",
            text);
        Assert.Empty(gh.Calls);
    }

    [Fact]
    public async Task ANumberBeyondInt64ReachesTheForge()
    {
        string[] get = ["api", "repos/fagenorn/nix-config/issues/9223372036854775808"];
        gh.NotFound(get);

        var (exit, text) = await world.RunTextAsync(gh, "read", "--repo", "fagenorn/nix-config", "--issue", "9223372036854775808");

        Assert.Equal(1, exit);
        Assert.Equal(get, Assert.Single(gh.Calls));
        Assert.Equal(
            """{"blocked_by": null, "blocked_by_states": null, "blocks": null, "command": "read", "detail": "gh: Not Found (HTTP 404)", "error": "gh_failed", "issue": 9223372036854775808, "missing_blocked_by": null, "missing_blocks": null, "repo": "fagenorn/nix-config", "unexpected_blocked_by": null, "unexpected_blocks": null, "verdict": "error"}""" + "\n",
            text);
    }

    [Fact]
    public void AReadLineSortsTheStatesMap()
    {
        var result = new ForgeIssueResult(
            "read", "a/b", 7, "read", [], new Dictionary<string, string> { ["b#2"] = "open", ["a#1"] = "closed" }, [], [], [], [], [], null, null);

        Assert.Contains("\"blocked_by_states\": {\"a#1\": \"closed\", \"b#2\": \"open\"}", PythonJson.Line(result), StringComparison.Ordinal);
    }

    [Theory]
    [InlineData("not a slug", "'not a slug'", false)]
    [InlineData("it's", "\"it's\"", false)]
    [InlineData("a'b\"c", "'a\\'b\"c'", false)]
    [InlineData("\t", "'\\t'", false)]
    [InlineData("\U000000E9", "'\U000000E9'", false)]
    [InlineData("\u0001", "'\\x01'", false)]
    [InlineData("\u007f", "'\\x7f'", false)]
    [InlineData("\U000000A0", "'\\xa0'", false)]
    [InlineData("\U0000200B", "'\\u200b'", false)]
    [InlineData("\\", "'\\\\'", false)]
    [InlineData("null", "None", true)]
    [InlineData("true", "True", true)]
    [InlineData("688", "688", true)]
    [InlineData("[1,\"a\"]", "[1, 'a']", true)]
    [InlineData("{\"a\":1}", "{'a': 1}", true)]
    public void ReprQuotesAsPythonDoes(string input, string expected, bool json)
    {
        var actual = json ? PythonRepr.Of(JsonSerializer.Deserialize<JsonElement>(input)) : PythonRepr.Of(input);

        Assert.Equal(expected, actual);
    }
}
