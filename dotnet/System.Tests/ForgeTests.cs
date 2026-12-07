using global::System.Numerics;
using global::System.Text.Json;
using Microsoft.Extensions.Logging.Abstractions;
using Xunit;

namespace AgentTools.System.Tests;

public sealed class ForgeTests
{
    private static readonly string[] IssueRead = ["api", "repos/o/r/issues/5"];

    private readonly InMemoryGh gh = new();
    private readonly Forge forge;

    public ForgeTests()
    {
        forge = new Forge(gh, NullLogger<Forge>.Instance);
    }

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    private static async Task<ForgeError> Failure(Func<Task> call) => await Assert.ThrowsAsync<ForgeError>(call);

    [Fact]
    public async Task GetParsesTheJsonOfOneApiRead()
    {
        gh.Respond(IssueRead, stdout: "{\"number\": 5}");

        var answer = await forge.GetAsync("repos/o/r/issues/5", Token);

        Assert.Equal(5, answer.GetProperty("number").GetInt64());
        Assert.Equal(new[] { IssueRead }, gh.Calls);
    }

    [Fact]
    public async Task PagesReadsThePaginatedSlurp()
    {
        gh.Respond(["api", "--paginate", "--slurp", "repos/o/r/issues"], stdout: "[[1],[2]]");

        var pages = await forge.PagesAsync("repos/o/r/issues", Token);

        Assert.Equal(2, pages.Count);
    }

    [Fact]
    public async Task APagesAnswerThatIsNotAnArrayIsPayloadInvalid()
    {
        gh.Respond(["api", "--paginate", "--slurp", "p"], stdout: "{\"a\":1}");

        var error = await Failure(() => forge.PagesAsync("p", Token));

        Assert.Equal("payload_invalid", error.Code);
        Assert.Equal("paginated listing is not an array of pages", error.Detail);
    }

    [Fact]
    public async Task StdoutThatIsNotJsonIsPayloadInvalid()
    {
        gh.Respond(IssueRead, stdout: "nope");

        var error = await Failure(() => forge.GetAsync("repos/o/r/issues/5", Token));

        Assert.Equal("payload_invalid", error.Code);
        Assert.Equal("stdout is not JSON", error.Detail);
    }

    [Fact]
    public async Task AFailedCallIsGhFailedWithTheTrimmedStderr()
    {
        gh.Respond(IssueRead, exit: 1, stderr: "  gh: Not Found (HTTP 404)\n");

        var error = await Failure(() => forge.GetAsync("repos/o/r/issues/5", Token));

        Assert.Equal("gh_failed", error.Code);
        Assert.Equal("gh: Not Found (HTTP 404)", error.Detail);
    }

    [Fact]
    public async Task ATimedOutCallIsGhTimeoutNamingTheArgv()
    {
        gh.TimeOut(IssueRead);

        var error = await Failure(() => forge.GetAsync("repos/o/r/issues/5", Token));

        Assert.Equal("gh_timeout", error.Code);
        Assert.Equal("api repos/o/r/issues/5", error.Detail);
    }

    [Fact]
    public async Task ACancelledCallIsNotAForgeError()
    {
        gh.Respond(IssueRead, stdout: "{}");
        using var source = new CancellationTokenSource();
        await source.CancelAsync();

        await Assert.ThrowsAnyAsync<OperationCanceledException>(() => forge.GetAsync("repos/o/r/issues/5", source.Token));

        Assert.Empty(gh.Calls);
    }

    [Fact]
    public async Task AnUnstartableGhIsGhMissing()
    {
        gh.Unstartable = true;

        var error = await Failure(() => forge.GetAsync("repos/o/r/issues/5", Token));

        Assert.Equal("gh_missing", error.Code);
        Assert.Equal("gh: not found", error.Detail);
    }

    [Fact]
    public async Task CreateIssuePostsTheTitleBodyAndLabelsAsFields()
    {
        gh.Respond(
            ["api", "-X", "POST", "repos/o/r/issues", "-f", "title=T", "-f", "body=B", "-f", "labels[]=a", "-f", "labels[]=b"],
            stdout: "{\"number\": 701}");

        var number = await forge.CreateIssueAsync("o/r", "T", "B", ["a", "b"], Token);

        Assert.Equal(new BigInteger(701), number);
    }

    [Fact]
    public async Task ACreatedNumberBeyondInt64IsKept()
    {
        gh.Respond(
            ["api", "-X", "POST", "repos/o/r/issues", "-f", "title=T", "-f", "body=B"],
            stdout: "{\"number\": 9223372036854775808}");

        var number = await forge.CreateIssueAsync("o/r", "T", "B", [], Token);

        Assert.Equal(BigInteger.Parse("9223372036854775808"), number);
    }

    [Theory]
    [InlineData("{\"number\":\"701\"}")]
    [InlineData("{\"number\":true}")]
    [InlineData("{\"number\":701.0}")]
    [InlineData("[]")]
    public async Task ACreatedIssueWithoutAnIntegerNumberIsPayloadInvalid(string stdout)
    {
        gh.Respond(["api", "-X", "POST", "repos/o/r/issues", "-f", "title=T", "-f", "body=B"], stdout: stdout);

        var error = await Failure(() => forge.CreateIssueAsync("o/r", "T", "B", [], Token));

        Assert.Equal("payload_invalid", error.Code);
        Assert.Equal("created issue has no number", error.Detail);
    }

    [Fact]
    public async Task AddBlockedByPostsTheDatabaseIdAsATypedField()
    {
        gh.Respond(
            ["api", "--method", "POST", "repos/o/r/issues/701/dependencies/blocked_by", "-F", "issue_id=6170576511"],
            stdout: "");

        await forge.AddBlockedByAsync("o/r", new BigInteger(701), new BigInteger(6170576511), Token);

        Assert.Single(gh.Calls);
    }

    [Fact]
    public async Task DeleteCommentToleratesHttp404AndNoOtherFailure()
    {
        string[] delete = ["api", "-X", "DELETE", "repos/octo/widgets/issues/comments/5"];

        gh.Respond(delete, exit: 1, stderr: "gh: Not Found (HTTP 404)");
        await forge.DeleteCommentAsync("octo/widgets", new BigInteger(5), Token);

        gh.Respond(delete, exit: 1, stderr: "gh: Server Error (HTTP 500)");
        var error = await Failure(() => forge.DeleteCommentAsync("octo/widgets", new BigInteger(5), Token));

        Assert.Equal("gh_failed", error.Code);
        Assert.Equal(new[] { delete, delete }, gh.Calls);
    }

    [Fact]
    public async Task TheServerNowIsTheRateLimitDateHeaderAndAn5xxIsTransient()
    {
        string[] rateLimit = ["api", "--include", "rate_limit"];
        gh.Respond(
            rateLimit,
            stdout: "HTTP/2.0 200 OK\r\nContent-Type: application/json\r\nDate: Wed, 02 Dec 2026 10:30:15 GMT\r\n\r\n{\"rate\":{}}");

        var now = await forge.ServerNowAsync(Token);

        Assert.Equal(new DateTimeOffset(2026, 12, 2, 10, 30, 15, TimeSpan.Zero), now);
        Assert.Equal(TimeSpan.Zero, now.Offset);

        gh.Respond(rateLimit, exit: 1, stderr: "gh: Bad Gateway (HTTP 502)");
        var transient = await Failure(() => forge.ServerNowAsync(Token));
        Assert.Equal("gh_failed", transient.Code);
        Assert.True(transient.Transient);

        gh.Respond(rateLimit, exit: 1, stderr: "gh: Not Found (HTTP 404)");
        var permanent = await Failure(() => forge.ServerNowAsync(Token));
        Assert.Equal("gh_failed", permanent.Code);
        Assert.False(permanent.Transient);
    }

    [Fact]
    public async Task AnUnreadableDateHeaderIsPayloadInvalid()
    {
        gh.Respond(["api", "--include", "rate_limit"], stdout: "HTTP/2.0 200 OK\r\nContent-Type: x\r\n\r\n{}");

        var error = await Failure(() => forge.ServerNowAsync(Token));

        Assert.Equal("payload_invalid", error.Code);
        Assert.Equal("no readable Date header", error.Detail);
    }

    [Theory]
    [InlineData("10:30:15")]
    [InlineData("Wed, 02 Dec 2026")]
    [InlineData("Dec 2026 10:30:15 GMT")]
    public async Task ADateHeaderWithoutACompleteDateAndTimeIsPayloadInvalid(string date)
    {
        // A time alone would take the day from the host's clock, which must never decide a claim's staleness.
        gh.Respond(["api", "--include", "rate_limit"], stdout: $"HTTP/2.0 200 OK\r\nDate: {date}\r\n\r\n{{}}");

        var error = await Failure(() => forge.ServerNowAsync(Token));

        Assert.Equal("payload_invalid", error.Code);
        Assert.Equal("no readable Date header", error.Detail);
    }

    [Fact]
    public async Task ATimedOutCallAndAConnectionFailureAreTransient()
    {
        gh.TimeOut(IssueRead);
        Assert.True((await Failure(() => forge.GetAsync("repos/o/r/issues/5", Token))).Transient);

        gh.Respond(IssueRead, exit: 1, stderr: "error connecting to api.github.com");
        Assert.True((await Failure(() => forge.GetAsync("repos/o/r/issues/5", Token))).Transient);
    }

    [Fact]
    public async Task LabelCallsUseForgeApisArgvAndToleratesTheirAllowedStatus()
    {
        string[] create = ["api", "-X", "POST", "repos/o/r/labels", "-f", "name=in progress", "-f", "color=ededed"];
        gh.Respond(create, exit: 1, stderr: "gh: Validation Failed (HTTP 422)");
        await forge.EnsureLabelAsync("o/r", "in progress", "ededed", Token);

        string[] add = ["api", "-X", "POST", "repos/o/r/issues/5/labels", "-f", "labels[]=in progress"];
        gh.Respond(add, stdout: "[]");
        await forge.AddLabelAsync("o/r", new BigInteger(5), "in progress", Token);

        string[] remove = ["api", "-X", "DELETE", "repos/o/r/issues/5/labels/in%20progress%2Fx"];
        gh.Respond(remove, exit: 1, stderr: "gh: Not Found (HTTP 404)");
        await forge.RemoveLabelAsync("o/r", new BigInteger(5), "in progress/x", Token);

        Assert.Equal(new[] { create, add, remove }, gh.Calls);
    }

    [Fact]
    public async Task GraphQlPassesTheQueryAndEachVariableAsAField()
    {
        gh.Respond(["api", "graphql", "-f", "query=q", "-f", "owner=o", "-f", "name=r"], stdout: "{\"data\":{}}");

        var answer = await forge.GraphQlAsync(
            "q",
            [new KeyValuePair<string, string>("owner", "o"), new KeyValuePair<string, string>("name", "r")],
            Token);

        Assert.Equal(JsonValueKind.Object, answer.GetProperty("data").ValueKind);
    }

    [Fact]
    public async Task GraphQlPassesATypedVariableAsAnFField()
    {
        gh.Respond(["api", "graphql", "-f", "query=q", "-f", "owner=o", "-f", "name=r", "-F", "number=12"], stdout: "{\"data\":{}}");

        var answer = await forge.GraphQlAsync(
            "q",
            [new KeyValuePair<string, string>("owner", "o"), new KeyValuePair<string, string>("name", "r")],
            [new KeyValuePair<string, string>("number", "12")],
            Token);

        Assert.Equal(JsonValueKind.Object, answer.GetProperty("data").ValueKind);
    }

    [Fact]
    public async Task AnAllowingReadReturnsNullOnAnAllowedStatusAndFailsOnOthers()
    {
        string[] read = ["api", "repos/o/r/git/ref/x"];

        gh.Respond(read, stdout: "{\"ref\":\"x\"}");
        Assert.Equal("x", (await forge.GetAllowingAsync("repos/o/r/git/ref/x", [404], Token))?.GetProperty("ref").GetString());

        gh.Respond(read, exit: 1, stderr: "gh: Not Found (HTTP 404)");
        Assert.Null(await forge.GetAllowingAsync("repos/o/r/git/ref/x", [404], Token));

        gh.Respond(read, exit: 1, stderr: "gh: Forbidden (HTTP 403)");
        var error = await Failure(() => forge.GetAllowingAsync("repos/o/r/git/ref/x", [404], Token));
        Assert.Equal("gh_failed", error.Code);
    }

    [Fact]
    public async Task AnAllowingPostReportsWhetherGhExitedZero()
    {
        string[] post = ["api", "-X", "POST", "repos/o/r/git/refs", "-f", "ref=r", "-f", "sha=s"];
        KeyValuePair<string, string>[] fields = [new("ref", "r"), new("sha", "s")];

        gh.Respond(post, stdout: "{}");
        Assert.True(await forge.PostAllowingAsync("repos/o/r/git/refs", fields, [422], Token));

        gh.Respond(post, exit: 1, stderr: "gh: Unprocessable Entity (HTTP 422)");
        Assert.False(await forge.PostAllowingAsync("repos/o/r/git/refs", fields, [422], Token));

        gh.Respond(post, exit: 1, stderr: "gh: Server Error (HTTP 500)");
        var error = await Failure(() => forge.PostAllowingAsync("repos/o/r/git/refs", fields, [422], Token));
        Assert.Equal("gh_failed", error.Code);
    }

    [Fact]
    public async Task AJqReadReturnsTheRawStdout()
    {
        gh.Respond(["api", "repos/o/r", "--jq", ".node_id"], stdout: "R_abc\n");

        Assert.Equal("R_abc\n", await forge.JqAsync("repos/o/r", ".node_id", Token));
    }

    [Fact]
    public void ADetailIsCutTo240Characters()
    {
        var plain = new ForgeError("c", new string('x', 300));
        var emoji = new ForgeError("c", string.Concat(Enumerable.Repeat("\U0001F600", 300)));

        Assert.Equal(240, plain.Detail.Length);
        Assert.Equal(480, emoji.Detail.Length);
        Assert.Equal(240, emoji.Detail.EnumerateRunes().Count());
        Assert.Equal("c", new ForgeError("c").Message);
        Assert.Equal("c: d", new ForgeError("c", "d").Message);
    }

    [Fact]
    public async Task ATransportFailureIsTransientAndARefusalIsNot()
    {
        const string lie = "Something went wrong while executing your query. This may be the result of a timeout, or it could be a GitHub bug.";

        gh.Respond(IssueRead, exit: 1, stderr: "gh: Bad Gateway (HTTP 502)");
        var bad = await Failure(() => forge.GetAsync("repos/o/r/issues/5", Token));
        gh.Respond(IssueRead, exit: 1, stderr: "gh: Unprocessable Entity (HTTP 422)");
        var refused = await Failure(() => forge.GetAsync("repos/o/r/issues/5", Token));
        gh.Respond(IssueRead, exit: 1, stderr: lie);
        var lied = await Failure(() => forge.GetAsync("repos/o/r/issues/5", Token));
        gh.TimeOut(IssueRead);
        var timedOut = await Failure(() => forge.GetAsync("repos/o/r/issues/5", Token));

        Assert.Equal("gh_failed", bad.Code);
        Assert.True(bad.Transient);
        Assert.False(refused.Transient);
        Assert.False(lied.Transient);
        Assert.Equal("gh_timeout", timedOut.Code);
        Assert.True(timedOut.Transient);
        Assert.True(new ForgeError("gh_timeout").Transient);
        Assert.False(new ForgeError("gh_failed").Transient);
        Assert.False(new ForgeError("gh_missing").Transient);
        Assert.False(new ForgeError("payload_invalid").Transient);
        Assert.True(new ForgeError("gh_failed", "", transient: true).Transient);
        Assert.False(new ForgeError("gh_timeout", "", transient: false).Transient);
    }

    [Fact]
    public async Task AnUnregisteredCallFailsLoudly()
    {
        var error = await Failure(() => forge.GetAsync("x", Token));

        Assert.Equal("gh_failed", error.Code);
        Assert.StartsWith("unregistered gh call: api", error.Detail);
    }
}
