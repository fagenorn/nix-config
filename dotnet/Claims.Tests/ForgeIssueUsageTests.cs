using AgentTools.System;
using Xunit;
using static AgentTools.Claims.Tests.ForgeIssueWorld;

namespace AgentTools.Claims.Tests;

public sealed class ForgeIssueUsageTests : IDisposable
{
    private const string Repeated = "an issue number is repeated within or across --blocked-by and --blocks";

    private readonly ForgeIssueWorld world = new();
    private readonly InMemoryGh gh = new();

    public static TheoryData<string[], string?, string> Rows()
    {
        const string S = "fagenorn/nix-config";
        string[] create = ["create", "--repo", S, "--title", Title, "--body-file", "BODY"];
        return new()
        {
            { [.. create, "--blocked-by", "555", "--blocked-by", "555"], "create", Repeated },
            { [.. create, "--blocked-by", "555", "--blocks", "555"], "create", Repeated },
            { [.. create, "--blocked-by", "0"], "create", "argument --blocked-by: issue number '0' is outside [1-9][0-9]*" },
            { [.. create, "--blocks", "x"], "create", "argument --blocks: issue number 'x' is outside [1-9][0-9]*" },
            { ["create", "--repo", S, "--title", Title, "--body-file", "BODY.missing"], "create", "cannot read --body-file BODY.missing: [Errno 2] No such file or directory: 'BODY.missing'" },
            { ["create", "--repo", "not a slug", "--title", Title, "--body-file", "BODY"], "create", "argument --repo: repository 'not a slug' is not <owner>/<name>" },
            { ["create", "--repo", S, "--title", "  ", "--body-file", "BODY"], "create", "--title is empty" },
            { ["create", "--repo", S, "--body-file", "BODY"], "create", "the following arguments are required: --title" },
            { ["link", "--repo", S, "--issue", "701"], "link", "link needs at least one --blocked-by or --blocks" },
            { ["link", "--repo", S, "--issue", "701", "--blocked-by", "701"], "link", "--issue cannot be one of its own blockers or blocked issues" },
            { ["read", "--repo", S], "read", "the following arguments are required: --issue" },
            { ["read", "--repo", S, "--issue", "701", "--blocked-by", "555"], "read", "unrecognized arguments: --blocked-by 555" },
            { ["frobnicate"], null, "argument command: invalid choice: 'frobnicate' (choose from create, link, read)" },
            { [], null, "the following arguments are required: command" },
        };
    }

    public void Dispose() => world.Dispose();

    [Theory]
    [MemberData(nameof(Rows))]
    public async Task UsageErrorsExit2AndCallNoGh(string[] argv, string? command, string detail)
    {
        var body = world.BodyFile;
        var withBody = argv.Select(token => token.StartsWith("BODY", StringComparison.Ordinal) ? body + token["BODY".Length..] : token).ToArray();
        var expected = detail.Replace("BODY", body, StringComparison.Ordinal);

        var (exit, line) = await world.RunAsync(gh, withBody);

        Assert.Equal(2, exit);
        Assert.Equal("error", Str(line, "verdict"));
        Assert.Equal("usage", Str(line, "error"));
        Assert.Equal(command, Str(line, "command"));
        Assert.Equal(expected, Str(line, "detail"));
        Assert.Empty(gh.Calls);
    }
}
