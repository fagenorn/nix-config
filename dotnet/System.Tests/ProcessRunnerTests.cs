using Microsoft.Extensions.Logging.Abstractions;
using Xunit;

namespace AgentTools.System.Tests;

public sealed class ProcessRunnerTests
{
    [Fact]
    public async Task TheChildRunsWithoutTheClearedVariablesAndReportsItsOutput()
    {
        var oldToken = Environment.GetEnvironmentVariable("GITHUB_TOKEN");
        var oldGh = Environment.GetEnvironmentVariable("GH_TOKEN");
        Environment.SetEnvironmentVariable("GITHUB_TOKEN", "leak");
        Environment.SetEnvironmentVariable("GH_TOKEN", "leak");
        try
        {
            var result = await new ProcessRunner(NullLogger<ProcessRunner>.Instance).RunAsync(
                "/bin/sh",
                ["-c", "printf '%s|%s' \"${GITHUB_TOKEN-unset}\" \"${GH_TOKEN-unset}\"; printf err >&2; exit 3"],
                GhProcess.ClearedVariables,
                TimeSpan.FromSeconds(30),
                TestContext.Current.CancellationToken);

            Assert.Equal(new ProcessResult(3, "unset|unset", "err", false), result);
        }
        finally
        {
            Environment.SetEnvironmentVariable("GITHUB_TOKEN", oldToken);
            Environment.SetEnvironmentVariable("GH_TOKEN", oldGh);
        }
    }

    [Fact]
    [global::System.Runtime.Versioning.UnsupportedOSPlatform("windows")]
    public async Task TheRealGhIsStartedWithoutEitherTokenAndWithItsArguments()
    {
        var oldToken = Environment.GetEnvironmentVariable("GITHUB_TOKEN");
        var oldGh = Environment.GetEnvironmentVariable("GH_TOKEN");
        var directory = Directory.CreateTempSubdirectory("gh-fixture-");
        try
        {
            var fixture = Path.Combine(directory.FullName, "gh");
            await File.WriteAllTextAsync(fixture, "#!/bin/sh\nprintf '%s|%s|%s' \"${GITHUB_TOKEN-unset}\" \"${GH_TOKEN-unset}\" \"$*\"\n", TestContext.Current.CancellationToken);
            File.SetUnixFileMode(fixture, UnixFileMode.UserRead | UnixFileMode.UserWrite | UnixFileMode.UserExecute);
            Environment.SetEnvironmentVariable("GITHUB_TOKEN", "leak");
            Environment.SetEnvironmentVariable("GH_TOKEN", "leak");

            var result = await new GhProcess(new ProcessRunner(NullLogger<ProcessRunner>.Instance), fixture)
                .RunAsync(["api", "repos/o/r/issues/1"], TestContext.Current.CancellationToken);

            Assert.Equal(new ProcessResult(0, "unset|unset|api repos/o/r/issues/1", "", false), result);
        }
        finally
        {
            Environment.SetEnvironmentVariable("GITHUB_TOKEN", oldToken);
            Environment.SetEnvironmentVariable("GH_TOKEN", oldGh);
            directory.Delete(recursive: true);
        }
    }

    [Fact]
    public async Task ARunCancelledBeforeItStartsStartsNothing()
    {
        using var cancelled = new CancellationTokenSource();
        await cancelled.CancelAsync();

        // A program that cannot start would be a ProcessNotStarted, so the cancellation is seen before the start.
        await Assert.ThrowsAnyAsync<OperationCanceledException>(() => new ProcessRunner(NullLogger<ProcessRunner>.Instance).RunAsync(
            "/nonexistent/never-started",
            [],
            [],
            TimeSpan.FromSeconds(30),
            cancelled.Token));
    }

    [Fact]
    public async Task ADescendantHoldingTheOutputOpenDoesNotHoldTheRunPastItsTimeout()
    {
        var watch = global::System.Diagnostics.Stopwatch.StartNew();

        var result = await new ProcessRunner(NullLogger<ProcessRunner>.Instance, TimeSpan.FromMilliseconds(500)).RunAsync(
            "/bin/sh",
            ["-c", "sleep 4 & exit 0"],
            [],
            TimeSpan.FromMilliseconds(500),
            TestContext.Current.CancellationToken);

        Assert.True(result.TimedOut);
        Assert.True(watch.Elapsed < TimeSpan.FromSeconds(3), $"the run took {watch.Elapsed}");
    }

    [Fact]
    [global::System.Runtime.Versioning.UnsupportedOSPlatform("windows")]
    public async Task StartDetachedTruncatesTheLog()
    {
        var directory = Directory.CreateTempSubdirectory("start-detached-");
        try
        {
            var log = Path.Combine(directory.FullName, "run.log");
            await File.WriteAllTextAsync(log, "earlier text that is much longer than the child's output\n", TestContext.Current.CancellationToken);
            // The child stands in for the tool: it reports its argument, a caller variable, the marker, its directory and stdin.
            var script = "printf 'out:%s:%s:%s:%s:' \"$1\" \"$CALLER\" \"$" + ProcessRunner.DetachedMarker + "\" \"$(pwd)\"; cat | wc -c | tr -d ' '; printf err >&2";
            var runner = new ProcessRunner(NullLogger<ProcessRunner>.Instance, self: ["/bin/sh", "-c", script, "self"]);

            runner.StartDetached(["refresh"], log, new Dictionary<string, string> { ["CALLER"] = "kept" });

            var expected = "out:refresh:kept:1:/:0\nerr";
            var seen = "";
            for (var attempt = 0; attempt < 300 && seen != expected; attempt++)
            {
                await Task.Delay(100, TestContext.Current.CancellationToken);
                seen = await File.ReadAllTextAsync(log, TestContext.Current.CancellationToken);
            }

            Assert.Equal(expected, seen);
        }
        finally
        {
            directory.Delete(recursive: true);
        }
    }

    [Fact]
    [global::System.Runtime.Versioning.UnsupportedOSPlatform("windows")]
    public async Task StartDetachedAnswersTheChildsPidWithItsStreamsInDevNull()
    {
        var directory = Directory.CreateTempSubdirectory("start-detached-pid-");
        try
        {
            var written = Path.Combine(directory.FullName, "pid");
            // The wrapper execs the tool, so the pid the child writes for itself is the pid the start answers.
            var runner = new ProcessRunner(NullLogger<ProcessRunner>.Instance, self: ["/bin/sh", "-c", "printf %s \"$$\" > \"$PIDFILE\"", "self"]);

            var pid = runner.StartDetached([], "/dev/null", new Dictionary<string, string> { ["PIDFILE"] = written });

            var seen = "";
            for (var attempt = 0; attempt < 300 && seen == ""; attempt++)
            {
                await Task.Delay(100, TestContext.Current.CancellationToken);
                try
                {
                    seen = await File.ReadAllTextAsync(written, TestContext.Current.CancellationToken);
                }
                catch (Exception failure) when (failure is IOException or UnauthorizedAccessException)
                {
                    // Not written yet.
                }
            }

            Assert.Equal(seen, pid.ToString(global::System.Globalization.CultureInfo.InvariantCulture));
        }
        finally
        {
            directory.Delete(recursive: true);
        }
    }

    [Fact]
    [global::System.Runtime.Versioning.UnsupportedOSPlatform("windows")]
    public void StartDetachedFailsWhenTheLogCannotBeOpened()
    {
        var directory = Directory.CreateTempSubdirectory("start-detached-");
        try
        {
            var log = Directory.CreateDirectory(Path.Combine(directory.FullName, "run.log")).FullName;
            var runner = new ProcessRunner(NullLogger<ProcessRunner>.Instance, self: ["/bin/sh", "-c", "exit 0", "self"]);

            var failure = Record.Exception(() => runner.StartDetached(["refresh"], log, new Dictionary<string, string>()));

            // The statusline reports exactly these two kinds as a failed spawn, before any child is started.
            Assert.True(failure is IOException or UnauthorizedAccessException, $"{failure}");
        }
        finally
        {
            directory.Delete(recursive: true);
        }
    }

    [Fact]
    [global::System.Runtime.Versioning.UnsupportedOSPlatform("windows")]
    public void StartDetachedFailsWhenTheToolIsMissing()
    {
        var directory = Directory.CreateTempSubdirectory("start-detached-");
        try
        {
            var log = Path.Combine(directory.FullName, "run.log");
            var runner = new ProcessRunner(NullLogger<ProcessRunner>.Instance, self: [Path.Combine(directory.FullName, "no-such-tool")]);

            Assert.Throws<ProcessNotStarted>(() => runner.StartDetached(["refresh"], log, new Dictionary<string, string>()));
        }
        finally
        {
            directory.Delete(recursive: true);
        }
    }

    [Fact]
    [global::System.Runtime.Versioning.UnsupportedOSPlatform("windows")]
    public async Task StartDetachedChildSurvivesAHangUpBeforeItHasItsOwnSession()
    {
        var directory = Directory.CreateTempSubdirectory("start-detached-");
        try
        {
            var log = Path.Combine(directory.FullName, "run.log");
            var runner = new ProcessRunner(NullLogger<ProcessRunner>.Instance, self: ["/bin/sh", "-c", "kill -HUP $$; echo survived", "self"]);

            runner.StartDetached([], log, new Dictionary<string, string>());

            var seen = "";
            for (var attempt = 0; attempt < 300 && seen != "survived\n"; attempt++)
            {
                await Task.Delay(100, TestContext.Current.CancellationToken);
                seen = await File.ReadAllTextAsync(log, TestContext.Current.CancellationToken);
            }

            Assert.Equal("survived\n", seen);
        }
        finally
        {
            directory.Delete(recursive: true);
        }
    }

    [Fact]
    [global::System.Runtime.Versioning.UnsupportedOSPlatform("windows")]
    public async Task StartDetachedKeepsALockOnAnInheritedDescriptorFromTheCallersReleaseToTheChildsEnd()
    {
        var directory = Directory.CreateTempSubdirectory("start-detached-");
        try
        {
            var log = Path.Combine(directory.FullName, "run.log");
            var lockFile = Path.Combine(directory.FullName, "claim");
            // The child is slow to do anything: a lock handed over by name would be free for its whole start.
            var runner = new ProcessRunner(NullLogger<ProcessRunner>.Instance, self: ["/bin/sh", "-c", "sleep 1; echo \"$HELD\"", "self"]);
            var held = new FileStream(lockFile, FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);

            runner.StartDetached([], log, new Dictionary<string, string>(), ("HELD", held.SafeFileHandle));
            held.Dispose();

            Assert.False(Free(lockFile), "the child holds the lock the caller released");
            for (var attempt = 0; attempt < 300 && !Free(lockFile); attempt++)
            {
                await Task.Delay(100, TestContext.Current.CancellationToken);
            }

            Assert.True(Free(lockFile), "the lock ends with the child");
            Assert.True(int.TryParse((await File.ReadAllTextAsync(log, TestContext.Current.CancellationToken)).Trim(), out var number) && number > 2);
        }
        finally
        {
            directory.Delete(recursive: true);
        }
    }

    [Fact]
    [global::System.Runtime.Versioning.UnsupportedOSPlatform("windows")]
    public void StartDetachedFailsWhenTheToolCannotBeExecuted()
    {
        var directory = Directory.CreateTempSubdirectory("start-detached-");
        try
        {
            var log = Path.Combine(directory.FullName, "run.log");
            var tool = Path.Combine(directory.FullName, "tool");
            File.WriteAllText(tool, "#!/bin/sh\n");
            File.SetUnixFileMode(tool, UnixFileMode.UserRead | UnixFileMode.UserWrite);
            var runner = new ProcessRunner(NullLogger<ProcessRunner>.Instance, self: [tool]);

            Assert.Throws<ProcessNotStarted>(() => runner.StartDetached(["refresh"], log, new Dictionary<string, string>()));
        }
        finally
        {
            directory.Delete(recursive: true);
        }
    }

    private static bool Free(string path)
    {
        try
        {
            using var _ = File.OpenHandle(path, FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
            return true;
        }
        catch (IOException)
        {
            return false;
        }
    }
}
