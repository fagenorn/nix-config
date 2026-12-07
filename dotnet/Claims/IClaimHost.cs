namespace AgentTools.Claims;

/// <summary>The claimed worktree's path and its uncommitted paths, each null when the host cannot report it.</summary>
public sealed record WorktreeReport(string? Worktree, IReadOnlyList<string>? Uncommitted);

/// <summary>Every reading forge-claim takes of the machine it runs on (as <c>claim_takeover</c>): who the caller is, the
/// process that holds a claim, whether a holding session still runs, this host's name and the claimed worktree.</summary>
public interface IClaimHost : IHolderLiveness
{
    /// <summary>This host's short name.</summary>
    string ThisHost { get; }

    /// <summary>The caller's <c>session</c> and <c>sprint</c> ids, each only when it fits its pattern.</summary>
    IReadOnlyDictionary<string, string> Identity();

    WorktreeReport WorktreeReport(string slug, string? branch);
}
