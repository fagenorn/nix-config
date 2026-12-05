namespace AgentTools.Claims.Tests;

/// <summary>The scratch of the owner-actions tests, as <c>Scratch</c> of tests/test_owner_actions.py: HOME at a fresh
/// temporary directory, restored and deleted on dispose. HOME is the process's, so every class that uses this world
/// joins <see cref="Name"/>, whose members xUnit runs one at a time.</summary>
public sealed class OwnerActionsWorld : IDisposable
{
    public const string Name = "owner-actions HOME";
    public const string Slug = "octo/widgets";
    public const string Other = "octo/gadgets";

    private readonly string? previousHome = Environment.GetEnvironmentVariable("HOME");

    public OwnerActionsWorld()
    {
        Root = Directory.CreateTempSubdirectory("owner-actions-").FullName;
        Home = Path.Combine(Root, "home");
        Directory.CreateDirectory(Home);
        Environment.SetEnvironmentVariable("HOME", Home);
    }

    public string Root { get; }

    public string Home { get; }

    /// <summary>The cache entry of <paramref name="slug"/>, where <see cref="OwnerActions.CachePath"/> says it lies.</summary>
    public string Entry(string slug = Slug) => OwnerActions.CachePath(slug);

    /// <summary>Writes <paramref name="text"/> as the cache entry of <paramref name="slug"/>.</summary>
    public void WriteEntryText(string text, string slug = Slug)
    {
        var path = Entry(slug);
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        File.WriteAllText(path, text);
    }

    public void Dispose()
    {
        Environment.SetEnvironmentVariable("HOME", previousHome);
        Directory.Delete(Root, recursive: true);
    }
}
