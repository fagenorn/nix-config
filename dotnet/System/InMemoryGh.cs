namespace AgentTools.System;

/// <summary>A scripted <see cref="IGh"/>: argv-keyed answers, with every answered call recorded.</summary>
public sealed class InMemoryGh : IGh
{
    private readonly List<(IReadOnlyList<string> Argv, ProcessResult Answer)> answers = [];
    private readonly List<(IReadOnlyList<string> Argv, Action Action)> actions = [];
    private readonly List<IReadOnlyList<string>> calls = [];

    public bool Unstartable { get; set; }

    public IReadOnlyList<IReadOnlyList<string>> Calls => calls.Select(call => (IReadOnlyList<string>)call.ToArray()).ToList();

    public void Respond(IReadOnlyList<string> argv, int exit = 0, string stdout = "", string stderr = "")
    {
        answers.RemoveAll(entry => Same(entry.Argv, argv));
        answers.Add((argv.ToArray(), new ProcessResult(exit, stdout, stderr, false)));
    }

    public void NotFound(IReadOnlyList<string> argv) => Respond(argv, exit: 1, stderr: "gh: Not Found (HTTP 404)");

    public void TimeOut(IReadOnlyList<string> argv)
    {
        answers.RemoveAll(entry => Same(entry.Argv, argv));
        answers.Add((argv.ToArray(), new ProcessResult(-1, "", "", true)));
    }

    public void WhenCalled(IReadOnlyList<string> argv, Action action) => actions.Add((argv.ToArray(), action));

    public Task<ProcessResult> RunAsync(IReadOnlyList<string> argv, CancellationToken cancellationToken)
    {
        cancellationToken.ThrowIfCancellationRequested();
        if (Unstartable)
        {
            throw new ProcessNotStarted("gh: not found");
        }

        calls.Add(argv.ToArray());
        var found = answers.Where(entry => Same(entry.Argv, argv)).Select(entry => entry.Answer).FirstOrDefault();
        var answer = found ?? new ProcessResult(64, "", $"unregistered gh call: {string.Join(" ", argv)}", false);
        foreach (var entry in actions.Where(entry => Same(entry.Argv, argv)).ToList())
        {
            entry.Action();
        }

        return Task.FromResult(answer);
    }

    private static bool Same(IReadOnlyList<string> left, IReadOnlyList<string> right) =>
        left.SequenceEqual(right, StringComparer.Ordinal);
}
