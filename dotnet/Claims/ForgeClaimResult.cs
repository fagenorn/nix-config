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

/// <summary>One question of a decision prompt as <c>owner-action status</c> reports it: the verified text, the option the
/// owner ticked (null when not exactly one) and the id of the prompt it was read from.</summary>
public sealed record OwnerActionQuestion(string Question, IReadOnlyList<string> Options, string? Chosen, BigInteger CommentId);

/// <summary>The keys of one <c>owner-action</c> answer: the seven every answer carries (its own, not the claim verbs'),
/// <paramref name="Holder"/> on a <c>post</c> that was read, a usage refusal's <paramref name="Error"/> and <paramref name="Detail"/>,
/// <paramref name="Ended"/> of an <c>end</c>, <paramref name="Items"/> of a <c>status</c> of a conflict or needs-label, and
/// <paramref name="Questions"/> with <paramref name="Decisions"/> of a <c>status</c> of a decision. A null one is not printed.</summary>
public sealed record OwnerActionResult(
    string Action,
    string Repo,
    BigInteger Issue,
    string Reason,
    string Verdict,
    BigInteger? CommentId,
    string? Holder = null,
    string? Error = null,
    string? Detail = null,
    IReadOnlyList<BigInteger>? Ended = null,
    IReadOnlyList<string>? Items = null,
    IReadOnlyList<OwnerActionQuestion>? Questions = null,
    string? Decisions = null);

public sealed record OwnerActionOutcome(OwnerActionResult Result, int Exit);
