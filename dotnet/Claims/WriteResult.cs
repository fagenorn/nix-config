using global::System.Numerics;

namespace AgentTools.Claims;

/// <summary>What <see cref="ForgeMarkers.WriteAsync"/> settled: whether the write won, its own comment id and the winning marker, if any.</summary>
public sealed record WriteResult(bool Won, BigInteger OwnId, Marker? Winner);
