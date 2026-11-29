using global::System.Globalization;
using global::System.Numerics;
using global::System.Text.Json;
using AgentTools.System;
using Microsoft.Extensions.Logging;

namespace AgentTools.Claims;

/// <summary>Files an issue and records its blocking edges by database id, then reads them back; or links, or reads.</summary>
public sealed class ForgeIssue(Forge forge, ILogger<ForgeIssue> logger)
{
    private static readonly string[] States = ["open", "closed"];

    public async Task<ForgeIssueOutcome> RunAsync(ForgeIssueRequest request, CancellationToken cancellationToken)
    {
        BigInteger? issue = request switch
        {
            LinkRequest link => link.Issue,
            ReadRequest read => read.Issue,
            _ => null,
        };
        try
        {
            return request switch
            {
                CreateRequest create => await CreateAsync(create, filed => issue = filed, cancellationToken),
                LinkRequest link => await LinkAsync(link, cancellationToken),
                ReadRequest read => await ReadAsync(read, cancellationToken),
                _ => throw new ArgumentException($"unknown forge-issue request {request.GetType().Name}", nameof(request)),
            };
        }
        catch (ForgeError error)
        {
            logger.LogWarning("forge-issue {Command} failed: {Code}", request.Command, error.Code);
            return new ForgeIssueOutcome(
                ForgeIssueResult.Failure(request.Command, request.Repo, issue, error.Code, error.Detail),
                ForgeIssueExit.ForgeError);
        }
    }

    private async Task<ForgeIssueOutcome> CreateAsync(CreateRequest request, Action<BigInteger> filed, CancellationToken cancellationToken)
    {
        var ids = await IdsAsync(request.Repo, [.. request.BlockedBy, .. request.Blocks], cancellationToken);
        BigInteger issue;
        try
        {
            issue = await forge.CreateIssueAsync(request.Repo, request.Title, request.Body, request.Labels, cancellationToken);
        }
        catch (ForgeError error)
        {
            throw new ForgeError("create_unconfirmed", $"{error.Code}: {error.Detail}");
        }

        filed(issue);
        foreach (var n in request.BlockedBy)
        {
            await forge.AddBlockedByAsync(request.Repo, issue, ids[n], cancellationToken);
        }

        if (request.Blocks.Count > 0)
        {
            var own = await DatabaseIdAsync(request.Repo, issue, cancellationToken);
            foreach (var n in request.Blocks)
            {
                await forge.AddBlockedByAsync(request.Repo, n, own, cancellationToken);
            }
        }

        return await ReadBackAsync(request, issue, request.BlockedBy, request.Blocks, ids, exact: true, cancellationToken);
    }

    private async Task<ForgeIssueOutcome> LinkAsync(LinkRequest request, CancellationToken cancellationToken)
    {
        var issue = request.Issue;
        var own = await DatabaseIdAsync(request.Repo, issue, cancellationToken); // also proves the issue is this repository's, not a transfer's redirect
        var ids = await IdsAsync(request.Repo, [.. request.BlockedBy, .. request.Blocks], cancellationToken);
        var haveBlockedBy = await EntriesAsync(request.Repo, issue, "blocked_by", null, cancellationToken);
        var haveBlocking = await EntriesAsync(request.Repo, issue, "blocking", null, cancellationToken);
        var needBlockedBy = request.BlockedBy.Where(n => !haveBlockedBy.ContainsKey(ids[n])).ToList();
        var needBlocks = request.Blocks.Where(n => !haveBlocking.ContainsKey(ids[n])).ToList();
        foreach (var n in needBlockedBy)
        {
            await forge.AddBlockedByAsync(request.Repo, issue, ids[n], cancellationToken);
        }

        foreach (var n in needBlocks)
        {
            await forge.AddBlockedByAsync(request.Repo, n, own, cancellationToken);
        }

        return await ReadBackAsync(request, issue, request.BlockedBy, request.Blocks, ids, exact: false, cancellationToken);
    }

    private async Task<ForgeIssueOutcome> ReadAsync(ReadRequest request, CancellationToken cancellationToken)
    {
        await DatabaseIdAsync(request.Repo, request.Issue, cancellationToken); // proves the issue is this repository's, not a transfer's redirect
        var states = new Dictionary<string, string>(StringComparer.Ordinal);
        var blockedBy = await EntriesAsync(request.Repo, request.Issue, "blocked_by", states, cancellationToken);
        var blocking = await EntriesAsync(request.Repo, request.Issue, "blocking", null, cancellationToken);
        var result = new ForgeIssueResult(
            request.Command, request.Repo, request.Issue, "read", Sorted(blockedBy.Values), states, Sorted(blocking.Values),
            [], [], [], [], null, null);
        return new ForgeIssueOutcome(result, ForgeIssueExit.Ok);
    }

    private async Task<ForgeIssueOutcome> ReadBackAsync(
        ForgeIssueRequest request,
        BigInteger issue,
        IReadOnlyList<BigInteger> blockedBy,
        IReadOnlyList<BigInteger> blocks,
        Dictionary<BigInteger, BigInteger> ids,
        bool exact,
        CancellationToken cancellationToken)
    {
        var got = await EntriesAsync(request.Repo, issue, "blocked_by", null, cancellationToken);
        var blocking = await EntriesAsync(request.Repo, issue, "blocking", null, cancellationToken);
        var (missingBlockedBy, unexpectedBlockedBy, reportedBlockedBy) = VerdictOf(blockedBy, ids, got, exact);
        var (missingBlocks, unexpectedBlocks, reportedBlocks) = VerdictOf(blocks, ids, blocking, exact);
        var differs = missingBlockedBy.Count + unexpectedBlockedBy.Count + missingBlocks.Count + unexpectedBlocks.Count > 0;
        var verdict = differs ? "links_differ" : exact ? "created" : "linked";
        var result = new ForgeIssueResult(
            request.Command, request.Repo, issue, verdict, reportedBlockedBy, null, reportedBlocks,
            missingBlockedBy, missingBlocks, unexpectedBlockedBy, unexpectedBlocks, null, null);
        return new ForgeIssueOutcome(result, differs ? ForgeIssueExit.ForgeError : ForgeIssueExit.Ok);
    }

    private static (List<BigInteger> Missing, List<string> Unexpected, List<string> Reported) VerdictOf(
        IReadOnlyList<BigInteger> requested,
        Dictionary<BigInteger, BigInteger> ids,
        Dictionary<BigInteger, string> got,
        bool exact)
    {
        var wanted = requested.Select(n => ids[n]).ToHashSet();
        var missing = requested.Where(n => !got.ContainsKey(ids[n])).Order().ToList();
        var unexpected = exact ? Sorted(got.Where(entry => !wanted.Contains(entry.Key)).Select(entry => entry.Value)) : [];
        return (missing, unexpected, Sorted(got.Values));
    }

    private static List<string> Sorted(IEnumerable<string> references) => references.Order(StringComparer.Ordinal).ToList();

    private async Task<Dictionary<BigInteger, BigInteger>> IdsAsync(string slug, IEnumerable<BigInteger> numbers, CancellationToken cancellationToken)
    {
        var ids = new Dictionary<BigInteger, BigInteger>();
        foreach (var n in numbers)
        {
            ids[n] = await DatabaseIdAsync(slug, n, cancellationToken);
        }

        return ids;
    }

    /// <summary>The database id of issue <paramref name="number"/> of <paramref name="slug"/>; a pull request, another number's or another repository's payload is an error.</summary>
    private async Task<BigInteger> DatabaseIdAsync(string slug, BigInteger number, CancellationToken cancellationToken)
    {
        var payload = await forge.GetAsync(string.Create(CultureInfo.InvariantCulture, $"repos/{slug}/issues/{number}"), cancellationToken);
        var isObject = payload.ValueKind == JsonValueKind.Object;
        var answered = isObject ? Member(payload, "number") : null;
        if (!isObject || !Answers(answered, number))
        {
            throw new ForgeError("payload_invalid", $"#{number} answered as {Repr(answered)}");
        }

        if (Member(payload, "pull_request") is not null)
        {
            throw new ForgeError("not_an_issue", $"#{number} is a pull request");
        }

        var home = Member(payload, "repository_url") is { ValueKind: JsonValueKind.String } url ? Home(url.GetString()!) : null;
        if (home is null || !home.Equals(slug, StringComparison.OrdinalIgnoreCase))
        {
            throw new ForgeError("payload_invalid", $"#{number} answered from repository {Repr(home)}, not {slug}");
        }

        if (AsInteger(Member(payload, "id")) is not { Sign: > 0 } id)
        {
            throw new ForgeError("payload_invalid", $"#{number} has no database id");
        }

        return id;
    }

    /// <summary>The <c>blocked_by</c> or <c>blocking</c> list of an issue: database id to qualified reference.</summary>
    private async Task<Dictionary<BigInteger, string>> EntriesAsync(
        string slug,
        BigInteger issue,
        string side,
        Dictionary<string, string>? states,
        CancellationToken cancellationToken)
    {
        var path = string.Create(CultureInfo.InvariantCulture, $"repos/{slug}/issues/{issue}/dependencies/{side}?per_page=100");
        var found = new Dictionary<BigInteger, string>();
        foreach (var page in await forge.PagesAsync(path, cancellationToken))
        {
            if (page.ValueKind != JsonValueKind.Array)
            {
                throw new ForgeError("payload_invalid", $"{path} has a page that is not an array");
            }

            foreach (var item in page.EnumerateArray())
            {
                var (id, reference) = Entry(item, path);
                found[id] = reference;
                if (states is null)
                {
                    continue;
                }

                if (Member(item, "state") is not { ValueKind: JsonValueKind.String } state || !States.Contains(state.GetString()))
                {
                    throw new ForgeError("payload_invalid", $"{path} holds {reference} without a state of {string.Join(" or ", States)}");
                }

                states[reference] = state.GetString()!;
            }
        }

        return found;
    }

    private static (BigInteger Id, string Reference) Entry(JsonElement item, string path)
    {
        var isObject = item.ValueKind == JsonValueKind.Object;
        var id = isObject ? AsInteger(Member(item, "id")) : null;
        var number = isObject ? AsInteger(Member(item, "number")) : null;
        var url = isObject && Member(item, "repository_url") is { ValueKind: JsonValueKind.String } element ? element.GetString() : null;
        if (id is not { Sign: > 0 } || number is null || url is null || Home(url) is not { } home)
        {
            throw new ForgeError("payload_invalid", $"{path} holds an entry without id, number and repository_url");
        }

        return (id.Value, string.Create(CultureInfo.InvariantCulture, $"{home}#{number}"));
    }

    private static string? Home(string url)
    {
        const string Marker = "/repos/";
        var at = url.IndexOf(Marker, StringComparison.Ordinal);
        return at < 0 ? null : url[(at + Marker.Length)..];
    }

    // Python's json.loads keeps the last of a duplicated key, so the last member wins here too.
    private static JsonElement? Member(JsonElement element, string name)
    {
        JsonElement? found = null;
        foreach (var property in element.EnumerateObject())
        {
            if (property.NameEquals(name))
            {
                found = property.Value;
            }
        }

        return found;
    }

    /// <summary>An integer by its raw JSON text: no fraction or exponent, and no fixed-width bound.</summary>
    private static BigInteger? AsInteger(JsonElement? element)
    {
        if (element is not { ValueKind: JsonValueKind.Number } number)
        {
            return null;
        }

        var raw = number.GetRawText();
        return raw.IndexOfAny(['.', 'e', 'E']) < 0 ? BigInteger.Parse(raw, CultureInfo.InvariantCulture) : null;
    }

    /// <summary>Python's <c>answered == number</c> for a JSON value and an int: an integer literal, or an integral float, equal to it.</summary>
    private static bool Answers(JsonElement? answered, BigInteger number)
    {
        if (answered is not { ValueKind: JsonValueKind.Number } element)
        {
            return false;
        }

        if (AsInteger(element) is { } integer)
        {
            return integer == number;
        }

        return double.TryParse(element.GetRawText(), NumberStyles.Float, CultureInfo.InvariantCulture, out var value)
            && double.IsFinite(value)
            && Math.Floor(value) == value
            && new BigInteger(value) == number;
    }

    // Task 3 replaces these with PythonRepr.Of.
    private static string Repr(JsonElement? element) => element switch
    {
        null => "None",
        { ValueKind: JsonValueKind.Null } => "None",
        { ValueKind: JsonValueKind.True } => "True",
        { ValueKind: JsonValueKind.False } => "False",
        { ValueKind: JsonValueKind.String } text => Repr(text.GetString()),
        { } other => other.GetRawText(),
    };

    private static string Repr(string? text)
    {
        if (text is null)
        {
            return "None";
        }

        var quote = text.Contains('\'') && !text.Contains('"') ? '"' : '\'';
        var escaped = text.Replace("\\", "\\\\", StringComparison.Ordinal).Replace(quote.ToString(), "\\" + quote, StringComparison.Ordinal);
        return quote + escaped + quote;
    }
}
