<!-- Layer 1 stack shard, AI frameworks: loaded with dotnet.md when the governing project references Microsoft.Agents.AI or Microsoft.Extensions.AI. Project-independent; version-stamped; a fixed trap is deleted. -->

# .NET AI framework seams

### NET9. Framework seams (Microsoft.Agents.AI 1.11, Microsoft.Extensions.AI 10.x)

A base-class default can silently change what an override is handed: read the constructor's defaults first. `UseOpenTelemetry()` on the `IChatClient` builder already emits model, latency and token spans.

- `AIContextProvider`'s `provideInputMessageFilter` defaults to `External` messages only, so session history never reaches `ProvideAIContextAsync` unless you pass the filter.
- A `DelegatingChatClient` that inspects responses overrides both `GetResponseAsync` and `GetStreamingResponseAsync`; an `AIAgent` subclass overrides `RunCoreAsync`/`RunCoreStreamingAsync`, not `RunAsync`.
- A child workflow is `Workflow.BindAsExecutor(id)` (failures arrive as `SubworkflowErrorEvent`); human-in-the-loop is `RequestInfoEvent`, `request.CreateResponse(...)`, `SendResponseAsync(...)`. Grep `~/.nuget/packages/<id>/<version>/lib/net*/*.xml` before building.
- An inner executor exception arrives as `ExecutorFailedEvent` on the stream, not as a throw: every stream consumer logs it and fails the run.
- Agent nodes speak `ChatMessage`/`TurnToken`, typed executors POCOs; an edge straight between them hangs silently. Put an adapter executor on it that emits `new TurnToken(emitEvents: true)`.

### NET10. `FunctionInvokingChatClient` (Microsoft.Extensions.AI 10.5-10.8)

- `MaximumIterationsPerRequest` defaults to 40; at the cap the client strips function tools and makes one more call whose ordinary `ChatResponse` reads as success. Detect the cap yourself.
- `FunctionInvocationContext.Iteration` is 0-indexed despite its doc: the last iteration a function sees is `MaximumIterationsPerRequest - 1`.
- `FunctionInvoker` is null by default; a wrapper falls back to `ctx.Function.InvokeAsync(ctx.Arguments, ct)` itself.
- Tool exceptions never cross this client: they become `FunctionResultContent` errors (default 3 in a row; 0 rethrows but ends tool retries), and a tool's `OperationCanceledException` is swallowed while the caller's token is live. Signal out of band with `ctx.Terminate = true` and a recorder.
- An `AsyncLocal` assignment deep in the dispatch never reaches the caller: set the slot once to a mutable holder and mutate its fields.
