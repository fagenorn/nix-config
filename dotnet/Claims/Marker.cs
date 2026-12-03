using global::System.Numerics;

namespace AgentTools.Claims;

/// <summary>A comment that carries a marker: its id, kind, ordered fields, whole body and UTC update time.</summary>
public sealed record Marker(
    BigInteger CommentId,
    string Kind,
    IReadOnlyList<KeyValuePair<string, string>> Fields,
    string Body,
    DateTimeOffset UpdatedAt);
