using global::System.Net;
using AgentTools.System;

namespace AgentTools.Claims;

/// <summary>The production host, as the removed Python <c>claim_takeover</c> reads this machine: the caller's identity from the
/// environment, this host's short name, the claimed worktree (three read-only git commands), and the claim's process fields,
/// whether a holding session provably no longer runs and whether another session may run in a worktree, all three taken from
/// the <see cref="IHolderLiveness"/> it is given. Every reading that fails is unreadable, never an exception.</summary>
public sealed class ClaimHost : IClaimHost
{
    private readonly Func<string, string?> environment;
    private readonly IHolderLiveness liveness;
    private readonly Func<string, IReadOnlyList<string>, string?> git;
    private readonly Func<string> hostName;

    /// <param name="hostName">This machine's name, as <see cref="Dns.GetHostName"/> reads it by default.</param>
    public ClaimHost(Func<string, string?> environment, IHolderLiveness liveness, Func<string, IReadOnlyList<string>, string?>? git = null, Func<string>? hostName = null)
    {
        this.environment = environment;
        this.liveness = liveness;
        this.git = git ?? RepositoryProgram.Run;
        this.hostName = hostName ?? Dns.GetHostName;
    }

    /// <summary>The holder liveness this host was given.</summary>
    public IHolderLiveness Liveness => liveness;

    public string ThisHost => hostName().Split('.', 2)[0];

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
        if (origin is null || GitHubRemote.Slug(origin) is not { } found || !string.Equals(found, slug, StringComparison.OrdinalIgnoreCase))
        {
            return new(null, null);
        }

        var listing = Git(["worktree", "list", "--porcelain", "-z"]);
        if (listing is null || WorktreeOf(listing, branch) is not { } worktree)
        {
            return new(null, null);
        }

        // A path that holds a byte that is not UTF-8 cannot be given to git exactly, and a lossy one could name another directory.
        var status = RepositoryProgram.HasEscapedBytes(worktree) ? null : Git(["-C", worktree, "status", "--porcelain", "-z", "--untracked-files=all"]);
        return new(worktree, status is null ? null : StatusPaths(status));
    }

    private string? Git(IReadOnlyList<string> arguments) => git("git", ["--no-optional-locks", .. arguments]);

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
}
