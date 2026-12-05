using global::System.Text;

namespace AgentTools.Hosts.Tests;

/// <summary>A <c>gh</c> script in a scratch directory for a real process to find on its PATH: it records each call's argv,
/// then either answers the owner-actions search after a sleep or fails with HTTP 502 (the fake gh of tests/test_owner_actions.py).</summary>
[global::System.Runtime.Versioning.UnsupportedOSPlatform("windows")]
public sealed class FakeGh : IDisposable
{
    private const string Script = """
        #!/bin/sh
        here=$(dirname "$0")
        printf '%s\0' "$@" > "$here/calls/$$"
        ps -o pgid= -p $$ | tr -d ' ' > "$here/group"
        if [ -f "$here/fail" ]; then
          echo "gh: Bad Gateway (HTTP 502)" >&2
          exit 1
        fi
        sleep "$(cat "$here/sleep")"
        cat "$here/answer.json"
        """;

    // A git that only records its calls: the statusline reads a checkout's remote from its files and must never start one.
    private const string GitScript = """
        #!/bin/sh
        here=$(dirname "$0")
        printf '%s\0' "$@" > "$here/git-calls/$$"
        exit 1
        """;

    private readonly DirectoryInfo directory = Directory.CreateTempSubdirectory("fake-gh-");

    public FakeGh()
    {
        Directory.CreateDirectory(Path.Combine(Folder, "calls"));
        File.WriteAllText(Path.Combine(Folder, "sleep"), "0");
        var program = Path.Combine(Folder, "gh");
        File.WriteAllText(program, Script + "\n");
        File.SetUnixFileMode(program, UnixFileMode.UserRead | UnixFileMode.UserWrite | UnixFileMode.UserExecute);
        Directory.CreateDirectory(Path.Combine(Folder, "git-calls"));
        var git = Path.Combine(Folder, "git");
        File.WriteAllText(git, GitScript + "\n");
        File.SetUnixFileMode(git, UnixFileMode.UserRead | UnixFileMode.UserWrite | UnixFileMode.UserExecute);
    }

    /// <summary>The directory to put first on a PATH.</summary>
    public string Folder => directory.FullName;

    /// <summary>The argv of every call so far, one list per call.</summary>
    public IReadOnlyList<IReadOnlyList<string>> Calls => Recorded("calls");

    /// <summary>The argv of every <c>git</c> call so far.</summary>
    public IReadOnlyList<IReadOnlyList<string>> GitCalls => Recorded("git-calls");

    private IReadOnlyList<IReadOnlyList<string>> Recorded(string folder) =>
    [
        .. Directory.GetFiles(Path.Combine(Folder, folder))
            .Select(file => (IReadOnlyList<string>)[.. Encoding.UTF8.GetString(File.ReadAllBytes(file)).Split('\0', StringSplitOptions.RemoveEmptyEntries)]),
    ];

    /// <summary>The process group of the last call's process, as that process saw it.</summary>
    public string Group => File.ReadAllText(Path.Combine(Folder, "group")).Trim();

    /// <summary>Answers a search with <paramref name="items"/> open owner-action items after <paramref name="seconds"/>.</summary>
    public void Answers(int items, int seconds)
    {
        var node = "{\"labels\": {\"totalCount\": 1, \"nodes\": [{\"name\": \"owner-action\"}]}, \"timelineItems\": {\"totalCount\": 0, \"nodes\": []}}";
        File.WriteAllText(
            Path.Combine(Folder, "answer.json"),
            "{\"data\": {\"repository\": {\"label\": {\"name\": \"owner-action\"}}, \"search\": {\"issueCount\": " + items
                + ", \"pageInfo\": {\"hasNextPage\": false, \"endCursor\": null}, \"nodes\": [" + string.Join(", ", Enumerable.Repeat(node, items)) + "]}}}");
        File.WriteAllText(Path.Combine(Folder, "sleep"), seconds.ToString(global::System.Globalization.CultureInfo.InvariantCulture));
    }

    /// <summary>Fails every call with <c>gh: Bad Gateway (HTTP 502)</c> and exit 1.</summary>
    public void Fails() => File.WriteAllText(Path.Combine(Folder, "fail"), "");

    public void Dispose() => directory.Delete(recursive: true);
}
