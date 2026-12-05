using global::System.Numerics;
using global::System.Text.Json;
using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;

namespace AgentTools.Claims.Tests;

/// <summary>A stateful comment store behind <see cref="IGh"/>, as the comment store of tests/forge_world.py: one issue's
/// comments, served for the listing and changed by POST, PATCH and DELETE, ids assigned in post order, every argv recorded.
/// An optional schedule (<c>post:holder=...</c>, <c>list</c>) forces the order of named store operations across concurrent
/// callers: an operation matching an entry past the cursor waits until the cursor reaches it, and one matching no entry at or
/// past the cursor runs unscheduled. A wait past <see cref="Wait"/> fails the call as Python's fake does, exit 66.</summary>
public sealed class ForgeMarkersWorld : IGh
{
    public const string Slug = "octo/widgets";
    public const int Issue = 7;
    public const string T0 = "2026-11-06T10:00:00Z";
    public const string A = "mbp/session-a";
    public const string B = "eleven-m5/session-b";

    public static readonly IReadOnlyList<string> List = ["api", "--paginate", "--slurp", $"repos/{Slug}/issues/{Issue}/comments?per_page=100"];

    public static readonly IReadOnlyList<KeyValuePair<string, string>> Match = [KeyValuePair.Create("issue", Issue.ToString())];

    private readonly object gate = new();
    private readonly List<JsonObject> comments;
    private readonly List<IReadOnlyList<string>> calls = [];
    private readonly List<string> schedule;
    private BigInteger nextId;
    private int cursor;

    public ForgeMarkersWorld(IEnumerable<JsonObject>? comments = null, int nextId = 100, IEnumerable<string>? schedule = null)
    {
        this.comments = [.. comments ?? []];
        this.nextId = nextId;
        this.schedule = [.. schedule ?? []];
        Forge = new Forge(this, NullLogger<Forge>.Instance);
    }

    public Forge Forge { get; }

    /// <summary>The <c>updated_at</c> an edit stamps: the server's now unless a test says another.</summary>
    public string EditedAt { get; set; } = T0;

    /// <summary>The <c>author_association</c> a posted comment carries (null: none), as ForgeWorld stamps OWNER once it
    /// holds the issue's labels; a trusted listing keeps only the comments that carry one it admits.</summary>
    public string? PostedAssociation { get; set; }

    /// <summary>How long a scheduled operation waits for its turn before it fails.</summary>
    public static TimeSpan Wait { get; } = TimeSpan.FromSeconds(10);

    public IReadOnlyList<IReadOnlyList<string>> Calls
    {
        get
        {
            lock (gate)
            {
                return [.. calls];
            }
        }
    }

    public static JsonObject Comment(int id, string? body, string updatedAt = T0, string? association = null)
    {
        var comment = new JsonObject { ["id"] = id, ["body"] = body, ["updated_at"] = updatedAt, ["created_at"] = updatedAt };
        if (association is not null)
        {
            comment["author_association"] = association;
        }

        return comment;
    }

    public static string ClaimBody(string holder, params KeyValuePair<string, string>[] extra) =>
        ForgeMarkers.Render("claim", [.. Match, KeyValuePair.Create("holder", holder), .. extra], $"Claimed by {holder}.");

    public static IReadOnlyList<string> Delete(BigInteger id) => ["api", "-X", "DELETE", $"repos/{Slug}/issues/comments/{id}"];

    /// <summary>The comments now, ascending id.</summary>
    public IReadOnlyList<JsonObject> Stored()
    {
        lock (gate)
        {
            return [.. comments.OrderBy(comment => BigInteger.Parse(comment["id"]!.ToJsonString())).Select(comment => (JsonObject)comment.DeepClone())];
        }
    }

    public IReadOnlyList<BigInteger> StoredIds() => [.. Stored().Select(comment => BigInteger.Parse(comment["id"]!.ToJsonString()))];

    public IReadOnlyList<IReadOnlyList<string>> CommentPosts() =>
        [.. Calls.Where(argv => argv.Take(4).SequenceEqual(["api", "-X", "POST", $"repos/{Slug}/issues/{Issue}/comments"]))];

    public async Task<ProcessResult> RunAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken)
    {
        var deadline = DateTime.UtcNow + Wait;
        int? waitingFor;
        do
        {
            cancellationToken.ThrowIfCancellationRequested();
            lock (gate)
            {
                var matches = Enumerable.Range(cursor, Math.Max(0, schedule.Count - cursor)).Where(i => Matches(schedule[i], argv)).ToList();
                if (matches.Count == 0 || matches[0] == cursor)
                {
                    if (matches.Count > 0)
                    {
                        cursor++;
                    }

                    calls.Add([.. argv]);
                    return Answer(argv);
                }

                waitingFor = matches[0];
            }

            await Task.Delay(2, cancellationToken);
        }
        while (DateTime.UtcNow <= deadline);

        lock (gate)
        {
            calls.Add([.. argv]);
        }

        return new ProcessResult(66, "", $"fake gh: schedule entry {waitingFor} never reached", false);
    }

    // A "list" entry is the listing; "post:TEXT" is a comment POST whose first body line contains TEXT.
    private static bool Matches(string entry, IReadOnlyList<string> argv)
    {
        var comments_ = $"repos/{Slug}/issues/{Issue}/comments";
        if (entry == "list")
        {
            return argv.SequenceEqual(List);
        }

        return entry.StartsWith("post:", StringComparison.Ordinal)
            && argv is ["api", "-X", "POST", var path, "-f", var field]
            && path == comments_
            && field.StartsWith("body=", StringComparison.Ordinal)
            && field["body=".Length..].Split('\n', 2)[0].Contains(entry["post:".Length..], StringComparison.Ordinal);
    }

    private ProcessResult Answer(IReadOnlyList<string> argv)
    {
        var comments_ = $"repos/{Slug}/issues/{Issue}/comments";
        var one = $"repos/{Slug}/issues/comments/";

        if (argv.SequenceEqual(List))
        {
            var sorted = comments.OrderBy(comment => BigInteger.Parse(comment["id"]!.ToJsonString())).Select(comment => (JsonNode)comment.DeepClone());
            return Ok(new JsonArray(new JsonArray([.. sorted])).ToJsonString());
        }

        if (argv is ["api", "-X", "POST", var path, "-f", var field] && path == comments_ && field.StartsWith("body=", StringComparison.Ordinal))
        {
            var posted = Comment((int)nextId, field["body=".Length..], association: PostedAssociation);
            nextId++;
            comments.Add(posted);
            return Ok(posted.ToJsonString());
        }

        if (argv is ["api", "-X", "PATCH" or "DELETE", var target, ..] && target.StartsWith(one, StringComparison.Ordinal))
        {
            var found = comments.FirstOrDefault(comment => comment["id"]!.ToJsonString() == target[one.Length..]);
            if (found is null)
            {
                return new ProcessResult(1, "", "gh: Not Found (HTTP 404)", false);
            }

            if (argv[2] == "DELETE")
            {
                comments.Remove(found);
                return Ok("");
            }

            found["body"] = argv[5]["body=".Length..];
            found["updated_at"] = EditedAt;
            return Ok(found.ToJsonString());
        }

        return new ProcessResult(64, "", $"unregistered gh call: {string.Join(" ", argv)}", false);
    }

    private static ProcessResult Ok(string stdout) => new(0, stdout, "", false);
}
