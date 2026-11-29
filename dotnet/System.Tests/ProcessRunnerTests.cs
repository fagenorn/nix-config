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
}
