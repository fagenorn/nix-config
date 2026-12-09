using AgentTools.Claims;
using Xunit;

namespace AgentTools.Claims.Tests;

/// <summary>The pure takeover rules of <c>claim_takeover</c> over a host: <c>qualifies</c> needs the host to read the
/// holder's session gone, <c>handover_eligible</c> needs no reading. Of the <c>ReadingTest</c> of the removed Python test_forge_claims_takeover it ports
/// <c>test_the_sprint_pattern_is_the_consoles</c> (TheSprintPatternIsSixteenLowercaseHex; the .NET console holds no pattern of its own, so the Python's
/// comparison with the console's becomes the rows of the form the console gives a sprint id) and <c>test_qualifies_needs_every_condition</c>
/// (QualifiesNeedsEveryCondition, the old-shape rows in OldShapeNeedsTheStalenessJudge).</summary>
public sealed class ClaimTakeoverTests
{
    private const string Sprint = "0123456789abcdef";
    private const string Caller = "caller-1";

    private static readonly IReadOnlyDictionary<string, string> Environment = new Dictionary<string, string>
    {
        ["CLAUDE_CODE_SESSION_ID"] = Caller,
        ["CONSOLE_SPRINT_ID"] = Sprint,
    };

    private static Marker Claim(string host, params KeyValuePair<string, string>[] fields) =>
        new(
            12,
            "claim",
            [KeyValuePair.Create("issue", "7"), KeyValuePair.Create("holder", $"{host}/session-other"), KeyValuePair.Create("sprint", Sprint), .. fields],
            "",
            DateTimeOffset.UnixEpoch);

    [Fact]
    public void AProductionHostThatCanProveNothingNeverQualifiesAClaimButAGoneReadingDoes()
    {
        // A liveness that can prove nothing: the session reads unreadable.
        var production = new ClaimHost(name => Environment.GetValueOrDefault(name), new StubLiveness());
        var fake = new FakeHost(production.ThisHost, SessionReading.Gone);

        var live = Claim(
            production.ThisHost,
            KeyValuePair.Create("session", "other-1"),
            KeyValuePair.Create("pid", "4242"),
            KeyValuePair.Create("pstart", "99"));
        var parked = Claim(production.ThisHost, KeyValuePair.Create("stopped", "plan-blocked"));

        Assert.True(ClaimTakeover.Qualifies(live, fake));
        Assert.False(ClaimTakeover.Qualifies(live, production));
        Assert.True(ClaimTakeover.HandoverEligible(parked, fake));
        Assert.True(ClaimTakeover.HandoverEligible(parked, production));
    }

    [Fact]
    public void ADefaultReadingProvesNothingSoItNeverAuthorisesATakeover()
    {
        Assert.Equal(SessionReading.Unreadable, default(SessionReading));
        var live = Claim(
            "anyhost",
            KeyValuePair.Create("session", "other-1"),
            KeyValuePair.Create("pid", "4242"),
            KeyValuePair.Create("pstart", "99"));

        Assert.False(ClaimTakeover.Qualifies(live, new FakeHost("anyhost", default)));
    }

    private const string Dead = "0d0d0d0d-dead";
    private const string Host = "eleven-m5";

    private static readonly KeyValuePair<string, string>[] Full =
        [KeyValuePair.Create("session", Dead), KeyValuePair.Create("sprint", Sprint), KeyValuePair.Create("pid", "2165"), KeyValuePair.Create("pstart", "976")];

    // A claim of eleven-m5/session-dead with these fields (the last of a key wins over the defaults).
    private static Marker Of(params KeyValuePair<string, string>[] fields) =>
        new(5, "claim", [KeyValuePair.Create("issue", "7"), KeyValuePair.Create("holder", $"{Host}/session-dead"), .. fields], "", DateTimeOffset.UnixEpoch);

    private static KeyValuePair<string, string>[] With(string key, string value) =>
        [.. Full.Select(pair => pair.Key == key ? KeyValuePair.Create(key, value) : pair)];

    private static KeyValuePair<string, string>[] Without(params string[] keys) => [.. Full.Where(pair => !keys.Contains(pair.Key))];

    private sealed class Reads(SessionReading reading) : IClaimHost
    {
        private readonly FakeHost inner = new(Host, reading);

        public required IReadOnlyDictionary<string, string> Taker { get; init; }

        public string HostName { get; init; } = Host;

        public List<(string? Session, string Caller, long? Pid, string? Start)> Calls { get; } = [];

        public string ThisHost => HostName;

        public IReadOnlyDictionary<string, string> Identity() => Taker;

        public IReadOnlyDictionary<string, string> ProcessFields(string? holder) => inner.ProcessFields(holder);

        public SessionReading SessionReading(string? session, string caller, long? pid, string? start)
        {
            Calls.Add((session, caller, pid, start));
            return reading;
        }

        public WorktreeReport WorktreeReport(string slug, string? branch) => inner.WorktreeReport(slug, branch);

        public bool WorktreeHeld(string? worktree, string caller) => inner.WorktreeHeld(worktree, caller);
    }

    private static Dictionary<string, string> Taker(string? session = "0e0e0e0e-taker", string? sprint = Sprint)
    {
        var identity = new Dictionary<string, string>();
        if (session is not null)
        {
            identity["session"] = session;
        }

        if (sprint is not null)
        {
            identity["sprint"] = sprint;
        }

        return identity;
    }

    [Fact]
    public void AClaimThatQualifiesIsReadOnceWithTheCallersSessionAndTheRecordedProcess()
    {
        var host = new Reads(SessionReading.Gone) { Taker = Taker() };

        Assert.True(ClaimTakeover.Qualifies(Of(Full), host));
        Assert.Equal([(Dead, "0e0e0e0e-taker", 2165L, "976")], host.Calls);
    }

    [Theory]
    [InlineData("claim without session or process")]
    [InlineData("claim without sprint")]
    [InlineData("claim with a malformed pid")]
    [InlineData("claim with a malformed start time")]
    [InlineData("other host")]
    [InlineData("taker without session")]
    [InlineData("taker without sprint")]
    [InlineData("taker of another sprint")]
    [InlineData("same session")]
    [InlineData("reading running")]
    [InlineData("reading unreadable")]
    public void QualifiesNeedsEveryCondition(string label)
    {
        var claim = label switch
        {
            "claim without session or process" => Of(KeyValuePair.Create("sprint", Sprint)),
            "claim without sprint" => Of(Without("sprint")),
            "claim with a malformed pid" => Of(With("pid", "0")),
            "claim with a malformed start time" => Of(With("pstart", "0976")),
            _ => Of(Full),
        };
        var taker = label switch
        {
            "taker without session" => Taker(session: null),
            "taker without sprint" => Taker(sprint: null),
            "taker of another sprint" => Taker(sprint: "fedcba9876543210"),
            "same session" => Taker(session: Dead),
            _ => Taker(),
        };
        var reading = label switch
        {
            "reading running" => SessionReading.Running,
            "reading unreadable" => SessionReading.Unreadable,
            _ => SessionReading.Gone,
        };
        var host = new Reads(reading) { Taker = taker, HostName = label == "other host" ? "anis-desktop" : Host };

        Assert.False(ClaimTakeover.Qualifies(claim, host));
        if (!label.StartsWith("reading", StringComparison.Ordinal))
        {
            Assert.Empty(host.Calls); // every other condition is checked before the registry is read
        }
    }

    [Theory]
    [InlineData(false, false)]
    [InlineData(true, false)]
    [InlineData(true, true)]
    public void OldShapeNeedsTheStalenessJudge(bool judged, bool stale)
    {
        var host = new Reads(SessionReading.Gone) { Taker = Taker() };
        var oldShape = Of(KeyValuePair.Create("session", Dead), KeyValuePair.Create("sprint", Sprint));

        var qualifies = ClaimTakeover.Qualifies(oldShape, host, judged ? () => stale : null);

        Assert.Equal(judged && stale, qualifies);
        Assert.Equal([(Dead, "0e0e0e0e-taker", (long?)null, (string?)null)], host.Calls);
    }

    [Theory]
    [InlineData("0123456789abcdef", true)]
    [InlineData("fedcba9876543210", true)]
    [InlineData("0123456789ABCDEF", false)]
    [InlineData("0123456789abcde", false)]
    [InlineData("0123456789abcdef0", false)]
    [InlineData("0123456789abcdeg", false)]
    [InlineData("0123456789abcdef\n", false)]
    [InlineData("", false)]
    public void TheSprintPatternIsSixteenLowercaseHex(string text, bool expected) => Assert.Equal(expected, ClaimTakeover.IsSprint(text));

    private sealed class FakeHost(string thisHost, SessionReading reading) : IClaimHost
    {
        public string ThisHost { get; } = thisHost;

        public IReadOnlyDictionary<string, string> Identity() => new Dictionary<string, string> { ["session"] = Caller, ["sprint"] = Sprint };

        public IReadOnlyDictionary<string, string> ProcessFields(string? holder) => new Dictionary<string, string>();

        public SessionReading SessionReading(string? session, string caller, long? pid, string? start) => reading;

        public WorktreeReport WorktreeReport(string slug, string? branch) => new(null, null);

        public bool WorktreeHeld(string? worktree, string caller) => false;
    }
}
