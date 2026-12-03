using global::System.Numerics;

namespace AgentTools.Claims;

/// <summary>The keys of one forge-claim answer (D8): the seven every answer carries, then the verb's own; a verb's key
/// is null where the verb does not carry it (<paramref name="LabelRemoved"/> is <c>release</c>'s).</summary>
public sealed record ForgeClaimResult(
    string Command,
    string Repo,
    BigInteger Issue,
    string Holder,
    string Verdict,
    BigInteger? CommentId,
    string? By,
    bool? LabelRemoved = null,
    StatusReport? Status = null,
    AcquireReport? Acquire = null);

/// <summary><c>status</c>'s own keys: the claims the owner released by ticking the box, the claim's latest activity as
/// <c>%Y-%m-%dT%H:%M:%SZ</c> (null when none was judged), and the stale-claim owner-action the report names.</summary>
public sealed record StatusReport(
    IReadOnlyList<BigInteger> ReleasedByOwner,
    string? ActivityAt,
    BigInteger? OwnerActionCommentId,
    bool OwnerActionPosted);

public sealed record ForgeClaimOutcome(ForgeClaimResult Result, int Exit);

public static class ForgeClaimExit
{
    public const int Ok = 0;
    public const int ForgeError = 1;
    public const int Usage = 2;
    public const int Contended = 3;
}
