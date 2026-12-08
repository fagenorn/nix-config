using global::System.Diagnostics;
using Xunit;

namespace AgentTools.System.Tests;

public sealed class FileBytesTests : IDisposable
{
    private readonly string folder = Directory.CreateTempSubdirectory("file-bytes-").FullName;

    public void Dispose() => Directory.Delete(folder, recursive: true);

    [Fact]
    public async Task ANamedPipeIsReadSequentiallyToItsEnd()
    {
        var pipe = Path.Combine(folder, "body");
        using (var made = Process.Start("mkfifo", pipe)!)
        {
            await made.WaitForExitAsync(TestContext.Current.CancellationToken);
            Assert.Equal(0, made.ExitCode);
        }

        var payload = new byte[10_000];
        new Random(7).NextBytes(payload);
        var writer = Task.Run(
            async () =>
            {
                await using var stream = new FileStream(pipe, FileMode.Open, FileAccess.Write);
                await stream.WriteAsync(payload, TestContext.Current.CancellationToken);
            },
            TestContext.Current.CancellationToken);

        var read = await Task.Run(() => FileBytes.Read(pipe), TestContext.Current.CancellationToken);
        await writer;

        Assert.Equal(payload, read);
    }

    [Fact]
    public void AFileLongerThanAnArrayCanBeIsAnIOExceptionNotAnAllocationFailure()
    {
        var path = Path.Combine(folder, "sparse");
        using (var stream = new FileStream(path, FileMode.CreateNew))
        {
            stream.SetLength((long)Array.MaxLength + 1);
        }

        Assert.Throws<IOException>(() => FileBytes.Read(path));
    }
}
