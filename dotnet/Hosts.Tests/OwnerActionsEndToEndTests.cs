using global::System.Diagnostics;
using global::System.Globalization;
using global::System.Text;
using AgentTools.System;
using Xunit;

namespace AgentTools.Hosts.Tests;

/// <summary>Real <c>owner-actions statusline</c> processes against a fake <c>gh</c>: the detached child really runs
/// (tests/test_owner_actions.py <c>StatuslineEndToEndTest</c>). Each test's HOME is a scratch directory deleted with it.</summary>
[global::System.Runtime.Versioning.UnsupportedOSPlatform("windows")]
public sealed class OwnerActionsEndToEndTests : IDisposable
{
    private const string Slug = "octo/widgets";
    private const string Printed = "owner 1 (oldest 2d)\n";

    private readonly string root = Directory.CreateTempSubdirectory("owner-actions-e2e-").FullName;
    private readonly FakeGh gh = new();
    private readonly string widgets;
    private readonly string stem;

    public OwnerActionsEndToEndTests()
    {
        widgets = Path.Combine(root, "widgets");
        Directory.CreateDirectory(Path.Combine(widgets, ".git"));
        File.WriteAllText(Path.Combine(widgets, ".git", "config"), $"[remote \"origin\"]\n\turl = git@github.com:{Slug}.git\n");
        var state = Path.Combine(Home, ".agents", "state");
        Directory.CreateDirectory(Path.Combine(state, "fleet"));
        File.WriteAllText(
            Path.Combine(state, "fleet", "registry.json"),
            $"{{\"projects\":[{{\"project_id\":\"p0\",\"root\":\"{widgets}\"}}],\"schema_version\":1}}\n");
        stem = Path.Combine(state, "owner-actions", "octo", "widgets");
        Directory.CreateDirectory(Path.GetDirectoryName(stem)!);
        var oldest = DateTime.UtcNow.AddDays(-2).AddMinutes(-1).ToString("yyyy-MM-dd'T'HH:mm:ss'Z'", CultureInfo.InvariantCulture);
        File.WriteAllText(
            Entry,
            $"{{\"answered\": 0, \"count\": 1, \"oldest\": \"{oldest}\", \"repo\": \"{Slug}\", \"schema_version\": 2}}\n");
        File.SetLastWriteTimeUtc(Entry, DateTime.UtcNow.AddMinutes(-20));
    }

    private string Home => Path.Combine(root, "home");

    private string Entry => stem + ".json";

    private string Claim => stem + ".refresh";

    private string Log => stem + ".log";

    public void Dispose()
    {
        gh.Dispose();
        Directory.Delete(root, recursive: true);
    }

    private Process Start()
    {
        var host = Path.GetFileNameWithoutExtension(Environment.ProcessPath) == "dotnet"
            ? Environment.ProcessPath!
            : Environment.GetEnvironmentVariable("DOTNET_HOST_PATH") ?? "dotnet";
        var info = new ProcessStartInfo(host)
        {
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            UseShellExecute = false,
        };
        info.ArgumentList.Add(Path.Combine(AppContext.BaseDirectory, "agent-tools.dll"));
        info.ArgumentList.Add("owner-actions");
        info.ArgumentList.Add("statusline");
        info.Environment["HOME"] = Home;
        info.Environment["PATH"] = gh.Folder + Path.PathSeparator + Environment.GetEnvironmentVariable("PATH");
        return Process.Start(info)!;
    }

    private static async Task<(int Code, string Out, string Err)> FinishAsync(Process process, string cwd)
    {
        await process.StandardInput.WriteAsync($"{{\"cwd\": \"{cwd}\"}}");
        process.StandardInput.Close();
        var output = process.StandardOutput.ReadToEndAsync(TestContext.Current.CancellationToken);
        var error = process.StandardError.ReadToEndAsync(TestContext.Current.CancellationToken);
        using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(10));
        await process.WaitForExitAsync(timeout.Token);
        var result = (process.ExitCode, await output, await error);
        process.Dispose();
        return result;
    }

    private bool ClaimFree()
    {
        try
        {
            using var _ = File.OpenHandle(Claim, FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
            return true;
        }
        catch (IOException)
        {
            return false;
        }
    }

    private static async Task WaitForAsync(Func<bool> condition, string message)
    {
        for (var attempt = 0; attempt < 200; attempt++)
        {
            if (condition())
            {
                return;
            }

            await Task.Delay(100, TestContext.Current.CancellationToken);
        }

        Assert.Fail(message);
    }

    /// <summary>Asserts the one <c>gh</c> call is the search of <see cref="Slug"/>: its whole argv but the query text, which the Claims tests pin.</summary>
    private void AssertOneSearch()
    {
        var call = Assert.Single(gh.Calls);
        Assert.Equal(10, call.Count);
        Assert.Equal(["api", "graphql", "-f"], call.Take(3));
        Assert.StartsWith("query=", call[3], StringComparison.Ordinal);
        Assert.Equal(
            ["-f", "owner=octo", "-f", "name=widgets", "-f", "search=repo:octo/widgets is:open label:owner-action,agent:human-required,owner-answered"],
            call.Skip(4));
        Assert.Empty(gh.GitCalls);
    }

    private bool Refreshed() => Encoding.UTF8.GetString(FileBytes.Read(Entry)).Contains("\"count\": 2", StringComparison.Ordinal) && ClaimFree();

    [Fact]
    public async Task ReturnsBeforeTheRefreshFinishes()
    {
        gh.Holds(items: 2);
        try
        {
            var watch = Stopwatch.StartNew();

            var result = await FinishAsync(Start(), widgets);
            watch.Stop();

            Assert.True(watch.Elapsed < TimeSpan.FromSeconds(1.5), $"the statusline took {watch.Elapsed}");
            Assert.Equal((0, Printed, ""), result);

            // The gh is held, so its process is alive to be read, with no process started to read it.
            await WaitForAsync(() => gh.Pids.Count > 0, "the detached refresh never ran gh");
            var (pid, parent) = Assert.Single(gh.Pids);
            var group = ProcessGroup.Of(pid);
            Assert.True(group > 0, $"getpgid of the gh gave {group}");
            Assert.NotEqual(ProcessGroup.Of(0), group); // the refresh has a session of its own
            Assert.Equal(parent, group); // gh's parent is the refresh child, which leads that session
            // A group of its own is not a session of its own: the refresh child must have made itself the leader of a new session.
            var session = ProcessGroup.SessionOf(pid);
            Assert.True(session > 0, $"getsid of the gh gave {session}");
            Assert.NotEqual(ProcessGroup.SessionOf(0), session);
            Assert.Equal(parent, session);
            Assert.False(ClaimFree(), "the refresh child holds the claim the statusline took, from its start to its end");
        }
        finally
        {
            gh.Release();
        }

        await WaitForAsync(Refreshed, "the detached refresh never rewrote the cache and released the claim");
        AssertOneSearch();
        Assert.Contains("\"refreshed\": [\"octo/widgets\"]", File.ReadAllText(Log));
    }

    [Fact]
    public async Task ConcurrentProcessesStartOneRefresh()
    {
        gh.Answers(items: 2, seconds: 2);
        var processes = Enumerable.Range(0, 4).Select(_ => Start()).ToList();

        // Every input is released at once, so the four claim attempts overlap instead of following each other's exit.
        var results = await Task.WhenAll(processes.Select(process => FinishAsync(process, widgets)));

        Assert.All(results, result => Assert.Equal((0, Printed, ""), result));
        await WaitForAsync(Refreshed, "the detached refresh never rewrote the cache and released the claim");
        AssertOneSearch();
    }

    [Fact]
    public async Task ASecondCallAfterAFailedRefreshStartsNothing()
    {
        gh.Fails();
        var before = File.ReadAllBytes(Entry);

        Assert.Equal((0, Printed, ""), await FinishAsync(Start(), widgets));
        await WaitForAsync(() => gh.Calls.Count > 0 && ClaimFree(), "the failed refresh never finished");
        var log = File.ReadAllBytes(Log);
        Assert.Contains("gh_failed", File.ReadAllText(Log));
        var claim = File.ReadAllBytes(Claim);

        Assert.Equal((0, Printed, ""), await FinishAsync(Start(), widgets));

        // A start always rewrites the attempt time first, so an unchanged claim proves none happened.
        Assert.Equal(claim, File.ReadAllBytes(Claim));
        Assert.True(ClaimFree());
        AssertOneSearch();
        Assert.Equal(before, File.ReadAllBytes(Entry));
        Assert.Equal(log, File.ReadAllBytes(Log));
    }

    [Fact]
    public async Task ALogThatCannotBeOpenedIsOneReportedSpawnFailure()
    {
        Directory.CreateDirectory(Log); // a directory where the log goes

        var (code, output, error) = await FinishAsync(Start(), widgets);

        Assert.Equal((0, Printed), (code, output));
        Assert.StartsWith($"owner-actions: refresh spawn for {Slug} failed: ", error, StringComparison.Ordinal);
        Assert.Single(error.TrimEnd('\n').Split('\n'));
        Assert.Empty(gh.Calls);
        Assert.True(ClaimFree());
    }
}
