using global::System.Numerics;

namespace AgentTools.Claims;

/// <summary>One <c>forge-claim land</c> invocation, already validated: the action and the <c>--repo</c>, <c>--branch</c> and
/// <c>--sha</c> every action takes, then the flags and numbers of the actions that read them (the Python's argparse
/// namespace, with each default the Python gives).</summary>
public sealed record LandRequest(string Action, string Repo, string Branch, string Sha)
{
    public bool Wait { get; init; }

    public bool Release { get; init; }

    public bool FollowHead { get; init; }

    public bool Lease { get; init; }

    public bool KeepPlace { get; init; }

    public BigInteger? Since { get; init; }

    public BigInteger? Pr { get; init; }

    public BigInteger Seconds { get; init; }

    public bool Detach { get; init; }

    public BigInteger? Owner { get; init; }

    public string? OwnerStart { get; init; }
}
