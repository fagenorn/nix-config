using Xunit;
using static AgentTools.Claims.Tests.ForgeLandWaitTests;
using static AgentTools.Claims.Tests.ForgeLandWorld;

namespace AgentTools.Claims.Tests;

/// <summary>forge-claim <c>land acquire --wait</c>: a deadline that passes mid-poll ends the wait, whatever the lock does in the gap.
/// Ports DeadlineTest of the removed Python test_forge_land_deadline. The wait does not read its clock as often as the Python does, so the test
/// finds the reading that sizes the last sleep on a calibration run of its own, and jumps the clock at that one.</summary>
public sealed class ForgeLandDeadlineTests
{
    private static Action<double> HolderMoves(ForgeLandWorld world) => MoveOnce(world, 2400, C); // so no idle takeover fires before the bound

    [Fact]
    public async Task ADeadlineThatPassesBetweenTheCheckAndTheSleepTimesOutWithoutALatePoll()
    {
        var calibrated = Prepare(B);
        var calibration = new FakeLandClock(HolderMoves(calibrated)); // no jump: where its last sleep falls
        Assert.Equal(3, (await Wait(calibrated.Refs, calibration)).Exit);
        var readingBeforeLastSleep = calibration.ReadsBeforeSleep[^1]; // the reading that sizes that sleep

        var world = Prepare(B);
        var clock = new FakeLandClock(HolderMoves(world), readingBeforeLastSleep, () => world.Refs.Set(Ref, null)); // the holder lets go in the gap

        var (exit, answer) = await Wait(world.Refs, clock);

        Assert.True(clock.Now - FakeLandClock.Start > 3000, "the jump fell before the last sleep");
        Assert.Equal((3, "land-contended", 3005), (exit, answer["verdict"]!.GetValue<string>(), answer["waited_s"]!.GetValue<int>()));
        Assert.DoesNotContain(world.Calls, call => IsCreate(call) && call.Contains("ref=" + Ref)); // the poll at the bound is not made: no create of the free lock after it
        Assert.Empty(Swaps(world));
        Assert.Empty(world.Refs.Refs());
    }
}
