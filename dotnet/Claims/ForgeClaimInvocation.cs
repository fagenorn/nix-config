using global::System.Numerics;

namespace AgentTools.Claims;

/// <summary>What one <c>acquire</c> invocation keeps across its tries (as <c>vars(args)</c> of the Python): the worktree
/// report read before a claim changed hands, per taken claim, and the ids of the owner-action prompts live before an
/// in-place takeover, per claim. A retry reports what was read then and runs no git command; both go when the process does.</summary>
public sealed class ForgeClaimInvocation
{
    public Dictionary<BigInteger, WorktreeReport> TakeoverReports { get; } = [];

    public Dictionary<BigInteger, IReadOnlyList<BigInteger>> HandoffPrompts { get; } = [];
}

/// <summary><c>acquire</c>, recording <paramref name="Branch"/> as the claim's <c>branch</c> when given. The tries of one
/// invocation share the request, so they share its <see cref="Invocation"/>.</summary>
public sealed record AcquireRequest(string Repo, BigInteger Issue, string Holder, string? Branch)
    : ForgeClaimRequest("acquire", Repo, Issue, Holder)
{
    public ForgeClaimInvocation Invocation { get; } = new();
}

/// <summary>What a takeover or handover found: the taken claim, its holder and branch, and the claimed worktree and its
/// uncommitted paths as the host read them (each null when it could not). <paramref name="Reason"/> is
/// <c>handover</c> for a handover and null otherwise.</summary>
public sealed record TakeoverReport(
    BigInteger Claim,
    string? Holder,
    string? Branch,
    string? Worktree,
    IReadOnlyList<string>? Uncommitted,
    string? Reason = null);

/// <summary><c>acquire</c>'s own keys: the claims the owner released by ticking the box, the claims released as abandoned, and
/// the takeover (null unless one happened).</summary>
public sealed record AcquireReport(IReadOnlyList<BigInteger> ReleasedByOwner, IReadOnlyList<BigInteger> ReleasedAbandoned, TakeoverReport? Takeover);
