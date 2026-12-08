using global::System.Numerics;

namespace AgentTools.Claims;

/// <summary>One forge-issue invocation, already validated: <c>create</c>, <c>link</c> or <c>read</c>.</summary>
public abstract record ForgeIssueRequest(string Command, string Repo);

public sealed record CreateRequest(
    string Repo,
    string Title,
    string Body,
    IReadOnlyList<string> Labels,
    IReadOnlyList<BigInteger> BlockedBy,
    IReadOnlyList<BigInteger> Blocks) : ForgeIssueRequest("create", Repo);

public sealed record LinkRequest(
    string Repo,
    BigInteger Issue,
    IReadOnlyList<BigInteger> BlockedBy,
    IReadOnlyList<BigInteger> Blocks) : ForgeIssueRequest("link", Repo);

public sealed record ReadRequest(string Repo, BigInteger Issue) : ForgeIssueRequest("read", Repo);
