using global::System.Text.Json;
using AgentTools.System;

namespace AgentTools.Claims;

/// <summary>The statusline of owner_actions.py (P7, P8, P10): the cached value for the cwd repository, and at most one
/// detached refresh when the entry is stale.</summary>
public static partial class OwnerActions
{
    /// <summary>An entry older than this many seconds, or absent, is stale.</summary>
    public const int StaleAfter = 900;

    /// <summary>Refresh attempts are at least this many seconds apart, whatever their outcome.</summary>
    public const int RetryAfter = 120;

    /// <summary>The variable a started refresh finds: the number of the inherited descriptor that holds the claim lock until the refresh exits.</summary>
    public const string ClaimVariable = "AGENT_TOOLS_OWNER_ACTIONS_CLAIM";

    // Python's json.loads recurses to its limit of about a thousand levels.
    private static readonly JsonDocumentOptions Payload = new() { MaxDepth = 1000 };

    /// <summary>Everything <c>statusline</c> prints on stdout for <paramref name="stdinText"/>: the expected blank cases give
    /// <c>""</c>, and every other failure throws (P10). A failure to claim or start the refresh is one line on
    /// <paramref name="error"/>, and the cached value is still returned.</summary>
    public static async Task<string> StatuslineAsync(string stdinText, IRefreshStarter starter, TextWriter error, Func<double>? clock = null, CancellationToken cancellationToken = default)
    {
        clock ??= Clock;
        string? cwd;
        try
        {
            using var payload = JsonDocument.Parse(stdinText, Payload);
            cwd = CwdOf(payload.RootElement);
        }
        catch (JsonException)
        {
            return "";
        }

        if (cwd is null || GitHubRemote.CheckoutSlug(cwd) is not { } slug || !FleetSlugs().Contains(slug))
        {
            return "";
        }

        var now = clock();
        var stale = ReadEntry(slug) is null;
        if (!stale)
        {
            var entry = new FileInfo(CachePath(slug));
            stale = !entry.Exists || now - (entry.LastWriteTimeUtc - DateTime.UnixEpoch).TotalSeconds > StaleAfter;
        }

        if (stale)
        {
            await RefreshAsync(slug, starter, error, clock, cancellationToken);
        }

        var text = Render(ReadEntry(slug), now);
        return text.Length > 0 ? text + "\n" : "";
    }

    private static double Clock() => (DateTime.UtcNow - DateTime.UnixEpoch).TotalSeconds;

    /// <summary>The <c>cwd</c> of a status-line payload, or its <c>workspace.current_dir</c> when <c>cwd</c> is absent or not a string.</summary>
    private static string? CwdOf(JsonElement payload)
    {
        if (payload.ValueKind != JsonValueKind.Object)
        {
            return null;
        }

        if (Member(payload, "cwd") is { ValueKind: JsonValueKind.String } cwd)
        {
            return JsonText.String(cwd);
        }

        return Member(payload, "workspace") is { ValueKind: JsonValueKind.Object } workspace
            && Member(workspace, "current_dir") is { ValueKind: JsonValueKind.String } current
                ? JsonText.String(current)
                : null;
    }

    /// <summary>Claims the refresh of <paramref name="slug"/> and starts it detached when this call wins the claim (P7).
    /// The claim is released when the start returns; the child takes it itself and holds it until it exits. A rival that
    /// takes the claim in between reads its clock only once it holds the lock, so it is later than the attempt time just
    /// recorded and finds that attempt recent, whatever its earlier staleness reading was.</summary>
    private static async Task RefreshAsync(string slug, IRefreshStarter starter, TextWriter error, Func<double> clock, CancellationToken cancellationToken)
    {
        OwnerActionsClaim? claim;
        try
        {
            claim = await OwnerActionsClaim.TryTakeAsync(ClaimPath(slug), clock, cancellationToken);
        }
        catch (Exception failure) when (failure is IOException or UnauthorizedAccessException)
        {
            await error.WriteLineAsync($"owner-actions: refresh claim for {slug} failed: {failure.Message}".AsMemory(), cancellationToken);
            return;
        }

        if (claim is null)
        {
            return;
        }

        try
        {
            starter.Start(["refresh", "--repo", slug], LogPath(slug), claim.Handle);
        }
        catch (Exception failure) when (failure is IOException or UnauthorizedAccessException or ProcessNotStarted)
        {
            await error.WriteLineAsync($"owner-actions: refresh spawn for {slug} failed: {failure.Message}".AsMemory(), cancellationToken);
        }
        finally
        {
            await claim.DisposeAsync();
        }
    }
}
