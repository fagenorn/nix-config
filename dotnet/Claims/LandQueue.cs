using global::System.Globalization;
using global::System.Numerics;
using AgentTools.System;

namespace AgentTools.Claims;

/// <summary>D12, ADR-claims-012 and ADR-claims-013: one waiter's view of the waiters of a branch, and its own registration among
/// them. A registration is the ref <c>refs/agent-locks/land-wait/&lt;branch&gt;/&lt;since&gt;-&lt;pr&gt;-&lt;beat&gt;</c> at the waiter's
/// sha, and the waiters are ordered by the forge's clock alone, never a host's. A landing that freed the lock to sync keeps its
/// place by a return registration, which counts like a waiter's. Every deletion is by compare-and-swap, and nothing here grants
/// the lock.</summary>
public sealed class LandQueue(ForgeLand land, Forge forge, ILandClock clock, string slug, string branch, Func<CancellationToken, Task<string>> node)
{
    private readonly string prefix = ForgeLand.WaitPrefixOf(branch);

    private (string Ref, string Oid)? mine; // the caller's registration
    private List<(string Ref, string Oid)> ghosts = []; // its pull request's, found by the first read
    private string sha = "";
    private BigInteger now;
    private double beaten;
    private bool returning; // the first read found a return registration of the caller's pull request, to delete when it holds the lock; its priority is the poll's live one
    private IReadOnlyList<BigInteger> ahead = [];
    private IReadOnlyDictionary<BigInteger, BigInteger> returns = new Dictionary<BigInteger, BigInteger>();

    /// <summary>The caller's place: the <c>since</c> it registers with and its pull request; null before the first look.</summary>
    public (BigInteger Since, BigInteger Pr)? Key { get; private set; }

    /// <summary>The forge's clock, in seconds, as the last look read it.</summary>
    public BigInteger Now => now;

    /// <summary>One more than the waiters ahead; null while the queue cannot be read.</summary>
    public int? Position { get; private set; }

    /// <summary>The pull requests ahead of the caller, the first in line first.</summary>
    public IReadOnlyList<BigInteger> Ahead => ahead;

    /// <summary>ADR-claims-013: a live return registration ahead of the caller, its pull request to the seconds until it lapses or expires.</summary>
    public IReadOnlyDictionary<BigInteger, BigInteger> Returns => returns;

    /// <summary>One poll: reads the forge's clock and the registrations, and orders them.</summary>
    public async Task LookAsync(BigInteger pr, string sha, CancellationToken cancellationToken)
    {
        this.sha = sha;
        now = new BigInteger((await forge.ServerNowAsync(cancellationToken)).ToUnixTimeSeconds());
        var listed = await land.ReadWaitersAsync(slug, branch, cancellationToken);
        var live = listed.Where(waiter => -ForgeLand.QueueSkew <= now - waiter.Beat && now - waiter.Beat <= ForgeLand.QueueLive).ToList();
        var (regs, freed) = await land.ReadReturnsAsync(slug, branch, cancellationToken);
        var freedAt = new Dictionary<BigInteger, BigInteger>();
        foreach (var time in freed)
        {
            freedAt[time.Pr] = time.Beat;
        }

        var wake = new Dictionary<BigInteger, BigInteger>(); // a live return registration's pull request: seconds until it lapses or expires
        foreach (var registration in regs)
        {
            if (freedAt.TryGetValue(registration.Pr, out var when)
                && -ForgeLand.QueueSkew <= now - registration.Beat && now - registration.Beat <= ForgeLand.LeaseLapse
                && -ForgeLand.QueueSkew <= now - when && now - when < ForgeLand.HoldBound)
            {
                live.Add(registration);
                wake[registration.Pr] = BigInteger.Min(
                    BigInteger.Min(wake.GetValueOrDefault(registration.Pr, ForgeLand.HoldBound), registration.Beat + ForgeLand.LeaseLapse + 1 - now),
                    when + ForgeLand.HoldBound - now);
            }
        }

        if (Key is not { } key || key.Pr != pr)
        {
            // The place a wait of this pull request left behind is adopted, the return registration of a landing that freed
            // the lock to sync included; what it left is deleted when this wait ends, and until then only what this process created.
            var own = live.Where(waiter => waiter.Pr == pr).Select(waiter => waiter.Since).ToList();
            Key = (own.Count > 0 ? own.Min() : now, pr);
            ghosts = [.. listed.Where(waiter => waiter.Pr == pr && (mine is null || waiter.Ref != mine.Value.Ref)).Select(waiter => (waiter.Ref, waiter.Oid))];
            returning = regs.Any(registration => registration.Pr == pr);
        }

        var place = new Dictionary<BigInteger, BigInteger>();
        foreach (var waiter in listed.Concat(regs))
        {
            if (waiter.Pr == pr)
            {
                continue;
            }

            var isReturn = regs.Contains(waiter);
            if (live.Contains(waiter))
            {
                place[waiter.Pr] = BigInteger.Min(waiter.Since, place.GetValueOrDefault(waiter.Pr, waiter.Since));
            }
            else if (!(isReturn && -ForgeLand.QueueSkew <= now - waiter.Beat && now - waiter.Beat <= ForgeLand.LeaseLapse && !freedAt.ContainsKey(waiter.Pr)))
            {
                await DropAsync(waiter.Ref, waiter.Oid, cancellationToken); // a return registration whose free time is not written yet is left
                if (isReturn && !wake.ContainsKey(waiter.Pr))
                {
                    foreach (var time in freed.Where(time => time.Pr == waiter.Pr))
                    {
                        await DropAsync(time.Ref, time.Oid, cancellationToken);
                    }
                }
            }
        }

        foreach (var time in freed)
        {
            if (time.Pr != pr && !regs.Any(registration => registration.Pr == time.Pr) && now - time.Beat > ForgeLand.LeaseLapse)
            {
                await DropAsync(time.Ref, time.Oid, cancellationToken);
            }
        }

        // The forge's clock counts whole seconds: on the same <since> a pull request with a live return registration is ahead of
        // one without (it asked first, before the other registered), and the smaller number goes first otherwise.
        (BigInteger Since, int Return, BigInteger Pr) Order(BigInteger number) => (place[number], wake.ContainsKey(number) ? 0 : 1, number);

        var self = (Key!.Value.Since, wake.ContainsKey(pr) ? 0 : 1, pr); // only a live return registration asks first, as the poll reads it
        var queue = place.Keys.Where(number => Order(number).CompareTo(self) < 0).OrderBy(Order).ToList();
        while (queue.Count > 0 && !await ForgeMarkers.PullOpenAsync(forge, slug, queue[0], cancellationToken))
        {
            foreach (var waiter in listed.Concat(regs).Concat(freed))
            {
                if (waiter.Pr == queue[0] && (live.Contains(waiter) || freed.Contains(waiter)))
                {
                    await DropAsync(waiter.Ref, waiter.Oid, cancellationToken);
                }
            }

            queue.RemoveAt(0);
        }

        (ahead, Position) = (queue, queue.Count + 1);
        returns = queue.Where(wake.ContainsKey).ToDictionary(number => number, number => wake[number]);
    }

    /// <summary>A read of the queue failed: until one succeeds the caller is not ordered.</summary>
    public void Lost() => (ahead, Position, returns) = ([], null, new Dictionary<BigInteger, BigInteger>());

    /// <summary>The caller holds the lock: deletes its return registration and its free time, which ends the keeper.</summary>
    public async Task GiveUpReturnAsync(CancellationToken cancellationToken)
    {
        if (!returning || Key is not { } key)
        {
            return;
        }

        var (regs, freed) = await land.ReadReturnsAsync(slug, branch, cancellationToken);
        foreach (var waiter in regs.Concat(freed).Where(waiter => waiter.Pr == key.Pr))
        {
            await DropAsync(waiter.Ref, waiter.Oid, cancellationToken);
        }

        returning = false;
    }

    /// <summary>The poll <see cref="LookAsync"/> read did not give the caller the lock: registers it, or refreshes the registration
    /// when it is <see cref="ForgeLand.QueueRefresh"/> seconds old on the land clock.</summary>
    public async Task StayAsync(CancellationToken cancellationToken)
    {
        if (Key is not { } key || (mine is not null && clock.Now - beaten < ForgeLand.QueueRefresh))
        {
            return;
        }

        var name = string.Create(CultureInfo.InvariantCulture, $"{prefix}{key.Since}-{key.Pr}-{now}");
        var old = mine;
        if (old is null || old.Value.Ref != name)
        {
            if (!await ForgeMarkers.CreateRefAsync(forge, slug, name, sha, cancellationToken))
            {
                return; // refused: the name is another wait's of this pull request in the same second, and the registration kept stands
            }

            mine = (name, sha);
            if (old is { } replaced)
            {
                await DropAsync(replaced.Ref, replaced.Oid, cancellationToken);
            }
        }

        beaten = clock.Now;
    }

    /// <summary>Deletes the caller's registrations; one that cannot be deleted dies by itself.</summary>
    public async Task LeaveAsync(CancellationToken cancellationToken)
    {
        var gone = mine is { } own ? [.. ghosts, own] : ghosts;
        (mine, ghosts) = (null, []);
        foreach (var (reference, oid) in gone)
        {
            try
            {
                await DropAsync(reference, oid, cancellationToken);
            }
            catch (ForgeError)
            {
            }
        }
    }

    // Deletes a registration by compare-and-swap; one that changed or is gone is left alone.
    private async Task DropAsync(string reference, string oid, CancellationToken cancellationToken) =>
        await ForgeMarkers.CasRefAsync(forge, slug, await node(cancellationToken), reference, oid, ForgeMarkers.ZeroOid, cancellationToken);
}
