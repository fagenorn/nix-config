using AgentTools.Claims;
using Xunit;

namespace AgentTools.Claims.Tests;

/// <summary>The pure takeover rules of <c>claim_takeover</c> over a host: <c>qualifies</c> needs the host to read the
/// holder's session gone, <c>handover_eligible</c> needs no reading.</summary>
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
        // No registry under this home: the caller has no running record, so the session reads unreadable.
        var production = new ClaimHost(name => Environment.GetValueOrDefault(name), new HostSystem { Home = Path.Combine(Path.GetTempPath(), "no-such-home-" + Guid.NewGuid()) });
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
