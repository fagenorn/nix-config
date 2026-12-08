<!-- Layer 1 stack shard: project-independent .NET traps, loaded for *.cs / *.csproj / *.slnx. Names no repo, service or folder; every entry is version-stamped and deleted once fixed. -->

# .NET

### NET1. Concurrency primitives (.NET 8+)

- `ConcurrentDictionary.GetOrAdd` may run the factory more than once under contention and discards the losers' values; when the factory allocates a resource, store `Lazy<T>` (`ExecutionAndPublication`).
- `_x ??= Build()` is not atomic either: use the same `Lazy<T>` or `Interlocked.CompareExchange`.
- Publish multi-field state as one immutable `record` swapped with `Volatile.Write`, read with `Volatile.Read`.
- `PeriodicTimer.WaitForNextTickAsync` throws `InvalidOperationException` while a previous call is pending (a losing `Task.WhenAny` arm): keep one tick task and replace it only once it completes.

### NET2. Async (.NET 8+)

Never wrap a sync method in `Task.Run` to fake async.

- CA2016, MA0040, MA0045, VSTHRD002, MA0155 and VSTHRD100 enforce the token forwarding, no blocking calls and no `async void`.

### NET3. Errors and dispatch (.NET 8+)

- CA1031 flags catching a general exception type.
- Adding a discriminator (flag, enum, subtype) to a shared exception type means auditing every handler: grep `catch (<Type>` and `is <Type>` (a base-type catch with a `when` filter matches only the second) and give each an explicit filter.

### NET4. Logging and telemetry (Microsoft.Extensions.Logging 8+, OpenTelemetry 1.x)

- RS0030 with `BannedSymbols` for `Console`, `Debug` and `Trace` keeps them out of production code.
- CA2254 requires a static log message template.
- Call `Activity.SetStatus(ActivityStatusCode.Error, message)` before throwing out of a span; backends filter failed spans on it.

### NET5. Testing (xUnit v3, RichardSzalay.MockHttp 7.x)

- `MockHttpMessageHandler.VerifyNoOutstandingExpectation()` only proves each `Expect` was met: an extra call is served by any `When` backend, else throws an opaque `MockHttpMatchException`. When the count is the contract, register a `When` matcher that covers every attempt (a one-shot `Expect` is consumed by the first call) and assert `GetMatchCount` on the `MockedRequest` it returns.
- Register test doubles with `TryAdd*` so a changed production registration does not collide.
- `NullLogger<T>.Instance` for `ILogger<T>` — don't mock the logger.

### NET11. Types and values

`long` for money in minor units and for token counts; `record` for immutable transport types; `required` members for invariants.

- CA1852, MA0053, IDE0161, IDE0290, IDE0300 to IDE0305, CA1507, IDE0029, IDE0270 and RS0030 for `DateTime.Now` enforce the rest.
