using AgentTools.System;
using AgentTools.Claims;
using Xunit;

namespace AgentTools.Console.Tests;

/// <summary><c>RunnerProcessTest</c> of the removed Python test_claim_takeover_old_shape, against the real <see cref="SessionRegistry"/> over a
/// temporary home, <c>/proc</c> and machine-id tree: a batch's runner is the nearest ancestor of this process that a record shows running.
/// Its ports: <c>test_ancestors_follow_the_parent_chain_up_to_init</c> (AncestorsFollowTheParentChainUpToInit),
/// <c>test_ancestors_without_procfs_ask_ps</c> (AncestorsWithoutProcfsAskPs) and, for the "none registered" subtest of
/// <c>test_the_runner_is_the_nearest_ancestor_with_a_running_record</c>, NoRunningRecordAmongTheAncestorsGivesEmptyFields; its other
/// half is SessionRegistryTests.ABatchsClaimRecordsTheNearestAncestorARecordShowsRunning and its sibling. The Python reads the ancestors
/// through <c>_ancestors</c>; here they are observed through the process fields of a batch holder, as the chain is private, and the
/// processes of the chain run in the registry so the first ancestor a record shows running names where the walk reached.</summary>
public sealed class SessionRunnerTests : IDisposable
{
    private const string Domain = "linux:abc123:pid:[4026531836]";
    private const int Own = 2168;

    private readonly string root = Directory.CreateTempSubdirectory("session-runner-").FullName;

    public SessionRunnerTests()
    {
        Directory.CreateDirectory(Path.Combine(Proc, "self", "ns"));
        FileBytes.Write(Path.Combine(Proc, "self", "stat"), "1 (self) S");
        File.CreateSymbolicLink(Path.Combine(Proc, "self", "ns", "pid"), "pid:[4026531836]");
        FileBytes.Write(MachineId, "abc123\n");
    }

    public void Dispose() => Directory.Delete(root, recursive: true);

    private string Proc => Path.Combine(root, "proc");

    private string MachineId => Path.Combine(root, "machine-id");

    private string Home => Path.Combine(root, "home");

    // A record naming the process; the pid domain and start time matter only to a host with /proc.
    private void Register(int pid)
    {
        var folder = Path.Combine(Home, ".claude", "sessions");
        Directory.CreateDirectory(folder);
        FileBytes.Write(
            Path.Combine(folder, pid + ".json"),
            $"{{\"sessionId\":\"s-{pid}\",\"cwd\":\"/w\",\"pid\":{pid},\"procStart\":\"976\",\"pidDomain\":\"{Domain}\"}}");
    }

    // /proc/<pid>/stat of a process started at 976: its name holds a space and a parenthesis, then the state, the parent and eighteen zeros up to the start time.
    private void Process(int pid, int parent)
    {
        Directory.CreateDirectory(Path.Combine(Proc, pid.ToString()));
        FileBytes.Write(Path.Combine(Proc, pid.ToString(), "stat"), $"{pid} (a b) c) S {parent} {string.Join(" ", Enumerable.Repeat("0", 17))} 976 0 0\n");
    }

    private IReadOnlyDictionary<string, string> Fields(HostSystem system) =>
        new SessionRegistry(system with { Home = Home, MachineId = MachineId, OwnPid = Own }, _ => null).ProcessFields("mbp/batch-x");

    [Fact]
    public void AncestorsFollowTheParentChainUpToInit()
    {
        // This process (2168) -> 2166 -> 2164 -> init; a record of init's process is never the runner, and ps is never asked.
        Process(Own, 2166);
        Process(2166, 2164);
        Process(2164, 1);
        Process(1, 0);
        Register(1);
        var asked = new List<string>();
        var system = new HostSystem
        {
            Proc = Proc,
            Run = (program, arguments) =>
            {
                asked.Add(program);
                return null;
            },
        };
        Assert.Empty(Fields(system));

        Register(2164); // the chain reaches 2164 through 2166, so the record of 2164 is the runner
        Assert.Equal(new Dictionary<string, string> { ["pid"] = "2164", ["pstart"] = "976" }, Fields(system));
        Assert.Empty(asked);
    }

    [Fact]
    public void AncestorsWithoutProcfsAskPs()
    {
        // No /proc tree: ps names each parent in turn, 2168 -> 2166 -> 2164 -> init.
        var bare = Directory.CreateDirectory(Path.Combine(root, "no-proc")).FullName;
        var parents = new Dictionary<string, string> { ["2168"] = " 2166\n", ["2166"] = " 2164\n", ["2164"] = " 1\n" };
        var calls = new List<(string Program, string[] Arguments)>();
        var system = new HostSystem
        {
            Proc = bare,
            Probe = pid => pid == 2164 ? ProcessState.Alive : ProcessState.Missing,
            Run = (program, arguments) =>
            {
                calls.Add((program, [.. arguments]));
                return parents.GetValueOrDefault(arguments[^1]);
            },
        };
        Register(1); // init's record: the walk stops before it
        Register(2164);

        var fields = Fields(system);

        Assert.Equal(new Dictionary<string, string> { ["pid"] = "2164", ["pstart"] = "976" }, fields);
        Assert.Equal("ps", calls[0].Program);
        Assert.Equal(["-o", "ppid=", "-p", "2168"], calls[0].Arguments);
        Assert.Equal(["2168", "2166", "2164"], calls.Select(call => call.Arguments[^1]));
    }

    [Fact]
    public void NoRunningRecordAmongTheAncestorsGivesEmptyFields()
    {
        // The chain 2168 -> 2166 -> init: the one record that runs belongs to 2167, which is no ancestor.
        Process(Own, 2166);
        Process(2166, 1);
        Process(2167, 1);
        Register(2167);
        var system = new HostSystem { Proc = Proc, Run = (_, _) => null };

        Assert.Empty(Fields(system));
    }
}
