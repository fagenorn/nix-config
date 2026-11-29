// forge-issue (issue 697): file an issue and record its blocking edges natively, by database id, read back.
//
// Entry: the `forge-issue` subcommand of agent-tools, library `AgentTools.System` (`Forge`). Blocking
// edges go through the forge's dependencies endpoints instead of prose.
// `create --repo <owner/name> --title <t> --body-file <path> [--label <l>]... [--blocked-by <n>]...
// [--blocks <n>]...` files the issue and links it; `link --repo <owner/name> --issue <n>
// [--blocked-by <n>]... [--blocks <n>]...` adds the edges an existing issue lacks (and needs at
// least one edge). `--blocked-by <n>` records that the issue is blocked by #n, `--blocks <n>` that
// #n is blocked by the issue. `read --repo <owner/name> --issue <n>` posts nothing: it prints both
// lists of the issue as they stand (`read`, exit 0), with `missing_*` and `unexpected_*` empty and
// each blocker's state, and is the read a caller that orders work by blockers uses, since an edge
// `link` added is in no body.
//
// D1, identity on the wire: every link posts `issue_id=<database id>` of the blocker, read from
// `repos/<owner/name>/issues/<n>` (`.id`), never an issue number, which the dependencies endpoint
// would not accept as one. `create` posts one `blocked_by` link per `--blocked-by` on the new issue
// and one per `--blocks` on the blocked issue (the new issue's id as the blocker), in argv order,
// `--blocked-by` first; `link` reads the target's own id first, then posts only the edges whose
// blocker id is absent from its first read.
//
// D3, outcomes: exit 1 with `issue` null and an `error` other than `create_unconfirmed` filed
// nothing; exit 1 with `issue` set means that issue exists, so rerun `link` with it and never
// refile; a `ForgeError` of the filing call itself is `create_unconfirmed` (`issue` null, `detail`
// `<original code>: <original detail>`), because the request may have landed: look the title up on
// the forge before filing again. Nothing is linked after an unconfirmed filing.
//
// D6, validate first: `create` (and `link`) resolve every requested number to an issue of `--repo`
// before any POST, so a 404, a pull request (`not_an_issue`) or a payload answering another number
// (`payload_invalid`) files nothing.
//
// D7, read back: after posting, both lists of the issue (`dependencies/blocked_by` and
// `dependencies/blocking`) are read back; `create` succeeds (`created`, exit 0) only when each id
// set equals the requested one, `link` (`linked`) when it contains it; otherwise the verdict is
// `links_differ`, exit 1, with the issue number reported.
//
// D8, output: every call, a usage error included, prints exactly one line,
// `json.dumps(result, sort_keys=True)`, with exactly the keys `command`, `repo`, `issue`,
// `verdict`, `blocked_by`, `blocked_by_states`, `blocks`, `missing_blocked_by`, `missing_blocks`,
// `unexpected_blocked_by`, `unexpected_blocks`, `error` and `detail`. `blocked_by` and `blocks` are
// the read-back entries as sorted `<owner>/<name>#<n>` references (the owner and name come from each
// entry's `repository_url` after `/repos/`; null when no read-back happened); `blocked_by_states`
// (issue 964) is null except for `read`, where it maps every `blocked_by` reference to `open` or
// `closed`, the `state` of that entry in the same `dependencies/blocked_by` listing, and an entry
// whose `state` is neither fails the read as `payload_invalid`, so no blocker reads as closed
// unless the forge said so; `missing_*` are the requested
// numbers of `--repo` whose database id is absent from the read-back, sorted; `unexpected_*` are the
// references of read-back entries whose id was not requested, sorted (always empty for `link`).
// Exit 0 is `created`, `linked` or `read`, exit 1 a forge error (`verdict: "error"`, `error` the
// `ForgeError` code, `detail`) or `links_differ`, exit 2 usage (`error: "usage"`; a repeated number,
// `--issue` among its own edges, an empty title, an unreadable body file or a malformed flag, always
// before any `gh` call), exit 130 a cancelled run (which writes no line), and `-h`/`--help` prints
// argparse help and exits 0. Every `gh` child runs
// without `GITHUB_TOKEN` and `GH_TOKEN`, so the keyring credential answers.
//
// D11, home repository: a lookup is accepted only when its `repository_url` names `--repo`, because
// GitHub redirects a transferred issue's number to its new home, where the same number may be another
// issue whose database id would otherwise be posted and read back identically.
//
// D10, identity is the database id: an existing edge (`link`) and the read-back (`create` and
// `link`) match requested issues by `id`, never by `number`, so an issue of another repository
// sharing a requested number is neither an existing edge nor a confirmed link; it is reported as
// `unexpected_*` and the requested number as `missing_*`.
using Microsoft.Extensions.Logging;

namespace AgentTools.Claims;

/// <summary>Parses forge-issue's argv, runs it and writes its one line, or its help text; returns the exit code.</summary>
public sealed class ForgeIssueCommand(ForgeIssue issue, ILogger<ForgeIssueCommand> logger)
{
    private static readonly string[] Commands = ["create", "link", "read"];

    public async Task<int> RunAsync(IReadOnlyList<string> argv, TextWriter output, CancellationToken cancellationToken)
    {
        cancellationToken.ThrowIfCancellationRequested();
        var command = argv.Count > 0 && Commands.Contains(argv[0]) ? argv[0] : null;
        switch (ForgeIssueArguments.Parse(argv))
        {
            case HelpRequested help:
                await output.WriteAsync(help.Text);
                return ForgeIssueExit.Ok;
            case UsageRefused refused:
                logger.LogInformation("forge-issue usage refused: {Message}", refused.Message);
                await output.WriteAsync(PythonJson.Line(ForgeIssueResult.Failure(command, null, null, "usage", refused.Message)));
                return ForgeIssueExit.Usage;
            case RequestParsed parsed:
                var outcome = await issue.RunAsync(parsed.Request, cancellationToken);
                await output.WriteAsync(PythonJson.Line(outcome.Result));
                return outcome.Exit;
            default:
                throw new InvalidOperationException("unknown parsed arguments");
        }
    }
}
