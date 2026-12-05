using global::System.Text.Json.Nodes;
using AgentTools.System;
using Microsoft.Extensions.Logging.Abstractions;

namespace AgentTools.Claims.Tests;

/// <summary>A stateful git-ref store behind <see cref="IGh"/>, as <c>ForgeWorld.ref_store</c> of tests/forge_world.py: one
/// repository's refs, served for the single read and the prefix listing, changed by the ref create (HTTP 422 once the ref
/// exists), the compare-and-swap <c>updateRefs</c> and answered with the node id. A call it does not handle falls back to the scripted <see cref="Scripted"/>
/// answers, as the pull and jq reads do. Every argv is recorded. Each world holds its own refs.</summary>
public sealed class ForgeRefsWorld : IGh
{
    public const string Slug = "octo/widgets";
    public const string Ref = "refs/agent-locks/land/main";
    public const string Node = "R_kgDOtest";
    public const string Lie = "Something went wrong while executing your query. This may be the result of a timeout, or it could be a GitHub bug.";

    private const string Zero = "0000000000000000000000000000000000000000";

    public static readonly string OidA = new('a', 40);
    public static readonly string OidB = new('b', 40);

    private readonly object gate = new();
    private readonly Dictionary<string, string> refs;
    private readonly List<IReadOnlyList<string>> calls = [];
    private readonly string nodeId;
    private int casLies;

    /// <param name="casLies">How many of the next applied swaps answer failure after applying.</param>
    public ForgeRefsWorld(IEnumerable<KeyValuePair<string, string>>? refs = null, string nodeId = Node, int casLies = 0)
    {
        this.refs = new Dictionary<string, string>(refs ?? []);
        this.nodeId = nodeId;
        this.casLies = casLies;
        Forge = new Forge(this, NullLogger<Forge>.Instance);
    }

    public Forge Forge { get; }

    /// <summary>The scripted answers for every call the ref store does not handle.</summary>
    public InMemoryGh Scripted { get; } = new();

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

    /// <summary>The refs now: full name to sha.</summary>
    public IReadOnlyDictionary<string, string> Refs()
    {
        lock (gate)
        {
            return new Dictionary<string, string>(refs);
        }
    }

    /// <summary>Another host sets <paramref name="name"/> to <paramref name="sha"/> (the ref is deleted for null) without a call
    /// being recorded: the <c>world.set_ref</c> of tests/forge_world.py.</summary>
    public void Set(string name, string? sha)
    {
        lock (gate)
        {
            if (sha is null)
            {
                refs.Remove(name);
            }
            else
            {
                refs[name] = sha;
            }
        }
    }

    /// <summary>Records a call that a wrapper answers itself, so <see cref="Calls"/> still shows it.</summary>
    public Task Record(IReadOnlyList<string> argv)
    {
        lock (gate)
        {
            calls.Add([.. argv]);
        }

        return Task.CompletedTask;
    }

    public async Task<ProcessResult> RunAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken)
    {
        lock (gate)
        {
            calls.Add([.. argv]);
            if (Answer(argv) is { } answer)
            {
                return answer;
            }
        }

        return await Scripted.RunAsync(argv, cancellationToken);
    }

    private ProcessResult? Answer(IReadOnlyList<string> argv)
    {
        var one = $"repos/{Slug}/git/ref/";
        var many = $"repos/{Slug}/git/matching-refs/";

        if (argv is ["api", var read] && read.StartsWith(one, StringComparison.Ordinal))
        {
            var name = "refs/" + Uri.UnescapeDataString(read[one.Length..]);
            return refs.TryGetValue(name, out var sha)
                ? Ok(new JsonObject { ["ref"] = name, ["node_id"] = "REF_x", ["object"] = Object(sha) }.ToJsonString())
                : new ProcessResult(1, "", "gh: Not Found (HTTP 404)", false);
        }

        if (argv is ["api", var list] && list.StartsWith(many, StringComparison.Ordinal))
        {
            var prefix = "refs/" + Uri.UnescapeDataString(list[many.Length..].Split('?')[0]);
            return Ok(new JsonArray([
                .. refs.OrderBy(pair => pair.Key, StringComparer.Ordinal).Where(pair => pair.Key.StartsWith(prefix, StringComparison.Ordinal))
                    .Select(pair => (JsonNode)new JsonObject { ["ref"] = pair.Key, ["object"] = Object(pair.Value) }),
            ]).ToJsonString());
        }

        if (argv is ["api", "-X", "POST", var create, "-f", var refField, "-f", var shaField]
            && create == $"repos/{Slug}/git/refs"
            && refField.StartsWith("ref=", StringComparison.Ordinal)
            && shaField.StartsWith("sha=", StringComparison.Ordinal))
        {
            var name = refField["ref=".Length..];
            var sha = shaField["sha=".Length..];
            if (refs.ContainsKey(name))
            {
                return new ProcessResult(
                    1,
                    new JsonObject { ["message"] = "Reference already exists", ["status"] = "422" }.ToJsonString(),
                    "gh: Reference already exists (HTTP 422)",
                    false);
            }

            refs[name] = sha;
            return Ok(new JsonObject { ["ref"] = name, ["object"] = Object(sha) }.ToJsonString());
        }

        if (argv is ["api", "graphql", "-f", var query, "-f", var repositoryField, "-f", var nameField, "-f", var beforeField, "-f", var afterField]
            && query.StartsWith("query=", StringComparison.Ordinal)
            && query.Contains("updateRefs(", StringComparison.Ordinal)
            && repositoryField.StartsWith("repositoryId=", StringComparison.Ordinal)
            && nameField.StartsWith("name=", StringComparison.Ordinal)
            && beforeField.StartsWith("before=", StringComparison.Ordinal)
            && afterField.StartsWith("after=", StringComparison.Ordinal))
        {
            return Swap(
                repositoryField["repositoryId=".Length..],
                nameField["name=".Length..],
                beforeField["before=".Length..],
                afterField["after=".Length..]);
        }

        return argv is ["api", var node, "--jq", ".node_id"] && node == $"repos/{Slug}" ? Ok(nodeId + "\n") : null;
    }

    // updateRefs applies only on the repository's node id from the ref's observed oid (a missing ref is the zero oid);
    // a zero oid after deletes. A lying swap applies and still answers failure.
    private ProcessResult Swap(string repositoryId, string name, string before, string after)
    {
        var applied = repositoryId == nodeId && before == refs.GetValueOrDefault(name, Zero);
        if (applied)
        {
            if (after == Zero)
            {
                refs.Remove(name);
            }
            else
            {
                refs[name] = after;
            }
        }

        var lied = applied && casLies > 0;
        if (lied)
        {
            casLies--;
        }

        if (applied && !lied)
        {
            return Ok(new JsonObject { ["data"] = new JsonObject { ["updateRefs"] = new JsonObject { ["clientMutationId"] = null } } }.ToJsonString());
        }

        var errors = new JsonArray(new JsonObject { ["type"] = "UNPROCESSABLE", ["path"] = new JsonArray("updateRefs"), ["message"] = Lie });
        return new ProcessResult(
            1,
            new JsonObject { ["data"] = new JsonObject { ["updateRefs"] = null }, ["errors"] = errors }.ToJsonString(),
            $"gh: {Lie}\n",
            false);
    }

    private static JsonObject Object(string sha) => new() { ["sha"] = sha, ["type"] = "commit" };

    private static ProcessResult Ok(string stdout) => new(0, stdout, "", false);
}
