using global::System.Text.Json.Nodes;
using Xunit;
using static AgentTools.Claims.Tests.ForgeLandWaitTests;
using static AgentTools.Claims.Tests.ForgeLandWorld;

namespace AgentTools.Claims.Tests;

/// <summary>forge-claim <c>land acquire --wait</c> and the leases of the holder (D13): the first in line takes over a lock whose
/// holder's lease stopped beating, and no other waiter does. Ports the takeover cases of LeaseTest of the removed Python test_forge_land_lease
/// on a <see cref="FakeLandClock"/> and a forge clock that follows it. The caller is pull request 11 at A; 12 holds the lock at B.</summary>
public sealed class ForgeLandLeaseTakeoverTests
{
    private const string Waiting = "refs/agent-locks/land-wait/main/";
    private const string Leasing = "refs/agent-locks/land-lease/main/";

    // The forge's clock, in seconds, when the test begins: 2026-11-06T10:00:00Z.
    private const long Epoch = 1793959200;

    private static void ForgeTime(ForgeLandWorld world, double seconds) =>
        world.Refs.Scripted.Respond(ForgeClaimWorld.Now, stdout: $"HTTP/2.0 200 OK\r\nDate: {DateTimeOffset.FromUnixTimeSeconds(Epoch + (long)seconds):R}\r\n\r\n{{}}");

    private static void Open(ForgeLandWorld world, int pr) =>
        world.Refs.Scripted.Respond(["api", $"repos/{Slug}/pulls/{pr}"], stdout: new JsonObject { ["number"] = pr, ["state"] = "open" }.ToJsonString());

    private static IEnumerable<string> Named(ForgeLandWorld world, string prefix) =>
        world.Refs.Refs().Keys.Where(name => name.StartsWith(prefix, StringComparison.Ordinal));

    [Fact]
    public async Task TheFirstInLineTakesOverALeaseWhoseBeatsStoppedForThreeMinutes()
    {
        var world = Prepare(B);
        ForgeTime(world, 0);
        world.Refs.Set($"{Leasing}{Epoch - 300}-12-{Epoch - 181}", B); // its last beat was 181 s before the forge's clock

        var (exit, answer) = await Wait(world.Refs, new FakeLandClock(), null, "--lease");

        Assert.Equal((0, "acquired", "lapsed", 0, 1), (exit, answer["verdict"]!.GetValue<string>(), answer["took_over"]!.GetValue<string>(), answer["waited_s"]!.GetValue<int>(), answer["position"]!.GetValue<int>()));
        Assert.Equal(A, world.Refs.Refs()[Ref]);
        Assert.Single(Swaps(world), swap => swap.Contains("name=" + Ref));
        Assert.Equal([$"{Leasing}{Epoch}-11-{Epoch}"], Named(world, Leasing)); // 12's lease is deleted, the caller's own written
        Assert.Equal(A, world.Refs.Refs()[$"{Leasing}{Epoch}-11-{Epoch}"]);
        Assert.Equal(Epoch, answer["lease"]!["since"]!.GetValue<long>());

        // A waiter that is not first (13 stands ahead, beating) leaves the lock held, the lease and the lock untouched.
        var other = Prepare(B);
        var lease = $"{Leasing}{Epoch - 300}-12-{Epoch - 181}";
        other.Refs.Set(lease, B);
        other.Pulls(D, LandPull(13, sha: D));
        Open(other, 13);
        ForgeTime(other, 0);
        var registered = "";
        var clock = new FakeLandClock(
            elapsed =>
            {
                ForgeTime(other, elapsed);
                other.Refs.Set(registered, null);
                registered = $"{Waiting}{Epoch - 100}-13-{Epoch + (long)elapsed}";
                other.Refs.Set(registered, D);
                if (elapsed == 600)
                {
                    other.Refs.Set(Ref, C); // the holder moves its lock: no idle takeover before the bound
                }
            });
        other.Refs.Set(registered = $"{Waiting}{Epoch - 100}-13-{Epoch}", D);

        (exit, answer) = await Wait(other.Refs, clock);

        Assert.Equal((3, "land-contended", 2, C), (exit, answer["verdict"]!.GetValue<string>(), answer["position"]!.GetValue<int>(), answer["lock_sha"]!.GetValue<string>()));
        Assert.DoesNotContain(Swaps(other), swap => swap.Contains("name=" + Ref));
        Assert.Contains(lease, Named(other, Leasing));
    }

    [Fact]
    public async Task TheFirstInLineWakesAtTheSecondTheLeaseLapsesNotAtThePollAfter()
    {
        // The holder's last beat was at the forge's second 0, so the lease lapses at 181: the poll at 120 finds it beating and
        // sleeps the 61 s that are left, and the poll that follows takes the lock over, where the 120-second rate would wait until 240.
        var world = Prepare(B);
        ForgeTime(world, 0);
        world.Refs.Set($"{Leasing}{Epoch - 300}-12-{Epoch}", B);
        var clock = new FakeLandClock(elapsed => ForgeTime(world, elapsed));

        var (exit, answer) = await Wait(world.Refs, clock);

        Assert.Equal((0, "acquired", "lapsed", 181), (exit, answer["verdict"]!.GetValue<string>(), answer["took_over"]!.GetValue<string>(), answer["waited_s"]!.GetValue<int>()));
        Assert.Equal(A, world.Refs.Refs()[Ref]);
        Assert.Empty(Named(world, Leasing)); // the lapsed holder's lease is deleted
    }

    [Fact]
    public async Task ALeaseBeatingToTheEndIsTakenOverAsBoundAtTwoThousandFourHundredSeconds()
    {
        // The holder beats at every step, so its lease never lapses and the lock is never idle; its since is 2400 s old at the
        // poll of 2400, which takes the lock over as bound, where nothing else would before 2760 (an idle lock) or the bound.
        var world = Prepare(B);
        ForgeTime(world, 0);
        var lease = $"{Leasing}{Epoch}-12-{Epoch}";
        world.Refs.Set(lease, B);
        var clock = new FakeLandClock(elapsed =>
        {
            ForgeTime(world, elapsed);
            world.Refs.Set(lease, null);
            lease = $"{Leasing}{Epoch}-12-{Epoch + (long)elapsed}";
            world.Refs.Set(lease, B);
        });

        var (exit, answer) = await Wait(world.Refs, clock);

        Assert.Equal((0, "acquired", "bound", 2400), (exit, answer["verdict"]!.GetValue<string>(), answer["took_over"]!.GetValue<string>(), answer["waited_s"]!.GetValue<int>()));
        Assert.Equal(A, world.Refs.Refs()[Ref]);
        Assert.Empty(Named(world, Leasing));
    }

    [Fact]
    public async Task TheLeaseIsWrittenOnlyAfterTheWaitLeftTheQueue()
    {
        // The Python writes the lease of a won wait once wait_acquire has returned, so its registration is already deleted.
        var world = Prepare(B);
        ForgeTime(world, 0);
        var clock = new FakeLandClock(elapsed =>
        {
            ForgeTime(world, elapsed);
            if (elapsed == 120)
            {
                world.Refs.Set(Ref, null); // 12 lets go
            }
        });

        var (exit, answer) = await Wait(world.Refs, clock, null, "--lease");

        Assert.Equal((0, "acquired", 120), (exit, answer["verdict"]!.GetValue<string>(), answer["waited_s"]!.GetValue<int>()));
        var calls = world.Calls.Select((call, index) => (call, index)).ToList();
        var left = calls.Single(entry => IsSwap(entry.call) && entry.call.Contains("name=" + Waiting + $"{Epoch}-11-{Epoch}")).index;
        var written = calls.Single(entry => IsCreate(entry.call) && entry.call.Any(part => part.StartsWith("ref=" + Leasing, StringComparison.Ordinal))).index;
        Assert.True(left < written, "the registration is deleted before the lease is created");
    }
}
