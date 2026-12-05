using System.Runtime.InteropServices;
using AgentTools.Hosts;
using AgentTools.System;
using Microsoft.Extensions.Logging;
using Microsoft.Extensions.Logging.Abstractions;

Session.DetachWhenMarked();

ILoggerFactory loggers = NullLoggerFactory.Instance;
using var source = new CancellationTokenSource();
Console.CancelKeyPress += (_, e) =>
{
    e.Cancel = true;
    source.Cancel();
};
using var termination = PosixSignalRegistration.Create(PosixSignal.SIGTERM, context => Termination.Handle(context, source));

try
{
    return await CommandTable.RunAsync(
        args,
        Console.Out,
        new GhProcess(new ProcessRunner(loggers.CreateLogger<ProcessRunner>())),
        loggers,
        source.Token);
}
catch (OperationCanceledException) when (source.IsCancellationRequested)
{
    return 130;
}
