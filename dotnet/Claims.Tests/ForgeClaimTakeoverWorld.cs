using global::System.Text.Json.Nodes;
using AgentTools.Claims;
using Microsoft.Extensions.Logging.Abstractions;
using Xunit;
using Verdict = AgentTools.Claims.SessionReading;

namespace AgentTools.Claims.Tests;

/// <summary>The takeover world of the forge-claim tests, as <c>TakeoverWorld</c> of tests/test_forge_claims_takeover.py: the whole
/// <see cref="ForgeClaimCommand"/> over <see cref="ForgeClaimWorld"/> and the production <see cref="ClaimHost"/>, whose identity
/// comes from an environment map, whose worktree report comes from a git script answering <c>origin</c>, <c>worktree list</c> and
/// <c>status</c>, and whose liveness is a <see cref="ScriptedLiveness"/>. Every test therefore reads the JSON line the user sees.
/// The caller is the session <see cref="TakerSession"/> of sprint <see cref="Sprint"/>, running as process 2164 started at 976.</summary>
internal sealed class ForgeClaimTakeoverWorld
{
    public const string Sprint = "0123456789abcdef";
    public const string Dead = "0d0d0d0d-dead";
    public const string TakerSession = "0e0e0e0e-taker";
    public const string Branch = "issue-7-x";
    public const string Worktree = "/srv/repo/.worktrees/issue-7-x";
    public const string Old = "2026-11-01T00:00:00Z"; // the world's server now is 2026-11-06T10:00:00Z

    public const string OriginCall = "remote get-url origin";
    public const string ListCall = "worktree list --porcelain -z";
    public const string StatusCall = $"-C {Worktree} status --porcelain -z --untracked-files=all";

    public static readonly string Listing =
        "worktree /srv/repo\0HEAD " + new string('a', 40) + "\0branch refs/heads/main\0\0worktree " + Worktree
        + "\0HEAD " + new string('b', 40) + "\0branch refs/heads/issue-7-x\0\0";

    public static readonly IReadOnlyList<string> Push = ["api", $"repos/{ForgeClaimWorld.Slug}/activity?ref=refs/heads/{Branch}&activity_type=push&per_page=1"];
    public static readonly IReadOnlyList<string> Prs = ["api", $"repos/{ForgeClaimWorld.Slug}/pulls?state=all&head=octo:{Branch}&per_page=100"];

    /// <summary>This machine's short name, as the production host reads it; a claim holder is on this host when it starts with it.</summary>
    public static string ThisHost { get; } = new ClaimHost(_ => null, new StubLiveness()).ThisHost;

    public static string DeadHolder => $"{ThisHost}/session-dead";

    public static string Taker => $"{ThisHost}/session-taker";

    /// <summary>The claim body of the dead holder: its session, sprint and recorded process 2165 started at 976.</summary>
    public static string DeadClaim() =>
        ForgeClaimWorld.ClaimBody(
            DeadHolder,
            KeyValuePair.Create("branch", Branch),
            KeyValuePair.Create("session", Dead),
            KeyValuePair.Create("sprint", Sprint),
            KeyValuePair.Create("pid", "2165"),
            KeyValuePair.Create("pstart", "976"));

    public ForgeClaimTakeoverWorld(params JsonObject[] comments)
    {
        Gh = new ForgeClaimWorld(comments);
        Environment = new Dictionary<string, string?> { ["CLAUDE_CODE_SESSION_ID"] = TakerSession, ["CONSOLE_SPRINT_ID"] = Sprint };
        Liveness = new ScriptedLiveness();
        Liveness.ProcessOf(Taker, KeyValuePair.Create("pid", "2164"), KeyValuePair.Create("pstart", "976"));
        Git = new GitScript(() => Gh.Mutations().Count);
        Host = new ClaimHost(name => Environment.GetValueOrDefault(name), Liveness, Git.Run);
    }

    public ForgeClaimWorld Gh { get; }

    public Dictionary<string, string?> Environment { get; }

    public ScriptedLiveness Liveness { get; }

    public GitScript Git { get; }

    public ClaimHost Host { get; }

    /// <summary>The pauses the command took between its tries, in order.</summary>
    public List<TimeSpan> Slept { get; } = [];

    /// <summary>Registers the activity reads a status makes: no push and no pull request.</summary>
    public void StatusReady()
    {
        Gh.Reply(Push, "[]");
        Gh.Reply(Prs, "[]");
    }

    public Task<(int Exit, JsonObject Line)> AcquireAsync(CancellationToken cancellationToken, string? holder = null, string? branch = Branch) =>
        RunAsync(["acquire", "--repo", ForgeClaimWorld.Slug, "--issue", ForgeClaimWorld.Issue.ToString(), "--holder", holder ?? Taker, .. branch is null ? Array.Empty<string>() : ["--branch", branch]], cancellationToken);

    public Task<(int Exit, JsonObject Line)> StatusAsync(CancellationToken cancellationToken, string? holder = null) =>
        RunAsync(["status", "--repo", ForgeClaimWorld.Slug, "--issue", ForgeClaimWorld.Issue.ToString(), "--holder", holder ?? Taker], cancellationToken);

    public Task<(int Exit, JsonObject Line)> RenewAsync(CancellationToken cancellationToken, string holder) =>
        RunAsync(["renew", "--repo", ForgeClaimWorld.Slug, "--issue", ForgeClaimWorld.Issue.ToString(), "--holder", holder], cancellationToken);

    /// <summary>Runs <paramref name="action"/> once, right after the <paramref name="nth"/> listing of the issue's comments returns:
    /// another caller's write lands between that read and the caller's next one.</summary>
    public void AfterListing(int nth, Func<Task> action) => Gh.After(argv => argv.SequenceEqual(ForgeMarkersWorld.List), nth, action);

    /// <summary>Posts <paramref name="body"/> as a comment of another caller, which the call log of <see cref="Gh"/> does not record.</summary>
    public Task AppendAsync(string body, CancellationToken cancellationToken) => Gh.Store.RunAsync(ForgeClaimWorld.Post(body), cancellationToken);

    /// <summary>Rewrites the body of comment <paramref name="id"/> as another caller's edit, which the call log of <see cref="Gh"/> does not record.</summary>
    public Task RewriteAsync(int id, string body, CancellationToken cancellationToken) => Gh.Store.RunAsync(ForgeClaimWorld.Patch(id, body), cancellationToken);

    /// <summary>One run of the command line and the one JSON line it printed.</summary>
    public async Task<(int Exit, JsonObject Line)> RunAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken)
    {
        var command = new ForgeClaimCommand(new ForgeClaim(Gh.Forge, Host), NullLogger<ForgeClaimCommand>.Instance, (delay, _) =>
        {
            Slept.Add(delay);
            return Task.CompletedTask;
        });
        var output = new StringWriter();
        var exit = await command.RunAsync(argv, output, cancellationToken);
        return (exit, (JsonObject)JsonNode.Parse(output.ToString())!);
    }
}

/// <summary>The three git programs the production host runs, answered from what the test sets (null: the program fails), with each
/// call recorded without its <c>--no-optional-locks</c> prefix and the number of mutations the forge had seen when it ran.</summary>
internal sealed class GitScript(Func<int> mutations)
{
    public string? Origin { get; set; } = "git@github.com:octo/widgets.git\n";

    public string? Listing { get; set; } = ForgeClaimTakeoverWorld.Listing;

    public string? Status { get; set; } = " M a.py\0?? new.txt\0";

    public List<string> Calls { get; } = [];

    public List<int> MutationsBefore { get; } = [];

    public string? Run(string program, IReadOnlyList<string> arguments)
    {
        Assert.Equal("git", program);
        Assert.Equal("--no-optional-locks", arguments[0]);
        var call = string.Join(" ", arguments.Skip(1));
        Calls.Add(call);
        MutationsBefore.Add(mutations());
        return call switch
        {
            ForgeClaimTakeoverWorld.OriginCall => Origin,
            ForgeClaimTakeoverWorld.ListCall => Listing,
            ForgeClaimTakeoverWorld.StatusCall => Status,
            _ => null,
        };
    }
}

/// <summary>A <see cref="StubLiveness"/> that answers per session, per recorded process and per holder: a recorded process is read
/// before the session, and what neither names reads unreadable. It counts its readings and can answer every later one another way.</summary>
internal sealed class ScriptedLiveness : StubLiveness
{
    private readonly Dictionary<string, Verdict> sessions = [];
    private readonly Dictionary<long, Verdict> processes = [];
    private readonly Dictionary<string, IReadOnlyDictionary<string, string>> fields = [];
    private readonly List<(string Worktree, string Session)> held = [];
    private (int Reads, Verdict To)? change;

    /// <summary>How many times the session was read.</summary>
    public int Reads { get; private set; }

    /// <summary>The session and recorded process each reading was asked about, in order.</summary>
    public List<(string? Session, long? Pid)> Asked { get; } = [];

    public void Read(string session, Verdict reading) => sessions[session] = reading;

    public void ReadPid(long pid, Verdict reading) => processes[pid] = reading;

    /// <summary>From the reading after the <paramref name="reads"/>th on, every reading answers <paramref name="to"/>.</summary>
    public void ChangeAfter(int reads, Verdict to) => change = (reads, to);

    public void ProcessOf(string holder, params KeyValuePair<string, string>[] process) => fields[holder] = process.ToDictionary(pair => pair.Key, pair => pair.Value);

    /// <summary>A running session of <paramref name="session"/> works in <paramref name="worktree"/>: it holds the worktree for every caller but itself.</summary>
    public void Hold(string worktree, string session = "0c0c0c0c-another") => held.Add((worktree, session));

    public override Verdict SessionReading(string? session, string caller, long? pid, string? start)
    {
        Reads++;
        Asked.Add((session, pid));
        if (change is { } later && Reads > later.Reads)
        {
            return later.To;
        }

        if (pid is { } process && processes.TryGetValue(process, out var byProcess))
        {
            return byProcess;
        }

        return session is not null && sessions.TryGetValue(session, out var bySession) ? bySession : base.SessionReading(session, caller, pid, start);
    }

    public override IReadOnlyDictionary<string, string> ProcessFields(string? holder) =>
        holder is not null && fields.TryGetValue(holder, out var named) ? named : base.ProcessFields(holder);

    public override bool WorktreeHeld(string? worktree, string caller) => worktree is not null && held.Any(entry => entry.Worktree == worktree && entry.Session != caller) || base.WorktreeHeld(worktree, caller);
}
