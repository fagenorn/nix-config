using System.CommandLine;
using System.Text.Json;
using AgentTools.Claims;
using AgentTools.Console;
using AgentTools.System;
using Microsoft.Extensions.Logging;

namespace AgentTools.Hosts;

public static class CommandTable
{
    // Commands whose tokens after the name reach their handler unparsed: no System.CommandLine help or @ files.
    private static readonly IReadOnlyDictionary<string, Func<IReadOnlyList<string>, TextWriter, IGh, ILoggerFactory, Func<string, string?>, CancellationToken, Task<int>>> Verbatim =
        new Dictionary<string, Func<IReadOnlyList<string>, TextWriter, IGh, ILoggerFactory, Func<string, string?>, CancellationToken, Task<int>>>(StringComparer.Ordinal)
        {
            ["forge-issue"] = (rest, output, gh, loggers, _, cancellationToken) =>
                new ForgeIssueCommand(
                    new ForgeIssue(new Forge(gh, loggers.CreateLogger<Forge>()), loggers.CreateLogger<ForgeIssue>()),
                    loggers.CreateLogger<ForgeIssueCommand>()).RunAsync(rest, output, cancellationToken),
            ["forge-claim"] = (rest, output, gh, loggers, environment, cancellationToken) =>
            {
                // One clock for the land lock and the command's retry backoffs: under replay both advance it without waiting.
                var clock = new LandClock(environment);
                var forge = new Forge(gh, loggers.CreateLogger<Forge>());
                var runner = new ProcessRunner(loggers.CreateLogger<ProcessRunner>());
                return new ForgeClaimCommand(
                    new ForgeClaim(forge, ForgeClaimHost(environment)),
                    loggers.CreateLogger<ForgeClaimCommand>(),
                    clock.SleepAsync,
                    new ForgeLand(forge, clock, new LandProcesses(
                        environment,
                        LandOwner.PsOnPath(runner),
                        arguments => runner.StartDetached(arguments, "/dev/null", new Dictionary<string, string>()),
                        new HostSystem().Probe))).RunAsync(rest, output, cancellationToken);
            },
            ["owner-actions"] = (rest, output, gh, loggers, _, cancellationToken) =>
                new OwnerActionsCommand(
                    new Forge(gh, loggers.CreateLogger<Forge>()),
                    new DetachedRefreshStarter(new ProcessRunner(loggers.CreateLogger<ProcessRunner>()))).RunAsync(rest, output, global::System.Console.Error, cancellationToken),
        };

    /// <summary>forge-claim's host over this machine: the holder liveness it reads is Console's session registry.</summary>
    public static ClaimHost ForgeClaimHost(Func<string, string?> environment) =>
        new(environment, new SessionRegistry(new HostSystem(), environment));

    public static IReadOnlyList<string> Ids { get; } = Build(TextWriter.Null)
        .Subcommands
        .Select(command => command.Name)
        .Concat(Verbatim.Keys)
        .Order(StringComparer.Ordinal)
        .ToArray();

    public static async Task<int> RunAsync(
        IReadOnlyList<string> args,
        TextWriter output,
        IGh gh,
        ILoggerFactory loggers,
        CancellationToken cancellationToken,
        Func<string, string?>? environment = null)
    {
        if (args.Count > 0 && Verbatim.TryGetValue(args[0], out var handler))
        {
            return await handler([.. args.Skip(1)], output, gh, loggers, environment ?? Environment.GetEnvironmentVariable, cancellationToken);
        }

        return await Build(output).Parse([.. args]).InvokeAsync(cancellationToken: cancellationToken);
    }

    public static RootCommand Build(TextWriter output)
    {
        var json = new Option<bool>("--json")
        {
            Description = "Write the listing as a JSON array",
        };
        var commands = new Command("commands", "List the command table") { json };
        commands.SetAction(async (parse, cancellationToken) =>
        {
            if (parse.GetValue(json))
            {
                await output.WriteLineAsync(JsonSerializer.Serialize(Ids).AsMemory(), cancellationToken);
                return 0;
            }

            foreach (var id in Ids)
            {
                await output.WriteLineAsync(id.AsMemory(), cancellationToken);
            }

            return 0;
        });

        return new RootCommand("The agent helper command line") { commands };
    }
}
