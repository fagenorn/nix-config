using global::System.Globalization;
using global::System.Numerics;
using global::System.Text.Json;
using Microsoft.Extensions.Logging;

namespace AgentTools.System;

/// <summary>The forge transport: every <c>gh</c> call, in the argv shapes of the Python <c>forge_api</c>.</summary>
public sealed class Forge(IGh gh, ILogger<Forge> logger)
{
    public async Task<JsonElement> GetAsync(string path, CancellationToken cancellationToken) =>
        await JsonAsync(["api", path], cancellationToken);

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
        CancellationToken cancellationToken)
    {
        var argv = new List<string> { "api", "graphql", "-f", $"query={query}" };
        foreach (var (key, value) in variables)
        {
            argv.Add("-f");
            argv.Add($"{key}={value}");
        }

        return await JsonAsync(argv, cancellationToken);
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

    private async Task<JsonElement> JsonAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken)
    {
        var stdout = await RunAsync(argv, cancellationToken);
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

    private async Task<string> RunAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken)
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
            throw Fail("gh_timeout", string.Join(" ", argv), argv);
        }

        if (result.ExitCode != 0)
        {
            throw Fail("gh_failed", result.Stderr.Trim(), argv);
        }

        return result.Stdout;
    }

    private ForgeError Fail(string code, string detail, IReadOnlyList<string> argv)
    {
        logger.LogWarning("gh {Argv} failed: {Code}", string.Join(" ", argv), code);
        return new ForgeError(code, detail);
    }
}
