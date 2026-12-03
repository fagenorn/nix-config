using global::System.Net;
using global::System.Text.RegularExpressions;

namespace AgentTools.Claims;

/// <summary>The production host, as <c>agent_tools.claims.claim_takeover</c> reads this machine: the caller's identity from the
/// environment, this host's short name, the claim's process fields, whether a holding session provably no longer runs (read by
/// the <see cref="IHolderLiveness"/> it was given), the claimed worktree and whether another
/// session may run in it (three read-only git commands). Every reading that fails is unreadable, never an exception.</summary>
public sealed partial class ClaimHost : IClaimHost
{
    private readonly IHolderLiveness liveness;
    private readonly Func<string, string?> environment;
    private readonly Func<string, IReadOnlyList<string>, string?> run;

    /// <param name="liveness">What reads whether a holding session runs; the host passes its readings through.</param>
    /// <param name="environment">The caller's environment.</param>
    /// <param name="run">Runs a program for the worktree report's git commands; by default <see cref="RepositoryProgram.Run"/>.</param>
    public ClaimHost(IHolderLiveness liveness, Func<string, string?> environment, Func<string, IReadOnlyList<string>, string?>? run = null)
    {
        this.liveness = liveness;
        this.environment = environment;
        this.run = run ?? RepositoryProgram.Run;
    }

    /// <summary>The holder liveness this host was given.</summary>
    public IHolderLiveness Liveness => liveness;

    public string ThisHost => Dns.GetHostName().Split('.', 2)[0];

    public IReadOnlyDictionary<string, string> Identity()
    {
        var identity = new Dictionary<string, string>();
        if (environment(ClaimTakeover.SessionEnv) is { } session && ClaimTakeover.IsSession(session))
        {
            identity["session"] = session;
        }

        if (environment(ClaimTakeover.SprintEnv) is { } sprint && ClaimTakeover.IsSprint(sprint))
        {
            identity["sprint"] = sprint;
        }

        return identity;
    }

    public IReadOnlyDictionary<string, string> ProcessFields(string? holder) => liveness.ProcessFields(holder);

    public SessionReading SessionReading(string? session, string caller, long? pid, string? start) =>
        liveness.SessionReading(session, caller, pid, start);

    public bool WorktreeHeld(string? worktree, string caller) => liveness.WorktreeHeld(worktree, caller);

    /// <summary>The path of <paramref name="branch"/>'s worktree in the repository <paramref name="slug"/> and its changed paths;
    /// null for what cannot be read.</summary>
    public WorktreeReport WorktreeReport(string slug, string? branch)
    {
        if (branch is null)
        {
            return new(null, null);
        }

        var origin = Git(["remote", "get-url", "origin"]);
        if (origin is null || GithubSlug(origin) is not { } found || !string.Equals(found, slug, StringComparison.OrdinalIgnoreCase))
        {
            return new(null, null);
        }

        var listing = Git(["worktree", "list", "--porcelain", "-z"]);
        if (listing is null || WorktreeOf(listing, branch) is not { } worktree)
        {
            return new(null, null);
        }

        var status = Git(["-C", worktree, "status", "--porcelain", "-z", "--untracked-files=all"]);
        return new(worktree, status is null ? null : StatusPaths(status));
    }

    private string? Git(IReadOnlyList<string> arguments) => run("git", ["--no-optional-locks", .. arguments]);

    // `owner/name` of a remote URL on the host github.com exactly (the three GitHub spellings), else null.
    private static string? GithubSlug(string url)
    {
        var match = GithubRemote().Match(url.Trim());
        return match.Success && !match.Groups["slug"].Value.Contains("..", StringComparison.Ordinal) ? match.Groups["slug"].Value : null;
    }

    private static string? WorktreeOf(string listing, string branch)
    {
        var wanted = "branch refs/heads/" + branch;
        var record = new List<string>();
        foreach (var field in listing.Split('\0').Append(""))
        {
            if (field.Length > 0)
            {
                record.Add(field);
                continue;
            }

            if (record.Contains(wanted) && !record.Any(entry => entry == "prunable" || entry.StartsWith("prunable ", StringComparison.Ordinal)))
            {
                return record.FirstOrDefault(entry => entry.StartsWith("worktree ", StringComparison.Ordinal))?["worktree ".Length..];
            }

            record.Clear();
        }

        return null;
    }

    private static List<string>? StatusPaths(string status)
    {
        var paths = new List<string>();
        var fields = status.Split('\0');
        for (var i = 0; i < fields.Length; i++)
        {
            var field = fields[i];
            if (field.Length == 0)
            {
                continue;
            }

            if (field.Length < 4 || field[2] != ' ')
            {
                return null;
            }

            paths.Add(field[3..]);
            if (field[0] is 'R' or 'C' || field[1] is 'R' or 'C')
            {
                i++;
            }
        }

        return paths;
    }

    [GeneratedRegex(@"\A(?:git@github\.com:|https://github\.com/|ssh://git@github\.com/)(?<slug>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?\z", RegexOptions.CultureInvariant)]
    private static partial Regex GithubRemote();
}
