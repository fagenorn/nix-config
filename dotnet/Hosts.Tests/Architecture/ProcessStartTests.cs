using System.Reflection;
using System.Reflection.Emit;
using Xunit;

namespace AgentTools.Hosts.Tests.Architecture;

public sealed class ProcessStartTests
{
    [Fact]
    public void OnlyTheRunnerStartsAProcess()
    {
        var production = ProcessStarts.Production();

        // The scan must have read the five production assemblies, or "none found" would prove nothing.
        Assert.Equivalent(
            new[] { "AgentTools.Claims.dll", "AgentTools.Console.dll", "AgentTools.ProjectContract.dll", "AgentTools.System.dll", "agent-tools.dll" },
            production.Select(Path.GetFileName));
        Assert.Equal(new[] { "AgentTools.System.ProcessRunner" }, ProcessStarts.Find(production));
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

        Assert.Equal(new[] { "Planted.Leak" }, ProcessStarts.Find([planted.Save()]));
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

        Assert.Equal(new[] { "Planted.Leak" }, ProcessStarts.Find([planted.Save()]));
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

        public void Method(string typeName, Action<ILGenerator> body)
        {
            var type = module.DefineType(typeName, TypeAttributes.Public | TypeAttributes.Abstract | TypeAttributes.Sealed);
            var method = type.DefineMethod("M", MethodAttributes.Public | MethodAttributes.Static, typeof(void), Type.EmptyTypes);
            var il = method.GetILGenerator();
            body(il);
            il.Emit(OpCodes.Ret);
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
