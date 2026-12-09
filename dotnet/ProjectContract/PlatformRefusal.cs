namespace AgentTools.ProjectContract;

/// <summary>One violation of a platform data file: where (a JSON pointer) and what.</summary>
public sealed record Violation(string Pointer, string Message);

/// <summary>One refusal from a platform data-file reader: a stable repair id and an ordered, non-empty violation list.</summary>
public sealed class PlatformRefusal(string repairId, IReadOnlyList<Violation> violations) : Exception(repairId)
{
    public string RepairId { get; } = repairId;

    public IReadOnlyList<Violation> Violations { get; } = violations;
}
