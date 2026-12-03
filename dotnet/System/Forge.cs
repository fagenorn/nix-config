using global::System.Globalization;
using global::System.Numerics;
using global::System.Text.Json;
using global::System.Text.RegularExpressions;
using Microsoft.Extensions.Logging;

namespace AgentTools.System;

/// <summary>The forge transport: every <c>gh</c> call, in the argv shapes of the Python <c>forge_api</c>.</summary>
public sealed partial class Forge(IGh gh, ILogger<Forge> logger)
{
    public async Task<JsonElement> PostCommentAsync(string slug, BigInteger issue, string body, CancellationToken cancellationToken) =>
        await JsonAsync(
            ["api", "-X", "POST", string.Create(CultureInfo.InvariantCulture, $"repos/{slug}/issues/{issue}/comments"), "-f", $"body={body}"],
            cancellationToken);

    public async Task EditCommentAsync(string slug, BigInteger commentId, string body, CancellationToken cancellationToken) =>
        await RunAsync(
            ["api", "-X", "PATCH", string.Create(CultureInfo.InvariantCulture, $"repos/{slug}/issues/comments/{commentId}"), "-f", $"body={body}"],
            cancellationToken);

    /// <summary>Deletes a comment; HTTP 404 means it is already gone.</summary>
    public async Task DeleteCommentAsync(string slug, BigInteger commentId, CancellationToken cancellationToken) =>
        await RunAllowingAsync(
            ["api", "-X", "DELETE", string.Create(CultureInfo.InvariantCulture, $"repos/{slug}/issues/comments/{commentId}")],
            [404],
            cancellationToken);

    /// <summary>The forge's current time: the <c>Date</c> header of a free <c>rate_limit</c> call.</summary>
    public async Task<DateTimeOffset> ServerNowAsync(CancellationToken cancellationToken)
    {
        string[] argv = ["api", "--include", "rate_limit"];
        var stdout = await RunAsync(argv, cancellationToken);
        var lines = HeaderEnd().Split(stdout, 2)[0].ReplaceLineEndings("\n").Split('\n');
        foreach (var line in lines.Skip(1))
        {
            var colon = line.IndexOf(':', StringComparison.Ordinal);
            if (colon < 0 || !line[..colon].Trim().Equals("date", StringComparison.OrdinalIgnoreCase))
            {
                continue;
            }

            var value = line[(colon + 1)..].Trim();
            if (CompleteDate().IsMatch(value) && DateTimeOffset.TryParse(
                value,
                CultureInfo.InvariantCulture,
                DateTimeStyles.AssumeUniversal,
                out var parsed))
            {
                return parsed.ToUniversalTime();
            }

            break;
        }

        throw Fail("payload_invalid", "no readable Date header", argv);
    }

    /// <summary>Creates the label; HTTP 422 means it already exists.</summary>
    public async Task EnsureLabelAsync(string slug, string name, string color, CancellationToken cancellationToken) =>
        await RunAllowingAsync(
            ["api", "-X", "POST", $"repos/{slug}/labels", "-f", $"name={name}", "-f", $"color={color}"],
            [422],
            cancellationToken);

    public async Task AddLabelAsync(string slug, BigInteger issue, string name, CancellationToken cancellationToken) =>
        await RunAsync(
            ["api", "-X", "POST", string.Create(CultureInfo.InvariantCulture, $"repos/{slug}/issues/{issue}/labels"), "-f", $"labels[]={name}"],
            cancellationToken);

    /// <summary>Removes the label; HTTP 404 means it is not there.</summary>
    public async Task RemoveLabelAsync(string slug, BigInteger issue, string name, CancellationToken cancellationToken) =>
        await RunAllowingAsync(
            [
                "api",
                "-X",
                "DELETE",
                string.Create(CultureInfo.InvariantCulture, $"repos/{slug}/issues/{issue}/labels/{Uri.EscapeDataString(name)}"),
            ],
            [404],
            cancellationToken);

    public async Task<JsonElement> GetAsync(string path, CancellationToken cancellationToken) =>
        await JsonAsync(["api", path], cancellationToken);

    /// <summary>One <c>gh api</c> read; null when HTTP 404 says it is absent.</summary>
    public async Task<JsonElement?> GetIfPresentAsync(string path, CancellationToken cancellationToken)
    {
        string[] argv = ["api", path];
        var result = await RunAllowingAsync(argv, [404], cancellationToken);
        return result.ExitCode != 0 ? null : Parse(result.Stdout, argv);
    }

    public async Task<IReadOnlyList<JsonElement>> PagesAsync(string path, CancellationToken cancellationToken)
    {
        var argv = new[] { "api", "--paginate", "--slurp", path };
        var answer = await JsonAsync(argv, cancellationToken);
        if (answer.ValueKind != JsonValueKind.Array)
        {
            throw Fail("payload_invalid", "paginated listing is not an array of pages", argv);
        }

        return answer.EnumerateArray().Select(page => page.Clone()).ToList();
    }

    public async Task<BigInteger> CreateIssueAsync(
        string slug,
        string title,
        string body,
        IReadOnlyList<string> labels,
        CancellationToken cancellationToken)
    {
        var argv = new List<string> { "api", "-X", "POST", $"repos/{slug}/issues", "-f", $"title={title}", "-f", $"body={body}" };
        foreach (var label in labels)
        {
            argv.Add("-f");
            argv.Add($"labels[]={label}");
        }

        var answer = await JsonAsync(argv, cancellationToken);
        var number = answer.ValueKind == JsonValueKind.Object ? Member(answer, "number") : null;
        if (number is { ValueKind: JsonValueKind.Number } element)
        {
            var raw = element.GetRawText();
            if (raw.IndexOfAny(['.', 'e', 'E']) < 0)
            {
                return BigInteger.Parse(raw, CultureInfo.InvariantCulture);
            }
        }

        throw Fail("payload_invalid", "created issue has no number", argv);
    }

    public async Task AddBlockedByAsync(string slug, BigInteger issue, BigInteger blockerId, CancellationToken cancellationToken)
    {
        string[] argv =
        [
            "api",
            "--method",
            "POST",
            string.Create(CultureInfo.InvariantCulture, $"repos/{slug}/issues/{issue}/dependencies/blocked_by"),
            "-F",
            string.Create(CultureInfo.InvariantCulture, $"issue_id={blockerId}"),
        ];
        await RunAsync(argv, cancellationToken);
    }

    public async Task<JsonElement> GraphQlAsync(
        string query,
        IReadOnlyList<KeyValuePair<string, string>> variables,
        CancellationToken cancellationToken) =>
        await GraphQlAsync(query, variables, [], cancellationToken);

    /// <summary>GraphQL with string variables (<c>-f</c>) then typed variables (<c>-F</c>), in order after the query.</summary>
    public async Task<JsonElement> GraphQlAsync(
        string query,
        IReadOnlyList<KeyValuePair<string, string>> variables,
        IReadOnlyList<KeyValuePair<string, string>> typedVariables,
        CancellationToken cancellationToken)
    {
        var argv = new List<string> { "api", "graphql", "-f", $"query={query}" };
        foreach (var (key, value) in variables)
        {
            argv.Add("-f");
            argv.Add($"{key}={value}");
        }

        foreach (var (key, value) in typedVariables)
        {
            argv.Add("-F");
            argv.Add($"{key}={value}");
        }

        return await JsonAsync(argv, cancellationToken);
    }

    /// <summary>One <c>gh api</c> read; null when it failed with an HTTP status in <paramref name="allowed"/>.</summary>
    public async Task<JsonElement?> GetAllowingAsync(string path, IReadOnlyCollection<int> allowed, CancellationToken cancellationToken)
    {
        string[] argv = ["api", path];
        var result = await RunAllowingAsync(argv, allowed, cancellationToken);
        return result.ExitCode != 0 ? null : Parse(result.Stdout, argv);
    }

    /// <summary>A POST with <c>-f</c> fields; whether gh exited 0 (false when it failed with an allowed HTTP status).</summary>
    public async Task<bool> PostAllowingAsync(
        string path,
        IReadOnlyList<KeyValuePair<string, string>> fields,
        IReadOnlyCollection<int> allowed,
        CancellationToken cancellationToken)
    {
        var argv = new List<string> { "api", "-X", "POST", path };
        foreach (var (key, value) in fields)
        {
            argv.Add("-f");
            argv.Add($"{key}={value}");
        }

        return (await RunAllowingAsync(argv, allowed, cancellationToken)).ExitCode == 0;
    }

    /// <summary>One <c>gh api</c> read filtered by a jq expression; the raw stdout.</summary>
    public async Task<string> JqAsync(string path, string expression, CancellationToken cancellationToken) =>
        await RunAsync(["api", path, "--jq", expression], cancellationToken);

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

    private async Task<JsonElement> JsonAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken)
    {
        var stdout = await RunAsync(argv, cancellationToken);
        return Parse(stdout, argv);
    }

    private JsonElement Parse(string stdout, IReadOnlyList<string> argv)
    {
        try
        {
            using var document = JsonDocument.Parse(stdout);
            return document.RootElement.Clone();
        }
        catch (JsonException)
        {
            throw Fail("payload_invalid", "stdout is not JSON", argv);
        }
    }

    private async Task<string> RunAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken) =>
        (await RunAllowingAsync(argv, [], cancellationToken)).Stdout;

    // As forge_api.run_gh(allow=...): a failure whose stderr shows "(HTTP nnn)" for an allowed status returns normally.
    private async Task<ProcessResult> RunAllowingAsync(
        IReadOnlyList<string> argv,
        IReadOnlyCollection<int> allowed,
        CancellationToken cancellationToken)
    {
        ProcessResult result;
        try
        {
            result = await gh.RunAsync(argv, cancellationToken);
        }
        catch (ProcessNotStarted error)
        {
            throw Fail("gh_missing", error.Message, argv);
        }

        if (result.TimedOut)
        {
            throw Fail("gh_timeout", string.Join(" ", argv), argv, transient: true);
        }

        if (result.ExitCode != 0)
        {
            var status = HttpStatus().Match(result.Stderr);
            if (!status.Success || !allowed.Contains(int.Parse(status.Groups[1].Value, CultureInfo.InvariantCulture)))
            {
                throw Fail("gh_failed", result.Stderr.Trim(), argv, Transport().IsMatch(result.Stderr));
            }
        }

        return result;
    }

    [GeneratedRegex(@"\(HTTP ([0-9]{3})\)")]
    private static partial Regex HttpStatus();

    // forge_api.TRANSPORT, verbatim: an HTTP 5xx or a connection failure.
    [GeneratedRegex(
        @"\bHTTP 5[0-9][0-9]\b|error connecting to|dial tcp|network is unreachable|connection refused|connection reset|no such host|i/o timeout|TLS handshake timeout|unexpected EOF",
        RegexOptions.IgnoreCase)]
    private static partial Regex Transport();

    [GeneratedRegex(@"\r?\n\r?\n")]
    private static partial Regex HeaderEnd();

    // A day, month, year and time of day: a partial date would take its missing parts from the host's clock.
    [GeneratedRegex(@"\b\d{1,2}\s+[A-Za-z]{3,}\s+\d{4}\s+\d{1,2}:\d{2}", RegexOptions.CultureInvariant)]
    private static partial Regex CompleteDate();

    private ForgeError Fail(string code, string detail, IReadOnlyList<string> argv, bool? transient = null)
    {
        logger.LogWarning("gh {Argv} failed: {Code}", string.Join(" ", argv), code);
        return new ForgeError(code, detail, transient);
    }
}
