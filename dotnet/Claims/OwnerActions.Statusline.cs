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

    /// <summary>The variable a started refresh finds: the claim file it takes the lock of before it refreshes.</summary>
    public const string ClaimVariable = "AGENT_TOOLS_OWNER_ACTIONS_CLAIM";

    // Python's json.loads recurses to its limit of about a thousand levels.
    private static readonly JsonDocumentOptions Payload = new() { MaxDepth = 1000 };

    /// <summary>Everything <c>statusline</c> prints on stdout for <paramref name="stdinText"/>: the expected blank cases give
    /// <c>""</c>, and every other failure throws (P10). A failure to claim or start the refresh is one line on
    /// <paramref name="error"/>, and the cached value is still returned.</summary>
    public static string Statusline(string stdinText, IRefreshStarter starter, TextWriter error)
    {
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

        var now = (DateTime.UtcNow - DateTime.UnixEpoch).TotalSeconds;
        var stale = ReadEntry(slug) is null;
        if (!stale)
        {
            var entry = new FileInfo(CachePath(slug));
            stale = !entry.Exists || now - (entry.LastWriteTimeUtc - DateTime.UnixEpoch).TotalSeconds > StaleAfter;
        }

        if (stale)
        {
            Refresh(slug, now, starter, error);
        }

        var text = Render(ReadEntry(slug), now);
        return text.Length > 0 ? text + "\n" : "";
    }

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
    /// The claim is released when the start returns; the child takes it itself and holds it until it exits, and a rival
    /// in between finds the attempt time just recorded.</summary>
    private static void Refresh(string slug, double now, IRefreshStarter starter, TextWriter error)
    {
        OwnerActionsClaim? claim;
        try
        {
            claim = OwnerActionsClaim.TryTake(ClaimPath(slug), now);
        }
        catch (Exception failure) when (failure is IOException or UnauthorizedAccessException)
        {
            error.WriteLine($"owner-actions: refresh claim for {slug} failed: {failure.Message}");
            return;
        }

        if (claim is null)
        {
            return;
        }

        try
        {
            starter.Start(["refresh", "--repo", slug], LogPath(slug), ClaimPath(slug));
        }
        catch (Exception failure) when (failure is IOException or UnauthorizedAccessException or ProcessNotStarted)
        {
            error.WriteLine($"owner-actions: refresh spawn for {slug} failed: {failure.Message}");
        }
        finally
        {
            claim.Dispose();
        }
    }
}
