using Xunit;

namespace AgentTools.Claims.Tests;

/// <summary>Collection that runs with no other test of the assembly: the test below sets repository selectors in this process's
/// environment, which a concurrent real git run would otherwise inherit.</summary>
[CollectionDefinition(nameof(RepositoryProgramTests), DisableParallelization = true)]
public sealed class RepositoryProgramCollection;

/// <summary>The real runner <see cref="RepositoryProgram.Run"/> over a real child process.</summary>
[Collection(nameof(RepositoryProgramTests))]
public sealed class RepositoryProgramTests
{
    // The nine selectors of the Python's REPOSITORY_ENV.
    private static readonly string[] Selectors =
    [
        "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_PREFIX", "GIT_IMPLICIT_WORK_TREE",
    ];

    [Fact]
    [global::System.Runtime.Versioning.UnsupportedOSPlatform("windows")]
    public void AGitCommandRunsWithoutRepositorySelectors()
    {
        var saved = Selectors.ToDictionary(name => name, Environment.GetEnvironmentVariable);
        try
        {
            foreach (var name in Selectors)
            {
                Environment.SetEnvironmentVariable(name, "/leaked/" + name);
            }

            var script = string.Join("; ", Selectors.Select(name => $"printf '%s\\n' \"${{{name}-unset}}\"")) + "; printf '%s\\n' \"$PATH\"";
            var output = RepositoryProgram.Run("/bin/sh", ["-c", script]);

            Assert.NotNull(output);
            Assert.Equal(
                [.. Selectors.Select(_ => "unset"), Environment.GetEnvironmentVariable("PATH")],
                output.Split('\n', StringSplitOptions.RemoveEmptyEntries));
        }
        finally
        {
            foreach (var (name, value) in saved)
            {
                Environment.SetEnvironmentVariable(name, value);
            }
        }
    }

    [Fact]
    [global::System.Runtime.Versioning.UnsupportedOSPlatform("windows")]
    public void OutputBytesThatAreNotUtf8SurviveAsDistinctText()
    {
        // `caf` + byte E9 (not UTF-8), `caf` + a literal backslash and "xe9", `caf` + the UTF-8 bytes of é.
        var output = RepositoryProgram.Run("/bin/sh", ["-c", "printf 'caf\\351.txt\\000caf\\\\xe9.txt\\000caf\\303\\251.txt'"]);

        Assert.Equal("caf\uDCE9.txt\0caf\\xe9.txt\0caf\u00e9.txt", output);
        Assert.True(RepositoryProgram.HasEscapedBytes("caf\uDCE9.txt"));
        Assert.False(RepositoryProgram.HasEscapedBytes("caf\\xe9.txt"));
        Assert.False(RepositoryProgram.HasEscapedBytes("caf\u00e9 \U0001F600"));
    }
}
