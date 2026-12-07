using global::System.Runtime.InteropServices;
using Xunit;

namespace AgentTools.Hosts.Tests;

public sealed class TerminationTests
{
    [Fact]
    public void SigtermCancelsTheRunAndKeepsTheDefaultTerminationOff()
    {
        using var source = new CancellationTokenSource();
        var context = new PosixSignalContext(PosixSignal.SIGTERM);

        Termination.Handle(context, source);

        Assert.True(source.IsCancellationRequested);
        Assert.True(context.Cancel);
    }
}
