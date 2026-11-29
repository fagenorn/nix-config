using Xunit;

namespace AgentTools.Hosts.Tests.Architecture;

public sealed class ProcessStartTests
{
    [Fact]
    public void OnlyTheRunnerStartsAProcess()
    {
        Assert.Equal(new[] { "System/ProcessRunner.cs" }, ProcessStarts.Find(SolutionTree.Root()));
    }

    [Fact]
    public void APlantedProcessStartOutsideTheRunnerIsFound()
    {
        using var planted = new PlantedSolution();
        planted.Source("Claims/Leak.cs", "class L { void M() => System.Diagnostics.Pro" + "cess.Start(\"gh\"); }");

        Assert.Equal(new[] { "Claims/Leak.cs" }, ProcessStarts.Find(planted.Root));
    }
}
