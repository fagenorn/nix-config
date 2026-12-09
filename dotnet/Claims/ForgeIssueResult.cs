using global::System.Numerics;

namespace AgentTools.Claims;

/// <summary>The thirteen keys of one forge-issue answer; a list is null where the verdict could not know it.</summary>
public sealed record ForgeIssueResult(
    string? Command,
    string? Repo,
    BigInteger? Issue,
    string Verdict,
    IReadOnlyList<string>? BlockedBy,
    IReadOnlyDictionary<string, string>? BlockedByStates,
    IReadOnlyList<string>? Blocks,
    IReadOnlyList<BigInteger>? MissingBlockedBy,
    IReadOnlyList<BigInteger>? MissingBlocks,
    IReadOnlyList<string>? UnexpectedBlockedBy,
    IReadOnlyList<string>? UnexpectedBlocks,
    string? Error,
    string? Detail)
{
    public static ForgeIssueResult Failure(string? command, string? repo, BigInteger? issue, string error, string detail) =>
        new(command, repo, issue, "error", null, null, null, null, null, null, null, error, detail);
}

public sealed record ForgeIssueOutcome(ForgeIssueResult Result, int Exit);

public static class ForgeIssueExit
{
    public const int Ok = 0;
    public const int ForgeError = 1;
    public const int Usage = 2;
}
