using System.Reflection;
using System.Reflection.Emit;
using Xunit;

namespace AgentTools.Hosts.Tests.Architecture;

public sealed class ProcessStartTests
{
    [Fact]
    public void TheRunnerOffersExactlyOneDetachedSelfStart()
    {
        var production = ProcessStarts.Production();

        // The scan must have read exactly the five production assemblies, or "none found" would prove nothing (a sixth is named too).
        Assert.Equal(
            ["AgentTools.Claims.dll", "AgentTools.Console.dll", "AgentTools.ProjectContract.dll", "AgentTools.System.dll", "agent-tools.dll"],
            production.Select(Path.GetFileName).Order(StringComparer.Ordinal));
        Assert.Equal(
            new[]
            {
                new ProcessStart("AgentTools.System.ProcessRunner.RunAsync", Detached: false),
                new ProcessStart("AgentTools.System.ProcessRunner.StartDetached", Detached: true),
            },
            ProcessStarts.Find(production));
    }

    [Fact]
    public void ASecondDetachedStartIsFound()
    {
        using var planted = new PlantedAssembly();
        planted.Method("Planted.Second", il =>
        {
            il.Emit(OpCodes.Ldstr, "agent-tools");
            il.Emit(OpCodes.Call, typeof(global::System.Diagnostics.Process).GetMethod("Start", [typeof(string)])!);
            il.Emit(OpCodes.Pop);
        });

        var starts = ProcessStarts.Find([.. ProcessStarts.Production(), planted.Save()]);

        // Listed beside the runner's own, the planted start never waits for exit, so it is a second detached start.
        Assert.Equal(
            ["AgentTools.System.ProcessRunner.StartDetached", "Planted.Second.M"],
            starts.Where(start => start.Detached).Select(start => start.Method));
    }

    [Fact]
    public void ASecondOverloadOfTheSameNameIsASecondStart()
    {
        using var planted = new PlantedAssembly();
        planted.Method("Planted.Twice", il =>
        {
            il.Emit(OpCodes.Ldstr, "agent-tools");
            il.Emit(OpCodes.Call, typeof(global::System.Diagnostics.Process).GetMethod("Start", [typeof(string)])!);
            il.Emit(OpCodes.Pop);
        }, overloads: 2);

        Assert.Equal(
            [new ProcessStart("Planted.Twice.M", Detached: true), new ProcessStart("Planted.Twice.M", Detached: true)],
            ProcessStarts.Find([planted.Save()]));
    }

    [Fact]
    public void AStartThatWaitsForExitIsAttached()
    {
        using var planted = new PlantedAssembly();
        planted.Method("Planted.Waits", il =>
        {
            il.Emit(OpCodes.Ldstr, "gh");
            il.Emit(OpCodes.Call, typeof(global::System.Diagnostics.Process).GetMethod("Start", [typeof(string)])!);
            il.Emit(OpCodes.Dup);
            il.Emit(OpCodes.Callvirt, typeof(global::System.Diagnostics.Process).GetMethod("WaitForExit", Type.EmptyTypes)!);
            il.Emit(OpCodes.Pop);
        });

        Assert.Equal([new ProcessStart("Planted.Waits.M", Detached: false)], ProcessStarts.Find([planted.Save()]));
    }

    [Fact]
    public void AnUnwaitedSecondStartBesideAWaitedOneInTheSameMethodIsDetached()
    {
        using var planted = new PlantedAssembly();
        planted.Method("Planted.Both", il =>
        {
            il.Emit(OpCodes.Ldstr, "gh");
            il.Emit(OpCodes.Call, typeof(global::System.Diagnostics.Process).GetMethod("Start", [typeof(string)])!);
            il.Emit(OpCodes.Callvirt, typeof(global::System.Diagnostics.Process).GetMethod("WaitForExit", Type.EmptyTypes)!);
            il.Emit(OpCodes.Ldstr, "agent-tools");
            il.Emit(OpCodes.Call, typeof(global::System.Diagnostics.Process).GetMethod("Start", [typeof(string)])!);
            il.Emit(OpCodes.Pop);
        });

        Assert.Equal(
            [new ProcessStart("Planted.Both.M", Detached: false), new ProcessStart("Planted.Both.M", Detached: true)],
            ProcessStarts.Find([planted.Save()]));
    }

    [Fact]
    public void ACallOfProcessStartFromAnotherClassIsFound()
    {
        using var planted = new PlantedAssembly();
        planted.Method("Planted.Leak", il =>
        {
            il.Emit(OpCodes.Ldstr, "gh");
            il.Emit(OpCodes.Call, typeof(global::System.Diagnostics.Process).GetMethod("Start", [typeof(string)])!);
            il.Emit(OpCodes.Pop);
        });

        Assert.Equal([new ProcessStart("Planted.Leak.M", Detached: true)], ProcessStarts.Find([planted.Save()]));
    }

    [Fact]
    public void AConstructedProcessStartInfoFromAnotherClassIsFound()
    {
        using var planted = new PlantedAssembly();
        planted.Method("Planted.Leak", il =>
        {
            il.Emit(OpCodes.Ldstr, "gh");
            il.Emit(OpCodes.Newobj, typeof(global::System.Diagnostics.ProcessStartInfo).GetConstructor([typeof(string)])!);
            il.Emit(OpCodes.Pop);
        });

        Assert.Equal([new ProcessStart("Planted.Leak.M", Detached: true)], ProcessStarts.Find([planted.Save()]));
    }

    [Fact]
    public void AMentionOfProcessStartInAStringIsNotAStart()
    {
        using var planted = new PlantedAssembly();
        planted.Method("Planted.Quiet", il =>
        {
            il.Emit(OpCodes.Ldstr, "Process.Start(\"gh\") and new ProcessStartInfo()");
            il.Emit(OpCodes.Pop);
        });

        Assert.Empty(ProcessStarts.Find([planted.Save()]));
    }

    private sealed class PlantedAssembly : IDisposable
    {
        private readonly DirectoryInfo directory = Directory.CreateTempSubdirectory("planted-assembly-");
        private readonly PersistedAssemblyBuilder assembly = new(new AssemblyName("Planted"), typeof(object).Assembly);
        private readonly ModuleBuilder module;

        public PlantedAssembly() => module = assembly.DefineDynamicModule("Planted");

        public void Method(string typeName, Action<ILGenerator> body, int overloads = 1)
        {
            var type = module.DefineType(typeName, TypeAttributes.Public | TypeAttributes.Abstract | TypeAttributes.Sealed);
            for (var overload = 0; overload < overloads; overload++)
            {
                var method = type.DefineMethod("M", MethodAttributes.Public | MethodAttributes.Static, typeof(void), Enumerable.Repeat(typeof(int), overload).ToArray());
                var il = method.GetILGenerator();
                body(il);
                il.Emit(OpCodes.Ret);
            }

            type.CreateType();
        }

        public string Save()
        {
            var path = Path.Combine(directory.FullName, "Planted.dll");
            assembly.Save(path);
            return path;
        }

        public void Dispose() => directory.Delete(recursive: true);
    }
}
