<!-- Layer 1 stack shard, data access: loaded with dotnet.md when the governing project references Microsoft.EntityFrameworkCore or Npgsql. Project-independent; version-stamped; a fixed trap is deleted. -->

# .NET data access and serialization

### NET6. EF Core (9.x–10.x)

- ASP.NET Core scope validation throws only in Development, so a scoped service captured by a singleton still ships silently elsewhere.
- `ApplyConfigurationsFromAssembly` scans one assembly: a third-party entity in your `DbContext` keeps EF's default table name unless you configure it too.
- Postgres normalises `jsonb` on write, so a reconciler that recomputes, assigns and lets EF diff a `jsonb` column marks it modified every pass. Compare with `JsonNode.DeepEquals`, clear `IsModified`, and assert the concurrency token unchanged on a second pass.

### NET7. Raw SQL on Postgres (EF Core 10 + Npgsql 10)

Verify `SqlQuery<T>` against a real Postgres; EF InMemory hides these:

- A `null` interpolated parameter has no type (`42P18`): cast the parameter hole, `({x}::uuid IS NULL OR t.id = {x})`.
- Outside an explicit transaction each statement commits as it completes, so a transaction-scoped effect (`pg_try_advisory_xact_lock`, `LOCK TABLE`, deferred constraints) is gone before your code runs: wrap it in `BeginTransactionAsync` and `CommitAsync`.

### NET8. System.Text.Json (.NET 10)

- A `JsonElement` borrowed from a `JsonDocument` is invalid once that document is disposed. `.Clone()` before the element escapes the `using`.
- Give `JsonStringEnumConverter` an explicit naming policy, and keep a payload field enum-typed rather than `.ToString()` it.
- The MCP C# SDK (ModelContextProtocol 2.2.0) default serializer options carry a bare `JsonStringEnumConverter`, which outranks a type-level `[JsonConverter]`: structured tool results emit CLR enum names. Put the converter on the property or pass your own `SerializerOptions`.
