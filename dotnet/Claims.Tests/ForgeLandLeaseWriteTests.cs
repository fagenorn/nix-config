using Xunit;
using static AgentTools.Claims.Tests.ForgeLandWorld;

namespace AgentTools.Claims.Tests;

/// <summary>forge-claim <c>land acquire --lease</c> (D13): the lease ref the holding answers write at the lock. Ports
/// the lease write of test_an_acquired_lease_is_written_moved_and_released of the removed Python test_forge_land_lease.</summary>
public sealed class ForgeLandLeaseWriteTests
{
    private const string Leases = "refs/agent-locks/land-lease/main/";

    // The forge's clock, in seconds, when the test begins: 2026-11-06T10:00:00Z.
    private const long Epoch = 1793959200;

    private static CancellationToken Token => TestContext.Current.CancellationToken;

    [Fact]
    public async Task AnAcquireWithLeaseOverAnExistingLeaseKeepsItsSinceAndReplacesIt()
    {
        var world = new ForgeLandWorld(A);
        world.Pulls(A, LandPull(11, sha: A));
        var old = $"{Leases}{Epoch - 30}-11-{Epoch - 10}";
        world.Refs.Scripted.Respond(ForgeClaimWorld.Now, stdout: "HTTP/2.0 200 OK\r\nDate: Fri, 06 Nov 2026 10:01:40 GMT\r\n\r\n{}");
        await world.Refs.Forge.PostAllowingAsync($"repos/{Slug}/git/refs", [KeyValuePair.Create("ref", old), KeyValuePair.Create("sha", A)], [], Token);

        var (exit, answer) = await world.Land("acquire", A, Token, "--lease");

        Assert.Equal((0, "already_held"), (exit, answer["verdict"]!.GetValue<string>()));
        Assert.Equal((Epoch - 30, Epoch + 100), (answer["lease"]!["since"]!.GetValue<long>(), answer["lease"]!["beat"]!.GetValue<long>()));
        Assert.Equal(
            new Dictionary<string, string> { [Ref] = A, [$"{Leases}{Epoch - 30}-11-{Epoch + 100}"] = A },
            world.Refs.Refs());
    }

    [Fact]
    public async Task AnAcquireWithLeaseMovesTheLeaseToANewHeadKeepingItsSince()
    {
        // The pull request moved on from A to B: its lease follows the lock, and only that lease is left at B.
        var world = new ForgeLandWorld(A);
        world.Pulls(A, LandPull(11, sha: A));
        world.Pulls(B, LandPull(11, sha: B));
        var old = $"{Leases}{Epoch - 30}-11-{Epoch - 10}";
        world.Refs.Scripted.Respond(ForgeClaimWorld.Now, stdout: "HTTP/2.0 200 OK\r\nDate: Fri, 06 Nov 2026 10:01:40 GMT\r\n\r\n{}");
        await world.Refs.Forge.PostAllowingAsync($"repos/{Slug}/git/refs", [KeyValuePair.Create("ref", old), KeyValuePair.Create("sha", A)], [], Token);

        var (exit, answer) = await world.Land("acquire", B, Token, "--lease");

        Assert.Equal((0, "moved"), (exit, answer["verdict"]!.GetValue<string>()));
        Assert.Equal((Epoch - 30, Epoch + 100), (answer["lease"]!["since"]!.GetValue<long>(), answer["lease"]!["beat"]!.GetValue<long>()));
        Assert.Equal(
            new Dictionary<string, string> { [Ref] = B, [$"{Leases}{Epoch - 30}-11-{Epoch + 100}"] = B },
            world.Refs.Refs());
    }
}
