<!-- Layer 1 stack shard, MCP: loaded with dotnet.md when the governing project references ModelContextProtocol. Project-independent; version-stamped; a fixed trap is deleted. -->

# .NET MCP

### NET13. MCP C# SDK (ModelContextProtocol 2.2.0)

- The MCP C# SDK (ModelContextProtocol 2.2.0) default serializer options carry a bare `JsonStringEnumConverter`, which outranks a type-level `[JsonConverter]`: structured tool results emit CLR enum names. Put the converter on the property or pass your own `SerializerOptions`.
