using AgentTools.System;
using global::System.Runtime.InteropServices;
using global::System.Text;
using global::System.Text.Json;
using AgentTools.ProjectContract;
using Xunit;

namespace AgentTools.ProjectContract.Tests;

/// <summary>The cases of tests/fixtures/fleet-registry-cases.json, the file the Python case reads too.</summary>
public sealed class AgentPlatformFixtureTests
{
    [DllImport("libc", EntryPoint = "mkfifo", SetLastError = true)]
    private static extern int Mkfifo([MarshalAs(UnmanagedType.LPUTF8Str)] string path, uint mode);

    [Fact]
    public void EveryFixtureCaseHolds()
    {
        var fixture = Fixture();
        var ids = new List<string>();
        var failures = new List<string>();

        foreach (var (section, check) in new (string, Action<JsonElement>)[]
        {
            ("state_root", CheckStateRoot), ("registry", CheckRegistry),
        })
        {
            Assert.NotEmpty(fixture.GetProperty(section).EnumerateArray());
            foreach (var found in fixture.GetProperty(section).EnumerateArray())
            {
                var id = found.GetProperty("id").GetString()!;
                ids.Add(id);
                try
                {
                    check(found);
                }
#pragma warning disable CA1031 // Every failure of a fixture case, whatever its type, is recorded under its id so one run names all failing cases.
                catch (Exception error)
#pragma warning restore CA1031
                {
                    failures.Add($"{id}: {error.Message}");
                }
            }
        }

        Assert.Equal(ids.Count, ids.Distinct().Count());
        Assert.Empty(failures);
    }

    private static JsonElement Fixture()
    {
        var root = AppContext.BaseDirectory;
        while (!global::System.IO.File.Exists(Path.Combine(root, "AgentTools.slnx")))
        {
            root = Path.GetDirectoryName(root.TrimEnd(Path.DirectorySeparatorChar))
                ?? throw new DirectoryNotFoundException("no AgentTools.slnx above " + AppContext.BaseDirectory);
        }

        var path = Path.GetFullPath(Path.Combine(root, "..", "tests", "fixtures", "fleet-registry-cases.json"));
        return JsonDocument.Parse(FileBytes.Read(path)).RootElement.Clone();
    }

    private static void CheckStateRoot(JsonElement found)
    {
        var home = found.GetProperty("home").GetString()!;
        Assert.Equal(found.GetProperty("expect").GetString(), AgentPlatform.StateRoot(home));
    }

    private static void CheckRegistry(JsonElement found)
    {
        var scratch = Directory.CreateTempSubdirectory("fleet-registry-");
        try
        {
            var home = Path.Combine(scratch.FullName, "home");
            Directory.CreateDirectory(home);
            Build(home, found.GetProperty("setup"));
            var homeValue = found.GetProperty("home").GetString() switch
            {
                "temp" => home,
                "relative" => "relative-home",
                "empty" => "",
                "linked" => Path.Combine(scratch.FullName, "link", "..", "home"),
                var other => throw new InvalidOperationException("unknown home form " + other),
            };
            var expect = found.GetProperty("expect");

            if (expect.TryGetProperty("refused", out var refused))
            {
                var refusal = Assert.Throws<PlatformRefusal>(() => AgentPlatform.ReadRegistry(homeValue));
                Assert.Equal(refused.GetProperty("repair_id").GetString(), refusal.RepairId);
                Assert.Equal(
                    refused.GetProperty("violations").EnumerateArray()
                        .Select(v => $"{v.GetProperty("pointer").GetString()}\n{v.GetProperty("message").GetString()}"),
                    refusal.Violations.Select(v => $"{v.Pointer}\n{v.Message}"));
                return;
            }

            var entries = AgentPlatform.ReadRegistry(homeValue);
            Assert.Equal(expect.GetProperty("entries").EnumerateArray().Select(Expected).ToList(), entries.ToList());
        }
        finally
        {
            scratch.Delete(recursive: true);
        }
    }

    private static RegistryEntry Expected(JsonElement entry) => new(
        entry.GetProperty("project_id").GetString()!,
        entry.GetProperty("root").GetString()!,
        entry.TryGetProperty("branch_override", out var o)
            ? new BranchOverride(
                o.GetProperty("branch").GetString()!,
                o.GetProperty("default_branch").GetString()!,
                o.GetProperty("reason").GetString()!)
            : null);

    /// <summary>
    /// temp/link links to temp/deep/target, so temp/link/../home is temp/deep/home to the kernel and temp/home to a
    /// reader that folds the <c>..</c> away first; the decoy registry sits at the lexical one.
    /// </summary>
    private static void BuildLinked(string home, JsonElement setup)
    {
        var temp = Path.GetDirectoryName(home)!;
        var target = Directory.CreateDirectory(Path.Combine(temp, "deep", "target"));
        Directory.CreateSymbolicLink(Path.Combine(temp, "link"), target.FullName);
        var decoy = Directory.CreateDirectory(Path.Combine(home, ".agents", "state", "fleet"));
        FileBytes.Write(Path.Combine(decoy.FullName, "registry.json"), Encoding.UTF8.GetBytes(setup.GetProperty("decoy").GetString()!));
        var fleet = Path.Combine(temp, "deep", "home", ".agents", "state", "fleet");
        if (setup.GetProperty("kind").GetString() == "linked_text")
        {
            Directory.CreateDirectory(fleet);
            FileBytes.Write(Path.Combine(fleet, "registry.json"), Encoding.UTF8.GetBytes(setup.GetProperty("text").GetString()!));
        }
        else
        {
            Directory.CreateDirectory(Path.GetDirectoryName(fleet)!);
            Directory.CreateSymbolicLink(fleet, Path.Combine(temp, "nowhere"));
        }
    }

    private static void Build(string home, JsonElement setup)
    {
        var fleet = Path.Combine(home, ".agents", "state", "fleet");
        var registry = Path.Combine(fleet, "registry.json");
        var kind = setup.GetProperty("kind").GetString();
        if (kind == "absent")
        {
            return;
        }

        if (kind is "linked_text" or "linked_dangling_parent")
        {
            BuildLinked(home, setup);
            return;
        }

        if (kind == "dangling_link_parent")
        {
            Directory.CreateDirectory(Path.GetDirectoryName(fleet)!);
            Directory.CreateSymbolicLink(fleet, Path.Combine(home, "nowhere"));
            return;
        }

        Directory.CreateDirectory(fleet);
        switch (kind)
        {
            case "text":
                FileBytes.Write(registry, Encoding.UTF8.GetBytes(setup.GetProperty("text").GetString()!));
                break;
            case "base64":
                FileBytes.Write(registry, Convert.FromBase64String(setup.GetProperty("data").GetString()!));
                break;
            case "directory":
                Directory.CreateDirectory(registry);
                break;
            case "fifo":
                Assert.Equal(0, Mkfifo(registry, Convert.ToUInt32("600", 8)));
                break;
            case "dangling_link_file":
                global::System.IO.File.CreateSymbolicLink(registry, Path.Combine(home, "nowhere"));
                break;
            default:
                throw new InvalidOperationException("unknown setup kind " + kind);
        }
    }
}
