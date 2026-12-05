using global::System.Text;
using AgentTools.ProjectContract;
using Xunit;

namespace AgentTools.ProjectContract.Tests;

/// <summary>The one atomic writer, AgentPlatform.WriteAtomically (python/agent_tools/project_contract/agent_platform.py write_atomically).</summary>
public sealed class WriteAtomicallyTests
{
    [Fact]
    [global::System.Runtime.Versioning.UnsupportedOSPlatform("windows")]
    public void ReplacesTheTargetWholeKeepingAnExistingMode()
    {
        var root = Directory.CreateTempSubdirectory("write-atomically-").FullName;
        try
        {
            var target = Path.Combine(root, "nested", "dir", "entry.json");
            Directory.CreateDirectory(Path.GetDirectoryName(target)!);
            File.WriteAllText(target, "the old and much longer content\n");
            File.SetUnixFileMode(target, UnixFileMode.UserRead | UnixFileMode.UserWrite | UnixFileMode.GroupRead | UnixFileMode.OtherRead);

            AgentPlatform.WriteAtomically(target, Encoding.UTF8.GetBytes("new\n"));

            Assert.Equal("new\n", File.ReadAllText(target));
            Assert.Equal(
                UnixFileMode.UserRead | UnixFileMode.UserWrite | UnixFileMode.GroupRead | UnixFileMode.OtherRead,
                File.GetUnixFileMode(target));

            var created = Path.Combine(root, "missing", "parent", "file.txt");
            AgentPlatform.WriteAtomically(created, [1, 2, 3]);

            Assert.Equal(new byte[] { 1, 2, 3 }, File.ReadAllBytes(created));
            Assert.Empty(Directory.GetFiles(root, ".resolve-project.*.tmp", SearchOption.AllDirectories));
        }
        finally
        {
            Directory.Delete(root, recursive: true);
        }
    }

    [Fact]
    [global::System.Runtime.Versioning.UnsupportedOSPlatform("windows")]
    public async Task WritingNeverLoosensTheProcessUmaskForOtherFiles()
    {
        var root = Directory.CreateTempSubdirectory("write-atomically-umask-").FullName;
        try
        {
            // What a plain create gives under the process's own umask, before any writer runs.
            var baseline = Path.Combine(root, "baseline");
            File.WriteAllText(baseline, "");
            var expected = File.GetUnixFileMode(baseline);
            var writer = Task.Run(() =>
            {
                for (var i = 0; i < 3000; i++)
                {
                    AgentPlatform.WriteAtomically(Path.Combine(root, "written", $"{i}.json"), [1]);
                }
            }, TestContext.Current.CancellationToken);
            var loosened = new List<string>();
            // The writer task itself ends the loop, however it ends (a fault or a cancellation too), and the count bounds the files made.
            for (var i = 0; !writer.IsCompleted && i < 100_000; i++)
            {
                var path = Path.Combine(root, $"other-{i}");
                File.WriteAllText(path, "");
                if (File.GetUnixFileMode(path) != expected)
                {
                    loosened.Add(path);
                }
            }

            await writer;
            var after = Path.Combine(root, "after");
            File.WriteAllText(after, "");

            Assert.Empty(loosened);
            Assert.Equal(expected, File.GetUnixFileMode(after));
        }
        finally
        {
            Directory.Delete(root, recursive: true);
        }
    }
}
