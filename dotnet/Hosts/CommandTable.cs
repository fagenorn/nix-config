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
    private static readonly IReadOnlyDictionary<string, Func<IReadOnlyList<string>, TextWriter, IGh, ILoggerFactory, CancellationToken, Task<int>>> Verbatim =
        new Dictionary<string, Func<IReadOnlyList<string>, TextWriter, IGh, ILoggerFactory, CancellationToken, Task<int>>>(StringComparer.Ordinal)
        {
            ["forge-issue"] = (rest, output, gh, loggers, cancellationToken) =>
                new ForgeIssueCommand(
                    new ForgeIssue(new Forge(gh, loggers.CreateLogger<Forge>()), loggers.CreateLogger<ForgeIssue>()),
                    loggers.CreateLogger<ForgeIssueCommand>()).RunAsync(rest, output, cancellationToken),
            ["forge-claim"] = (rest, output, gh, loggers, cancellationToken) =>
            {
                var forge = new Forge(gh, loggers.CreateLogger<Forge>());
                return new ForgeClaimCommand(
                    new ForgeClaim(forge, ForgeClaimHost()),
                    loggers.CreateLogger<ForgeClaimCommand>(),
                    land: new ForgeLand(forge, null, new LandProcesses(Environment.GetEnvironmentVariable))).RunAsync(rest, output, cancellationToken);
            },
        };

    /// <summary>The host forge-claim runs on: this machine's identity and git reads, and its holder liveness read through the
    /// console's <see cref="SessionRegistry"/>.</summary>
    public static ClaimHost ForgeClaimHost() =>
        new(new SessionRegistry(new HostSystem(), Environment.GetEnvironmentVariable), Environment.GetEnvironmentVariable);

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
        CancellationToken cancellationToken)
    {
        if (args.Count > 0 && Verbatim.TryGetValue(args[0], out var handler))
        {
            return await handler([.. args.Skip(1)], output, gh, loggers, cancellationToken);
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
        commands.SetAction(parse =>
        {
            if (parse.GetValue(json))
            {
                output.WriteLine(JsonSerializer.Serialize(Ids));
                return 0;
            }

            foreach (var id in Ids)
            {
                output.WriteLine(id);
            }

            return 0;
        });

        return new RootCommand("The agent helper command line") { commands };
    }
}
