using AgentTools.Claims;
using Xunit;
using static AgentTools.Claims.Tests.ForgeClaimWorld;

namespace AgentTools.Claims.Tests;

/// <summary>The production <see cref="ClaimHost"/>: holder liveness from the liveness it was given. Its worktree report is in
/// <see cref="WorktreeReportTests"/>.</summary>
public sealed class ClaimHostTests
{
    private const string Sprint = "0123456789abcdef";
    private const string Caller = "caller-1";

    private readonly Dictionary<string, string?> environment = new()
    {
        ["CLAUDE_CODE_SESSION_ID"] = Caller,
        ["CONSOLE_SPRINT_ID"] = Sprint,
    };

    private ClaimHost Host(Func<string, IReadOnlyList<string>, string?>? run = null, IHolderLiveness? liveness = null) =>
        new(liveness ?? new StubLiveness(), name => environment.GetValueOrDefault(name), run ?? ((_, _) => null));

    [Fact]
    public void TheHostAnswersHolderLivenessFromTheLivenessItWasGiven()
    {
        // Nothing is registered under the host's home: only the given liveness can answer Gone, pid 7 and held.
        var liveness = new StubLiveness { Reading = SessionReading.Gone, Fields = new Dictionary<string, string> { ["pid"] = "7" }, Held = true };
        var host = new ClaimHost(liveness, name => environment.GetValueOrDefault(name));

        Assert.Equal(SessionReading.Gone, host.SessionReading("other-1", Caller, 4242, "99"));
        Assert.Equal(new Dictionary<string, string> { ["pid"] = "7" }, host.ProcessFields(Caller));
        Assert.True(host.WorktreeHeld("/w/other", Caller));
    }

    [Fact]
    public async Task AcquireTakesOverAGoneHoldersClaimThroughAHostThatReadsItGone()
    {
        var host = Host(liveness: new StubLiveness { Reading = SessionReading.Gone, Fields = new Dictionary<string, string> { ["pid"] = "500", ["pstart"] = "1000" } });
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
}
