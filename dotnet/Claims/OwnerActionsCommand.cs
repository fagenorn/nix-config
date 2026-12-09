// owner-actions: the owner-action counts of the fleet's repositories, kept in a cache a status line reads.
//
// Entry: the `owner-actions` subcommand of agent-tools. `refresh [--repo <owner/name>]` runs one search per
// repository through `gh` and rewrites its cache entry (`OwnerActions.RefreshAsync`); without `--repo` it takes
// every slug of the project registry in sorted order and attempts each, even after one fails. It prints one line,
// `json.dumps({"refreshed": [<slug>...], "failed": [{"repo": <slug>, "error": <code>}...]}, sort_keys=True)`, and
// one `owner-actions: <slug>: <error>` line per failure on stderr: `cache_write` for an IO failure, and for an
// unreadable registry `owner-actions: registry: ...` with `"repo": null`. It exits 0 when nothing failed, 1 otherwise.
// Usage and help are argparse's: help on stdout with exit 0, a refusal as the parser's usage and
// `<prog>: error: <message>` on stderr with exit 2, before any `gh` call.
using global::System.Globalization;
using AgentTools.ProjectContract;
using AgentTools.System;
using Microsoft.Win32.SafeHandles;
using static AgentTools.Claims.Argparse;

namespace AgentTools.Claims;

/// <summary>Parses owner-actions' argv, runs the verb and writes its line, its diagnostics or its help; returns the exit.</summary>
/// <param name="forge">The transport of the refresh's searches.</param>
/// <param name="starter">How <c>statusline</c> starts the detached refresh.</param>
/// <param name="input">The status-line JSON <c>statusline</c> reads; the process's stdin when null.</param>
public sealed class OwnerActionsCommand(Forge forge, IRefreshStarter starter, TextReader? input = null)
{
    private const string Prog = "owner-actions";

    private static readonly Option Help = new(["-h", "--help"], "help");
    private static readonly Option Repo = new(["--repo"], "repo");

    private static readonly string[] Commands = ["refresh", "statusline"];

    private sealed record Refused(string Usage, string Prog, string Message) : ParsedArguments;

    private sealed record RefreshParsed(string? Repo) : ParsedArguments;

    private sealed record StatuslineParsed : ParsedArguments;

    public async Task<int> RunAsync(IReadOnlyList<string> argv, TextWriter output, TextWriter error, CancellationToken cancellationToken)
    {
        cancellationToken.ThrowIfCancellationRequested();
        switch (Parse(argv))
        {
            case HelpRequested help:
                await output.WriteAsync(help.Text);
                return 0;
            case Refused refused:
                await error.WriteAsync($"{refused.Usage}{refused.Prog}: error: {refused.Message}\n");
                return 2;
            case RefreshParsed refresh:
                return await RefreshAsync(refresh.Repo, output, error, cancellationToken);
            case StatuslineParsed:
                return await StatuslineAsync(output, error, cancellationToken);
            default:
                throw new InvalidOperationException("unknown parsed arguments");
        }
    }

    private async Task<int> StatuslineAsync(TextWriter output, TextWriter error, CancellationToken cancellationToken)
    {
        string text;
        try
        {
            text = await OwnerActions.StatuslineAsync(await (input ?? Console.In).ReadToEndAsync(cancellationToken), starter, error, cancellationToken: cancellationToken);
        }
        catch (Exception failure) when (failure is not OperationCanceledException)
        {
            // Everything but the expected blank cases is reported with its trace, and nothing is printed (P10).
            await error.WriteAsync($"{failure}\n");
            return 1;
        }

        await output.WriteAsync(text);
        return 0;
    }

    private async Task<int> RefreshAsync(string? repo, TextWriter output, TextWriter error, CancellationToken cancellationToken)
    {
        // A refresh a statusline started inherited that statusline's claim, and holds it until it exits (P7). Gh runs
        // started below inherit the descriptor too, and a gh that outlives the refresh would keep the claim a little longer.
        using var claim = Environment.GetEnvironmentVariable(OwnerActions.ClaimVariable) is { Length: > 0 } claimed
            && int.TryParse(claimed, NumberStyles.None, CultureInfo.InvariantCulture, out var descriptor) && descriptor > 2
                ? new SafeFileHandle(descriptor, ownsHandle: true)
                : null;
        var refreshed = new List<string>();
        var failed = new List<(string? Repo, string Error)>();
        IReadOnlyList<string> slugs;
        if (repo is not null)
        {
            slugs = [repo];
        }
        else
        {
            try
            {
                slugs = [.. OwnerActions.FleetSlugs().Order(StringComparer.Ordinal)];
            }
            catch (PlatformRefusal refusal)
            {
                slugs = [];
                failed.Add((null, "registry"));
                await error.WriteAsync($"owner-actions: registry: {refusal.Message}\n");
            }
        }

        foreach (var slug in slugs)
        {
            try
            {
                await OwnerActions.RefreshAsync(forge, slug, cancellationToken);
                refreshed.Add(slug);
            }
            catch (ForgeError refusal)
            {
                failed.Add((slug, refusal.Code));
                await error.WriteAsync($"owner-actions: {slug}: {refusal.Message}\n");
            }
            catch (Exception refusal) when (refusal is IOException or UnauthorizedAccessException)
            {
                failed.Add((slug, "cache_write"));
                await error.WriteAsync($"owner-actions: {slug}: cache_write: {refusal.Message}\n");
            }
        }

        var failures = failed.Select(f => $"{{\"error\": {PythonJson.Quote(f.Error)}, \"repo\": {(f.Repo is null ? "null" : PythonJson.Quote(f.Repo))}}}");
        await output.WriteAsync($"{{\"failed\": [{string.Join(", ", failures)}], \"refreshed\": [{string.Join(", ", refreshed.Select(PythonJson.Quote))}]}}\n");
        return failed.Count > 0 ? 1 : 0;
    }

    private static ParsedArguments Parse(IReadOnlyList<string> argv)
    {
        try
        {
            return ParseCore([.. argv]);
        }
        catch (Stop stop)
        {
            // A refusal that reached here came from the root parser.
            return stop.Result is UsageRefused refused ? new Refused(OwnerActionsHelp.Usage(OwnerActionsHelp.Root), Prog, refused.Message) : stop.Result;
        }
    }

    private static ParsedArguments ParseCore(string[] argv)
    {
        var unrecognized = new List<string>();
        string? command = null;
        var rest = argv.Length;
        for (var i = 0; i < argv.Length; i++)
        {
            if (argv[i] == "--")
            {
                if (i + 1 < argv.Length)
                {
                    command = argv[i + 1];
                    rest = i + 2;
                }

                break;
            }

            var token = Classify(argv[i], [Help]);
            if (token.Kind == Kind.Value)
            {
                command = argv[i];
                rest = i + 1;
                break;
            }

            if (token.Kind == Kind.Unknown)
            {
                unrecognized.Add(argv[i]);
                continue;
            }

            Reached(token, OwnerActionsHelp.Root);
        }

        if (command is null)
        {
            throw Refuse("the following arguments are required: command");
        }

        if (!Commands.Contains(command))
        {
            throw Refuse($"argument command: invalid choice: {PythonRepr.Of(command)} (choose from {string.Join(", ", Commands)})");
        }

        var refreshing = command == "refresh";
        var (options, help) = refreshing ? ((Option[])[Help, Repo], OwnerActionsHelp.Refresh) : ([Help], OwnerActionsHelp.Statusline);
        var repo = ParseSubcommand(options, help, $"{Prog} {command}", argv[rest..], unrecognized);
        if (unrecognized.Count > 0)
        {
            throw Refuse($"unrecognized arguments: {string.Join(' ', unrecognized)}");
        }

        return refreshing ? new RefreshParsed(repo) : new StatuslineParsed();
    }

    /// <summary>The last <c>--repo</c> given, or null. A refusal of the subparser carries its own usage and prog.</summary>
    private static string? ParseSubcommand(Option[] options, string help, string prog, string[] argv, List<string> unrecognized)
    {
        try
        {
            string? repo = null;
            for (var i = 0; i < argv.Length; i++)
            {
                if (argv[i] == "--")
                {
                    unrecognized.AddRange(argv[i..]);
                    break;
                }

                var token = Classify(argv[i], options);
                if (token.Kind is Kind.Value or Kind.Unknown)
                {
                    unrecognized.Add(argv[i]);
                    continue;
                }

                Reached(token, help);
                var option = token.Option!;
                string raw;
                if (token.Explicit is not null)
                {
                    raw = token.Explicit;
                }
                else if (i + 1 < argv.Length && argv[i + 1] != "--" && Classify(argv[i + 1], options).Kind == Kind.Value)
                {
                    raw = argv[++i];
                }
                else
                {
                    throw Refuse($"argument {string.Join('/', option.Names)}: expected one argument");
                }

                repo = GitHubRemote.SlugPattern.IsMatch(raw) ? raw : throw Refuse($"argument --repo: not an owner/name slug: {PythonRepr.Of(raw)}");
            }

            return repo;
        }
        catch (Stop stop) when (stop.Result is UsageRefused refused)
        {
            throw new Stop(new Refused(OwnerActionsHelp.Usage(help), prog, refused.Message));
        }
    }
}
