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
    bool? LabelRemoved = null);

public sealed record ForgeClaimOutcome(ForgeClaimResult Result, int Exit);

public static class ForgeClaimExit
{
    public const int Ok = 0;
    public const int ForgeError = 1;
    public const int Usage = 2;
    public const int Contended = 3;
}
