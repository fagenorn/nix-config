using global::System.Numerics;

namespace AgentTools.Claims;

/// <summary>One forge-claim invocation, already validated: the verb and the <c>--repo</c>, <c>--issue</c> and <c>--holder</c> every verb takes.</summary>
public abstract record ForgeClaimRequest(string Command, string Repo, BigInteger Issue, string Holder);

/// <summary><c>renew</c>, recording <paramref name="Branch"/> as the claim's <c>branch</c> when given.</summary>
public sealed record RenewRequest(string Repo, BigInteger Issue, string Holder, string? Branch)
    : ForgeClaimRequest("renew", Repo, Issue, Holder);

/// <summary><c>release</c> with <paramref name="Reason"/> (the CLI's default is <c>done</c>).</summary>
public sealed record ReleaseRequest(string Repo, BigInteger Issue, string Holder, string Reason)
    : ForgeClaimRequest("release", Repo, Issue, Holder);

/// <summary><c>park</c>, recording <paramref name="Stop"/> as the claim's <c>stopped</c> field (D12).</summary>
public sealed record ParkRequest(string Repo, BigInteger Issue, string Holder, string Stop)
    : ForgeClaimRequest("park", Repo, Issue, Holder);

/// <summary><c>status</c>: reports the claim, honouring a ticked release box first; a stale claim asks nobody, and one idle for
/// 72 hours is released.</summary>
public sealed record StatusRequest(string Repo, BigInteger Issue, string Holder)
    : ForgeClaimRequest("status", Repo, Issue, Holder);

/// <summary>One <c>owner-action</c> invocation, already validated by argparse's grammar: the action (<c>post</c>, <c>end</c> or
/// <c>status</c>), the <c>--repo</c>, <c>--issue</c> and <c>--reason</c> every action takes, and what only <c>post</c> takes
/// (<c>--holder</c>, <c>--items-file</c>, <c>--questions-file</c>, <c>--clears</c>; null elsewhere). The files are named, not read.</summary>
public sealed record OwnerActionRequest(
    string Action,
    string Repo,
    BigInteger Issue,
    string Reason,
    string? Holder = null,
    string? ItemsFile = null,
    string? QuestionsFile = null,
    string? Clears = null);
