namespace AgentTools.ProjectContract;

/// <summary>One project of the fleet registry, as the file declares it. The schema is closed, so these members are all there is.</summary>
public sealed record RegistryEntry(string ProjectId, string Root, BranchOverride? BranchOverride);

/// <summary>How a registration reached its branch: the optional closed record of an entry.</summary>
public sealed record BranchOverride(string Branch, string DefaultBranch, string Reason);
