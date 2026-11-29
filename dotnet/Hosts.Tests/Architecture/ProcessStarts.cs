using System.Reflection;
using System.Reflection.Emit;
using System.Reflection.Metadata;
using System.Reflection.Metadata.Ecma335;
using System.Reflection.PortableExecutable;

namespace AgentTools.Hosts.Tests.Architecture;

/// <summary>
/// Finds the types that start a process, by what their compiled methods call: a call or construction of
/// <c>Process.Start</c>, <c>Process</c> or <c>ProcessStartInfo</c> resolved through the assembly's metadata. A
/// spelling in source (a <c>using static</c>, an alias, a comment, a string) neither hides a start nor counts as one.
/// </summary>
public static class ProcessStarts
{
    private const string Namespace = "System.Diagnostics";

    private static readonly Dictionary<int, OpCode> Opcodes = typeof(OpCodes)
        .GetFields(BindingFlags.Public | BindingFlags.Static)
        .Select(field => (OpCode)field.GetValue(null)!)
        .ToDictionary(opcode => (int)(ushort)opcode.Value);

    /// <summary>The compiled production assemblies beside the tests: the solution's projects other than the test projects.</summary>
    public static IReadOnlyList<string> Production() =>
    [
        .. Directory.EnumerateFiles(AppContext.BaseDirectory, "AgentTools.*.dll")
            .Where(path => !path.EndsWith(".Tests.dll", StringComparison.Ordinal)),
        Path.Combine(AppContext.BaseDirectory, "agent-tools.dll"),
    ];

    public static IReadOnlyList<string> Find(IEnumerable<string> assemblies)
    {
        var found = new SortedSet<string>(StringComparer.Ordinal);
        foreach (var assembly in assemblies)
        {
            using var stream = File.OpenRead(assembly);
            using var pe = new PEReader(stream);
            var reader = pe.GetMetadataReader();
            foreach (var handle in reader.TypeDefinitions)
            {
                var type = reader.GetTypeDefinition(handle);
                if (type.GetMethods().Any(method => Starts(reader, pe, reader.GetMethodDefinition(method))))
                {
                    found.Add(Outermost(reader, type));
                }
            }
        }

        return [.. found];
    }

    private static string Outermost(MetadataReader reader, TypeDefinition type)
    {
        while (!type.GetDeclaringType().IsNil)
        {
            type = reader.GetTypeDefinition(type.GetDeclaringType());
        }

        var ns = reader.GetString(type.Namespace);
        return ns.Length == 0 ? reader.GetString(type.Name) : $"{ns}.{reader.GetString(type.Name)}";
    }

    private static bool Starts(MetadataReader reader, PEReader pe, MethodDefinition method)
    {
        if (method.RelativeVirtualAddress == 0)
        {
            return false;
        }

        var il = pe.GetMethodBody(method.RelativeVirtualAddress).GetILBytes()!;
        for (var at = 0; at < il.Length;)
        {
            var code = (int)il[at++];
            if (code == 0xFE)
            {
                code = 0xFE00 | il[at++];
            }

            var opcode = Opcodes[code];
            switch (opcode.OperandType)
            {
                case OperandType.InlineMethod:
                    if (Starts(reader, MetadataTokens.EntityHandle(BitConverter.ToInt32(il, at))))
                    {
                        return true;
                    }

                    at += 4;
                    break;
                case OperandType.InlineNone:
                    break;
                case OperandType.ShortInlineBrTarget or OperandType.ShortInlineI or OperandType.ShortInlineVar:
                    at += 1;
                    break;
                case OperandType.InlineVar:
                    at += 2;
                    break;
                case OperandType.InlineI8 or OperandType.InlineR:
                    at += 8;
                    break;
                case OperandType.InlineSwitch:
                    at += 4 + (4 * BitConverter.ToInt32(il, at));
                    break;
                default:
                    at += 4;
                    break;
            }
        }

        return false;
    }

    private static bool Starts(MetadataReader reader, EntityHandle callee)
    {
        if (callee.Kind == HandleKind.MethodSpecification)
        {
            return Starts(reader, reader.GetMethodSpecification((MethodSpecificationHandle)callee).Method);
        }

        if (callee.Kind != HandleKind.MemberReference)
        {
            return false;
        }

        var member = reader.GetMemberReference((MemberReferenceHandle)callee);
        if (member.Parent.Kind != HandleKind.TypeReference)
        {
            return false;
        }

        var type = reader.GetTypeReference((TypeReferenceHandle)member.Parent);
        if (reader.GetString(type.Namespace) != Namespace)
        {
            return false;
        }

        var name = reader.GetString(member.Name);
        return reader.GetString(type.Name) switch
        {
            "Process" => name is "Start" or ".ctor",
            "ProcessStartInfo" => name == ".ctor",
            _ => false,
        };
    }
}
