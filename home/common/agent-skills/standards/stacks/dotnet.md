<!-- Layer 1 stack shard: project-independent .NET traps, loaded for *.cs / *.csproj / *.slnx. Names no repo, service or folder; every entry is version-stamped and deleted once fixed. -->

# .NET

### NET1. Concurrency primitives (.NET 8+)

- `ConcurrentDictionary.GetOrAdd` may run the factory more than once under contention and discards the losers' values; when the factory allocates a resource, store `Lazy<T>` (`ExecutionAndPublication`).
- `_x ??= Build()` is not atomic either: use the same `Lazy<T>` or `Interlocked.CompareExchange`.
- Publish multi-field state as one immutable `record` swapped with `Volatile.Write`, read with `Volatile.Read`.
- `PeriodicTimer.WaitForNextTickAsync` throws `InvalidOperationException` while a previous call is pending (a losing `Task.WhenAny` arm): keep one tick task and replace it only once it completes.

### NET2. Async (.NET 8+)

Never wrap a sync method in `Task.Run` to fake async.

### NET3. Errors and dispatch (.NET 8+)

- Adding a discriminator (flag, enum, subtype) to a shared exception type means auditing every handler: grep `catch (<Type>` and `is <Type>` (a base-type catch with a `when` filter matches only the second) and give each an explicit filter.

### NET4. Logging and telemetry (Microsoft.Extensions.Logging 8+, OpenTelemetry 1.x)

- Call `Activity.SetStatus(ActivityStatusCode.Error, message)` before throwing out of a span; backends filter failed spans on it.

### NET5. Testing (xUnit v3)

- Register test doubles with `TryAdd*` so a changed production registration does not collide.
- `NullLogger<T>.Instance` for `ILogger<T>` — don't mock the logger.

### NET11. Types and values

`long` for money in minor units and for token counts; `record` for immutable transport types; `required` members for invariants.
