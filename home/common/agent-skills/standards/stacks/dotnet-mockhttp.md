<!-- Layer 1 stack shard, MockHttp: loaded with dotnet.md when the governing project references RichardSzalay.MockHttp. Project-independent; version-stamped; a fixed trap is deleted. -->

# .NET MockHttp

### NET12. MockHttp (RichardSzalay.MockHttp 7.x)

- `MockHttpMessageHandler.VerifyNoOutstandingExpectation()` only proves each `Expect` was met: an extra call is served by any `When` backend, else throws an opaque `MockHttpMatchException`. When the count is the contract, register a `When` matcher that covers every attempt (a one-shot `Expect` is consumed by the first call) and assert `GetMatchCount` on the `MockedRequest` it returns.
