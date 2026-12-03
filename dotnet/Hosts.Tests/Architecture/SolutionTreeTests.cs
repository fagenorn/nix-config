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
}
