using AgentTools.System;
using global::System.Text;

namespace AgentTools.Hosts.Tests;

/// <summary>A <c>gh</c> script in a scratch directory for a real process to find on its PATH: it records each call's argv,
/// and its own pid and parent's, then either answers the owner-actions search after a sleep, waits for <see cref="Release"/> (at most 20 s)
/// or fails with HTTP 502 (the fake gh of tests/test_owner_actions.py). The script uses only the shell's builtins, <c>dirname</c>, <c>sleep</c> and <c>cat</c>.</summary>
[global::System.Runtime.Versioning.UnsupportedOSPlatform("windows")]
public sealed class FakeGh : IDisposable
{
    private const string Script = """
        #!/bin/sh
        here=$(dirname "$0")
        printf '%s\0' "$@" > "$here/calls/$$"
        echo "$$ $PPID" > "$here/pids/$$"
        if [ -f "$here/fail" ]; then
          echo "gh: Bad Gateway (HTTP 502)" >&2
          exit 1
        fi
        if [ -f "$here/hold" ]; then
          waited=0
          while [ ! -f "$here/release" ] && [ "$waited" -lt 200 ]; do
            sleep 0.1
            waited=$((waited + 1))
          done
        else
          sleep "$(cat "$here/sleep")"
        fi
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
        Directory.CreateDirectory(Path.Combine(Folder, "pids"));
        FileBytes.Write(Path.Combine(Folder, "sleep"), "0");
        var program = Path.Combine(Folder, "gh");
        FileBytes.Write(program, Script + "\n");
        File.SetUnixFileMode(program, UnixFileMode.UserRead | UnixFileMode.UserWrite | UnixFileMode.UserExecute);
        Directory.CreateDirectory(Path.Combine(Folder, "git-calls"));
        var git = Path.Combine(Folder, "git");
        FileBytes.Write(git, GitScript + "\n");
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
            .Select(file => (IReadOnlyList<string>)[.. Encoding.UTF8.GetString(FileBytes.Read(file)).Split('\0', StringSplitOptions.RemoveEmptyEntries)]),
    ];

    /// <summary>The pid and the parent pid, as the script saw them, of every call so far.</summary>
    public IReadOnlyList<(int Pid, int Parent)> Pids =>
    [
        .. Directory.GetFiles(Path.Combine(Folder, "pids"))
            .Select(file => Encoding.UTF8.GetString(FileBytes.Read(file)).Split(' ', StringSplitOptions.TrimEntries | StringSplitOptions.RemoveEmptyEntries))
            .Where(parts => parts.Length == 2)
            .Select(parts => (int.Parse(parts[0], global::System.Globalization.CultureInfo.InvariantCulture), int.Parse(parts[1], global::System.Globalization.CultureInfo.InvariantCulture))),
    ];

    /// <summary>Answers a search with <paramref name="items"/> open owner-action items after <paramref name="seconds"/>.</summary>
    public void Answers(int items, int seconds)
    {
        Answer(items);
        FileBytes.Write(Path.Combine(Folder, "sleep"), seconds.ToString(global::System.Globalization.CultureInfo.InvariantCulture));
    }

    /// <summary>Holds every call, once it has recorded itself, until <see cref="Release"/>; it then answers with <paramref name="items"/> items.
    /// A held call releases itself after 20 s, so a test that fails leaves no process waiting.</summary>
    public void Holds(int items)
    {
        Answer(items);
        FileBytes.Write(Path.Combine(Folder, "hold"), "");
    }

    /// <summary>Lets every held call, now or later, answer.</summary>
    public void Release() => FileBytes.Write(Path.Combine(Folder, "release"), "");

    private void Answer(int items)
    {
        var node = "{\"labels\": {\"totalCount\": 1, \"nodes\": [{\"name\": \"owner-action\"}]}, \"timelineItems\": {\"totalCount\": 0, \"nodes\": []}}";
        FileBytes.Write(
            Path.Combine(Folder, "answer.json"),
            "{\"data\": {\"repository\": {\"label\": {\"name\": \"owner-action\"}}, \"search\": {\"issueCount\": " + items
                + ", \"pageInfo\": {\"hasNextPage\": false, \"endCursor\": null}, \"nodes\": [" + string.Join(", ", Enumerable.Repeat(node, items)) + "]}}}");
    }

    /// <summary>Fails every call with <c>gh: Bad Gateway (HTTP 502)</c> and exit 1.</summary>
    public void Fails() => FileBytes.Write(Path.Combine(Folder, "fail"), "");

    public void Dispose() => directory.Delete(recursive: true);
}
