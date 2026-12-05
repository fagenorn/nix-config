using Xunit;

namespace AgentTools.Hosts.Tests.Architecture;

public sealed class SolutionTreeTests
{
    [Fact]
    public void AFolderLinkIsNotEntered()
    {
        using var planted = new PlantedSolution();
        planted.Props("true");
        planted.Project("System");
        planted.Project("Hosts", "System");
        using var outside = new PlantedSolution();
        outside.Project("Outside");
        Directory.CreateSymbolicLink(Path.Combine(planted.Root, "System", "outside"), outside.Root);
        Directory.CreateSymbolicLink(Path.Combine(planted.Root, "Hosts", "loop"), planted.Root);

        var files = SolutionTree.Files(planted.Root).Select(path => SolutionTree.Relative(planted.Root, path));

        Assert.Equal(
            new[] { "Directory.Build.props", "Hosts/Hosts.csproj", "System/System.csproj" },
            files);
    }

    [Fact]
    public void ADevenvFolderIsNotRead()
    {
        using var planted = new PlantedSolution();
        planted.Props("true");
        planted.Project("System");
        planted.Project("Hosts", "System");
        planted.Source(".devenv/state/Stray/Stray.csproj", "<Project />");
        planted.Source(".devenv/Directory.Build.rsp", "-p:Stray=true");
        planted.Source(".tools/Directory.Build.rsp", "-p:Tool=true");

        var files = SolutionTree.Files(planted.Root).Select(path => SolutionTree.Relative(planted.Root, path));

        Assert.Equal(
            new[] { ".tools/Directory.Build.rsp", "Directory.Build.props", "Hosts/Hosts.csproj", "System/System.csproj" },
            files);
    }

    [Fact]
    public void ARelativeRootKeepsEveryPathRelative()
    {
        using var planted = new PlantedSolution();
        planted.Props("true");
        planted.Project("System");
        planted.Project("Hosts", "System");
        var relativeRoot = Path.GetRelativePath(Environment.CurrentDirectory, planted.Root);

        var files = SolutionTree.Files(relativeRoot);

        Assert.All(files, path => Assert.False(Path.IsPathRooted(path), path));
        Assert.Equal(
            new[] { "Directory.Build.props", "Hosts/Hosts.csproj", "System/System.csproj" },
            files.Select(path => SolutionTree.Relative(relativeRoot, path)));
    }
}
