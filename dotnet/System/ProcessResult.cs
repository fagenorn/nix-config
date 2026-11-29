namespace AgentTools.System;

public sealed record ProcessResult(int ExitCode, string Stdout, string Stderr, bool TimedOut);
