using global::System.Numerics;
using global::System.Text.Json;
using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;

namespace AgentTools.Claims.Tests;

/// <summary>The forge world of the forge-claim tests, as ForgeWorld of tests/forge_world.py: the comment store of
/// <see cref="ForgeMarkersWorld"/> with the label calls answered, the server clock behind <c>rate_limit</c>, replies
/// registered per argv (the activity and pull request reads), a failure queued per matching call and one hook that runs
/// another caller's whole command right after a call returns. Every argv is recorded here, in order.</summary>
public sealed class ForgeClaimWorld : IGh
{
    public const string Slug = ForgeMarkersWorld.Slug;
    public const int Issue = ForgeMarkersWorld.Issue;
    public const string Me = ForgeMarkersWorld.A;
    public const string Other = ForgeMarkersWorld.B;
    public const string ServerNow = "Fri, 06 Nov 2026 10:00:00 GMT";

    public static readonly IReadOnlyList<string> Ensure = ["api", "-X", "POST", $"repos/{Slug}/labels", "-f", "name=in-progress", "-f", "color=FBCA04"];
    public static readonly IReadOnlyList<string> Add = ["api", "-X", "POST", $"repos/{Slug}/issues/{Issue}/labels", "-f", "labels[]=in-progress"];
    public static readonly IReadOnlyList<string> Remove = ["api", "-X", "DELETE", $"repos/{Slug}/issues/{Issue}/labels/in-progress"];
    public static readonly IReadOnlyList<string> OwnerActionRemove = ["api", "-X", "DELETE", $"repos/{Slug}/issues/{Issue}/labels/owner-action"];
    public static readonly IReadOnlyList<string> OwnerActionEnsure = ["api", "-X", "POST", $"repos/{Slug}/labels", "-f", "name=owner-action", "-f", "color=D93F0B"];
    public static readonly IReadOnlyList<string> OwnerActionAdd = ["api", "-X", "POST", $"repos/{Slug}/issues/{Issue}/labels", "-f", "labels[]=owner-action"];
    public static readonly IReadOnlyList<string> Now = ["api", "--include", "rate_limit"];

    private readonly object gate = new();
    private readonly List<IReadOnlyList<string>> calls = [];
    private readonly List<(IReadOnlyList<string> Argv, ProcessResult Result)> replies = [];
    private readonly List<(Func<IReadOnlyList<string>, bool> Match, string Stderr)> failures = [];
    private readonly List<(Func<IReadOnlyList<string>, bool> Match, string Stderr)> lostReplies = [];
    private Func<IReadOnlyList<string>, bool>? hookMatch;
    private Func<Task>? hookAction;
    private int hookAfter;

    public ForgeClaimWorld(params JsonObject[] comments)
    {
        Store = new ForgeMarkersWorld(comments, nextId: 40) { PostedAssociation = "OWNER" }; // the end a run posts is a trusted one, as a trusted listing reads
        Forge = new Forge(this, NullLogger<Forge>.Instance);
    }

    public ForgeMarkersWorld Store { get; }

    public Forge Forge { get; }

    public string Clock { get; set; } = ServerNow;

    /// <summary>A claim of <paramref name="holder"/> on the issue, as a comment of id <paramref name="id"/>.</summary>
    public static JsonObject Claim(int id, string holder, params KeyValuePair<string, string>[] extra) =>
        ForgeMarkersWorld.Comment(id, ForgeMarkersWorld.ClaimBody(holder, extra));

    public static string ClaimBody(string holder, params KeyValuePair<string, string>[] extra) => ForgeMarkersWorld.ClaimBody(holder, extra);

    public static string OwnerActionBody(int claimId, string holder, bool ticked = false) =>
        ForgeMarkers.Render(
            "owner-action",
            [.. ForgeMarkersWorld.Match, KeyValuePair.Create("reason", "stale-claim"), KeyValuePair.Create("claim", claimId.ToString())],
            $"The claim of {holder} has had no renewal, push or pull request activity for 24 hours.",
            $"- [{(ticked ? 'x' : ' ')}] Release this claim");

    public static string EndBody(int of, string reason, params KeyValuePair<string, string>[] extra) => ForgeMarkers.EndBody(of, reason, extra);

    public static IReadOnlyList<string> Post(string body) =>
        ["api", "-X", "POST", $"repos/{Slug}/issues/{Issue}/comments", "-f", $"body={body}"];

    public static IReadOnlyList<string> Patch(int id, string body) =>
        ["api", "-X", "PATCH", $"repos/{Slug}/issues/comments/{id}", "-f", $"body={body}"];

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

    /// <summary>Every call that changes something (<c>-X</c>), in order.</summary>
    public IReadOnlyList<IReadOnlyList<string>> Mutations() => [.. Calls.Where(argv => argv.Contains("-X"))];

    /// <summary>The live markers of <paramref name="kind"/> now in the store.</summary>
    public IReadOnlyList<Marker> Live(string kind = "claim")
    {
        var markers = Store.Stored().Select(comment => ForgeMarkers.Parse(JsonDocument.Parse(comment.ToJsonString()).RootElement)).OfType<Marker>().ToList();
        return [.. markers.Where(marker => marker.Kind == kind && ForgeMarkers.IsLive(marker, markers))];
    }

    public string Body(int id) => Store.Stored().Single(comment => comment["id"]!.ToJsonString() == id.ToString())["body"]!.GetValue<string>();

    /// <summary>Registers the reply to an argv the store does not know (an activity or pull request read).</summary>
    public void Reply(IReadOnlyList<string> argv, string stdout = "", int exit = 0, string stderr = "") =>
        replies.Add((argv, new ProcessResult(exit, stdout, stderr, false)));

    /// <summary>The next call matching <paramref name="match"/> fails once with <paramref name="stderr"/>.</summary>
    public void FailNext(Func<IReadOnlyList<string>, bool> match, string stderr) => failures.Add((match, stderr));

    /// <summary>The next call matching <paramref name="match"/> makes its change and then loses its reply: it answers <paramref name="stderr"/> as a failure.</summary>
    public void LoseReplyNext(Func<IReadOnlyList<string>, bool> match, string stderr) => lostReplies.Add((match, stderr));

    /// <summary>Runs <paramref name="action"/> once, right after the <paramref name="nth"/> call matching <paramref name="match"/> returns:
    /// another caller's whole command lands between that read and the caller's next write.</summary>
    public void After(Func<IReadOnlyList<string>, bool> match, int nth, Func<Task> action)
    {
        hookMatch = match;
        hookAfter = nth;
        hookAction = action;
    }

    public async Task<ProcessResult> RunAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken)
    {
        lock (gate)
        {
            calls.Add([.. argv]);
            var failing = failures.FindIndex(entry => entry.Match(argv));
            if (failing >= 0)
            {
                var stderr = failures[failing].Stderr;
                failures.RemoveAt(failing);
                return new ProcessResult(1, "", stderr, false);
            }
        }

        var result = Answer(argv) ?? await Store.RunAsync(argv, cancellationToken);
        Func<Task>? action = null;
        lock (gate)
        {
            var lost = lostReplies.FindIndex(entry => entry.Match(argv));
            if (lost >= 0)
            {
                result = new ProcessResult(1, "", lostReplies[lost].Stderr, false);
                lostReplies.RemoveAt(lost);
            }

            if (hookMatch is not null && hookMatch(argv) && --hookAfter == 0)
            {
                action = hookAction;
                hookMatch = null;
                hookAction = null;
            }
        }

        if (action is not null)
        {
            await action();
        }

        return result;
    }

    private ProcessResult? Answer(IReadOnlyList<string> argv)
    {
        if (argv.SequenceEqual(Now))
        {
            return new ProcessResult(0, $"HTTP/2.0 200 OK\r\nContent-Type: application/json\r\nDate: {Clock}\r\n\r\n{{\"rate\":{{}}}}", "", false);
        }

        foreach (var (known, result) in replies)
        {
            if (known.SequenceEqual(argv))
            {
                return result;
            }
        }

        var labels = $"repos/{Slug}/labels";
        var issueLabels = $"repos/{Slug}/issues/{Issue}/labels";
        if (argv is ["api", "-X", "POST", var path, ..] && (path == labels || path == issueLabels)
            || argv is ["api", "-X", "DELETE", var removal, ..] && removal.StartsWith(issueLabels + "/", StringComparison.Ordinal))
        {
            return new ProcessResult(0, "", "", false);
        }

        return null;
    }
}
