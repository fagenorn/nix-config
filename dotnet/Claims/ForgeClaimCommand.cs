using global::System.Globalization;
using global::System.Numerics;
using AgentTools.System;
using Microsoft.Extensions.Logging;

namespace AgentTools.Claims;

/// <summary>forge-claim as the command line runs it (D8, D11): parses argv, runs the verb, retries it whole while a
/// <see cref="ForgeError"/> is transient (three tries, the injected sleep of 20 s then 40 s between them) and prints
/// exactly one JSON line. Help prints as argparse prints it (exit 0); a usage error is that line with exit 2.</summary>
public sealed class ForgeClaimCommand(ForgeClaim claim, ILogger<ForgeClaimCommand> logger, Func<TimeSpan, CancellationToken, Task>? sleep = null, ForgeLand? land = null)
{
    public const int Tries = 3;

    public static readonly IReadOnlyList<TimeSpan> Backoff = [TimeSpan.FromSeconds(20), TimeSpan.FromSeconds(40)];

    private static readonly string[] Verbs = ["acquire", "renew", "release", "park", "status"];

    private readonly Func<TimeSpan, CancellationToken, Task> pause = sleep ?? Task.Delay;

    private readonly ForgeLand landLock = land ?? new ForgeLand(claim.Forge, new LandClock(Environment.GetEnvironmentVariable));

    public async Task<int> RunAsync(IReadOnlyList<string> argv, TextWriter output, CancellationToken cancellationToken)
    {
        cancellationToken.ThrowIfCancellationRequested();
        switch (ForgeClaimArguments.Parse(argv))
        {
            case HelpRequested help:
                await output.WriteAsync(help.Text);
                return ForgeClaimExit.Ok;
            case UsageRefused refused:
                logger.LogInformation("forge-claim usage refused: {Message}", refused.Message);
                await output.WriteAsync(argv.Count > 0 && argv[0] == "land" ? LandResult.Usage(argv, refused.Message).Line() : UsageLine(argv, refused.Message));
                return ForgeClaimExit.Usage;
            case LandParsed parsed:
                return await RunLandAsync(parsed.Request, output, cancellationToken);
            case ClaimParsed parsed:
                return await RunVerbAsync(parsed.Request, output, cancellationToken);
            default:
                throw new InvalidOperationException("unknown parsed arguments");
        }
    }

    // A one-shot `acquire` and `release` retry whole on a transient forge error, the same LandAttempts carried through the tries
    // (`release` reads the place it wrote); `status` and every other action run once (issue 740 D3).
    private async Task<int> RunLandAsync(LandRequest request, TextWriter output, CancellationToken cancellationToken)
    {
        var tries = (request.Action == "acquire" && !request.Wait) || request.Action == "release" ? (int)BigInteger.Min(Tries, request.Tries ?? Tries) : 1;
        var attempts = new LandAttempts();
        return await RetryAsync(
            $"land {request.Action}",
            tries,
            async () =>
            {
                var landed = await landLock.RunAsync(request, cancellationToken, attempts);
                await output.WriteAsync(landed.Result.Line());
                return landed.Exit;
            },
            async error =>
            {
                var extras = new Dictionary<string, object?> { ["error"] = error.Code, ["detail"] = error.Detail, ["transient"] = error.Transient };
                await output.WriteAsync(new LandResult(request.Action, request.Repo, request.Branch, request.ShaShown, "error", Extras: extras).Line());
                return ForgeClaimExit.ForgeError;
            },
            attempts.Failed,
            cancellationToken);
    }

    private async Task<int> RunVerbAsync(ForgeClaimRequest request, TextWriter output, CancellationToken cancellationToken) =>
        await RetryAsync(
            request.Command,
            Tries,
            async () =>
            {
                var outcome = await claim.RunAsync(request, cancellationToken);
                await output.WriteAsync(Line(outcome.Result));
                return outcome.Exit;
            },
            async error =>
            {
                await output.WriteAsync(ErrorLine(request, error));
                return ForgeClaimExit.ForgeError;
            },
            null,
            cancellationToken);

    // The retry rule of both command families: a transient ForgeError runs `attempt` again after the next backoff, up to
    // `tries` tries; any other, or the last, is `refuse`d. `failed` runs after each raised try, before that decision.
    private async Task<int> RetryAsync(string command, int tries, Func<Task<int>> attempt, Func<ForgeError, Task<int>> refuse, Action? failed, CancellationToken cancellationToken)
    {
        for (var tried = 0; ; tried++)
        {
            try
            {
                return await attempt();
            }
            catch (ForgeError error)
            {
                failed?.Invoke();
                if (!error.Transient || tried + 1 >= tries)
                {
                    return await refuse(error);
                }

                logger.LogWarning("forge-claim {Command} try {Attempt} failed with {Code}; retrying", command, tried + 1, error.Code);
                await pause(Backoff[tried], cancellationToken);
            }
        }
    }

    // Python's json.dumps(result, sort_keys=True): the keys in code point order, ", " and ": " between, plus a newline.
    private static string Join(IEnumerable<KeyValuePair<string, string>> members) =>
        "{" + string.Join(", ", members.OrderBy(member => member.Key, StringComparer.Ordinal).Select(member => PythonJson.Quote(member.Key) + ": " + member.Value)) + "}\n";

    private static string Text(string? value) => value is null ? "null" : PythonJson.Quote(value);

    private static string Number(BigInteger? value) => value is { } number ? number.ToString(CultureInfo.InvariantCulture) : "null";

    private static string Flag(bool value) => value ? "true" : "false";

    private static string Numbers(IReadOnlyList<BigInteger> values) =>
        "[" + string.Join(", ", values.Select(value => value.ToString(CultureInfo.InvariantCulture))) + "]";

    private static List<KeyValuePair<string, string>> Base(string? command, string? repo, BigInteger? issue, string? holder, string verdict, BigInteger? commentId, string? by) =>
    [
        KeyValuePair.Create("command", Text(command)),
        KeyValuePair.Create("repo", Text(repo)),
        KeyValuePair.Create("issue", Number(issue)),
        KeyValuePair.Create("holder", Text(holder)),
        KeyValuePair.Create("verdict", Text(verdict)),
        KeyValuePair.Create("comment_id", Number(commentId)),
        KeyValuePair.Create("by", Text(by)),
    ];

    private static string Line(ForgeClaimResult result)
    {
        var members = Base(result.Command, result.Repo, result.Issue, result.Holder, result.Verdict, result.CommentId, result.By);
        if (result.LabelRemoved is { } removed)
        {
            members.Add(KeyValuePair.Create("label_removed", Flag(removed)));
        }

        if (result.Status is { } status)
        {
            members.Add(KeyValuePair.Create("released_by_owner", Numbers(status.ReleasedByOwner)));
            members.Add(KeyValuePair.Create("activity_at", Text(status.ActivityAt)));
            members.Add(KeyValuePair.Create("owner_action_comment_id", Number(status.OwnerActionCommentId)));
            members.Add(KeyValuePair.Create("owner_action_posted", Flag(status.OwnerActionPosted)));
        }

        if (result.Acquire is { } acquire)
        {
            members.Add(KeyValuePair.Create("released_by_owner", Numbers(acquire.ReleasedByOwner)));
            members.Add(KeyValuePair.Create("takeover", Takeover(acquire.Takeover)));
        }

        return Join(members);
    }

    private static string Takeover(TakeoverReport? report)
    {
        if (report is null)
        {
            return "null";
        }

        List<KeyValuePair<string, string>> members =
        [
            KeyValuePair.Create("claim", Number(report.Claim)),
            KeyValuePair.Create("holder", Text(report.Holder)),
            KeyValuePair.Create("branch", Text(report.Branch)),
            KeyValuePair.Create("worktree", Text(report.Worktree)),
            KeyValuePair.Create("uncommitted", report.Uncommitted is null ? "null" : "[" + string.Join(", ", report.Uncommitted.Select(PythonJson.Quote)) + "]"),
        ];
        if (report.Reason is not null)
        {
            members.Add(KeyValuePair.Create("reason", Text(report.Reason)));
        }

        return Join(members).TrimEnd('\n');
    }

    // Exit 1 (D8): the ForgeError's code and detail, and `transient` true when the tries ran out on a transport error.
    private static string ErrorLine(ForgeClaimRequest request, ForgeError error)
    {
        var members = Base(request.Command, request.Repo, request.Issue, request.Holder, "error", null, null);
        members.Add(KeyValuePair.Create("error", Text(error.Code)));
        members.Add(KeyValuePair.Create("detail", Text(error.Detail)));
        members.Add(KeyValuePair.Create("transient", Flag(error.Transient)));
        if (request.Command == "acquire")
        {
            members.Add(KeyValuePair.Create("takeover", "null"));
        }

        return Join(members);
    }

    // Exit 2 (D8): `command` is the verb only for one of the five this host runs, `takeover` null for an acquire.
    private static string UsageLine(IReadOnlyList<string> argv, string message)
    {
        var members = Base(argv.Count > 0 && Verbs.Contains(argv[0]) ? argv[0] : null, null, null, null, "error", null, null);
        members.Add(KeyValuePair.Create("error", Text("usage")));
        members.Add(KeyValuePair.Create("detail", Text(message)));
        if (argv.Count > 0 && argv[0] == "acquire")
        {
            members.Add(KeyValuePair.Create("takeover", "null"));
        }

        return Join(members);
    }
}
