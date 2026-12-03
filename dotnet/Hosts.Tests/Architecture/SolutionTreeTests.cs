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
        var outside = Directory.CreateTempSubdirectory("planted-outside-");
        try
        {
            Directory.CreateDirectory(Path.Combine(outside.FullName, "Outside"));
            File.WriteAllText(Path.Combine(outside.FullName, "Outside", "Outside.csproj"), "<Project />");
            Directory.CreateSymbolicLink(Path.Combine(planted.Root, "System", "outside"), outside.FullName);
            Directory.CreateSymbolicLink(Path.Combine(planted.Root, "Hosts", "loop"), planted.Root);

            var files = SolutionTree.Files(planted.Root).Select(path => SolutionTree.Relative(planted.Root, path));

            Assert.Equal(
                new[] { "Directory.Build.props", "Hosts/Hosts.csproj", "System/System.csproj" },
                files);
        }
        finally
        {
            outside.Delete(recursive: true);
        }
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
}
