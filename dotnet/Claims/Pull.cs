using global::System.Numerics;

namespace AgentTools.Claims;

/// <summary>A pull request as the forge lists it: its number, state (<c>open</c> or <c>closed</c>), whether it merged, its
/// base branch, its head branch and sha, and whether the head branch lives in the base repository rather than in a fork.</summary>
public sealed record Pull(BigInteger Number, string State, bool Merged, string BaseRef, string HeadRef, string HeadSha, bool SameRepo = false);
