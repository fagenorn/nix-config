using System.Reflection;
using System.Reflection.Emit;
using System.Reflection.Metadata;
using System.Reflection.Metadata.Ecma335;
using System.Reflection.PortableExecutable;

namespace AgentTools.Hosts.Tests.Architecture;

/// <summary>One method that starts a process; <paramref name="Detached"/> when it never waits for the child to exit.</summary>
public sealed record ProcessStart(string Method, bool Detached);

/// <summary>
/// Finds the methods that start a process, by what their compiled bodies call: a call or construction of
/// <c>Process.Start</c>, <c>Process</c> or <c>ProcessStartInfo</c> resolved through the assembly's metadata. A
/// spelling in source (a <c>using static</c>, an alias, a comment, a string) neither hides a start nor counts as one.
/// A start inside an async state machine or a lambda counts for the method that wrote it. Each call of
/// <c>Process.Start</c> is one start, and a method waits for as many of them as it has calls of <c>WaitForExit</c> or
/// <c>WaitForExitAsync</c>: the rest are detached, so a second child beside an awaited one is found. A method that
/// only constructs a <c>Process</c> or a <c>ProcessStartInfo</c> is one start. Methods are told apart by name, so a name that
/// several overloads declare is reported at least once per declaration: a second overload beside a start is a second start.
/// </summary>
public static class ProcessStarts
{
    private const string Namespace = "System.Diagnostics";

    private static readonly Dictionary<int, OpCode> Opcodes = typeof(OpCodes)
        .GetFields(BindingFlags.Public | BindingFlags.Static)
        .Select(field => (OpCode)field.GetValue(null)!)
        .ToDictionary(opcode => (int)(ushort)opcode.Value);

    /// <summary>The compiled production assemblies beside the tests: the projects but the test ones.</summary>
    public static IReadOnlyList<string> Production() =>
    [
        .. Directory.EnumerateFiles(AppContext.BaseDirectory, "AgentTools.*.dll")
            .Where(path => !path.EndsWith(".Tests.dll", StringComparison.Ordinal)),
        Path.Combine(AppContext.BaseDirectory, "agent-tools.dll"),
    ];

    public static IReadOnlyList<ProcessStart> Find(IEnumerable<string> assemblies)
    {
        var methods = new SortedDictionary<string, (int Calls, bool Constructs, int Waits, int Declared)>(StringComparer.Ordinal);
        foreach (var assembly in assemblies)
        {
            using var stream = File.OpenRead(assembly);
            using var pe = new PEReader(stream);
            var reader = pe.GetMetadataReader();
            foreach (var handle in reader.TypeDefinitions)
            {
                var type = reader.GetTypeDefinition(handle);
                foreach (var method in type.GetMethods())
                {
                    var (calls, constructs, waits) = Scan(reader, pe, reader.GetMethodDefinition(method));
                    if (calls == 0 && !constructs && waits == 0)
                    {
                        continue;
                    }

                    var (name, declared) = LogicalName(reader, type, reader.GetMethodDefinition(method));
                    methods.TryGetValue(name, out var seen);
                    methods[name] = (seen.Calls + calls, seen.Constructs || constructs, seen.Waits + waits, declared);
                }
            }
        }

        return
        [
            .. methods.SelectMany(m => Starts(m.Key, m.Value.Calls, m.Value.Constructs, m.Value.Waits, m.Value.Declared)),
        ];
    }

    /// <summary>The starts of one method: the first as many as it waits for attached, the rest detached, padded to one per declaration.</summary>
    private static IEnumerable<ProcessStart> Starts(string method, int calls, bool constructs, int waits, int declared)
    {
        var count = calls > 0 ? calls : constructs ? 1 : 0;
        if (count == 0)
        {
            yield break;
        }

        var last = default(ProcessStart);
        for (var i = 0; i < Math.Max(count, declared); i++)
        {
            last = i < count ? new ProcessStart(method, Detached: i >= waits) : last;
            yield return last!;
        }
    }

    /// <summary>The method as written (a state machine's <c>MoveNext</c> and a lambda belong to the method that holds them), and how many methods its type declares by that name.</summary>
    private static (string Name, int Declared) LogicalName(MetadataReader reader, TypeDefinition type, MethodDefinition method)
    {
        var methodName = reader.GetString(method.Name);
        var owner = type;
        while (!owner.GetDeclaringType().IsNil)
        {
            var typeName = reader.GetString(owner.Name);
            if (typeName.StartsWith('<') && typeName.IndexOf('>') > 1)
            {
                methodName = typeName[1..typeName.IndexOf('>')];
            }

            owner = reader.GetTypeDefinition(owner.GetDeclaringType());
        }

        if (methodName.StartsWith('<') && methodName.IndexOf('>') > 1)
        {
            methodName = methodName[1..methodName.IndexOf('>')];
        }

        var ns = reader.GetString(owner.Namespace);
        var outer = reader.GetString(owner.Name);
        var declared = Math.Max(1, owner.GetMethods().Count(handle => reader.GetString(reader.GetMethodDefinition(handle).Name) == methodName));
        return ((ns.Length == 0 ? outer : $"{ns}.{outer}") + "." + methodName, declared);
    }

    /// <summary>How many times a body calls <c>Process.Start</c>, whether it constructs a process or its start info, and how many times it waits for one to exit.</summary>
    private static (int Calls, bool Constructs, int Waits) Scan(MetadataReader reader, PEReader pe, MethodDefinition method)
    {
        if (method.RelativeVirtualAddress == 0)
        {
            return (0, false, 0);
        }

        var calls = 0;
        var constructs = false;
        var waits = 0;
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
                    var callee = MetadataTokens.EntityHandle(BitConverter.ToInt32(il, at));
                    calls += IsStart(reader, callee) ? 1 : 0;
                    constructs |= IsConstruction(reader, callee);
                    waits += IsWait(reader, callee) ? 1 : 0;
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

        return (calls, constructs, waits);
    }

    private static bool IsWait(MetadataReader reader, EntityHandle callee)
    {
        if (callee.Kind != HandleKind.MemberReference)
        {
            return false;
        }

        var member = reader.GetMemberReference((MemberReferenceHandle)callee);
        return member.Parent.Kind == HandleKind.TypeReference
            && reader.GetString(reader.GetTypeReference((TypeReferenceHandle)member.Parent).Namespace) == Namespace
            && reader.GetString(reader.GetTypeReference((TypeReferenceHandle)member.Parent).Name) == "Process"
            && reader.GetString(member.Name) is "WaitForExit" or "WaitForExitAsync";
    }

    private static bool IsStart(MetadataReader reader, EntityHandle callee) => Member(reader, callee) is ("Process", "Start");

    private static bool IsConstruction(MetadataReader reader, EntityHandle callee) =>
        Member(reader, callee) is ("Process" or "ProcessStartInfo", ".ctor");

    /// <summary>The type and name of a callee in <c>System.Diagnostics</c>, or null.</summary>
    private static (string Type, string Name)? Member(MetadataReader reader, EntityHandle callee)
    {
        if (callee.Kind == HandleKind.MethodSpecification)
        {
            return Member(reader, reader.GetMethodSpecification((MethodSpecificationHandle)callee).Method);
        }

        if (callee.Kind != HandleKind.MemberReference)
        {
            return null;
        }

        var member = reader.GetMemberReference((MemberReferenceHandle)callee);
        if (member.Parent.Kind != HandleKind.TypeReference)
        {
            return null;
        }

        var type = reader.GetTypeReference((TypeReferenceHandle)member.Parent);
        return reader.GetString(type.Namespace) == Namespace ? (reader.GetString(type.Name), reader.GetString(member.Name)) : null;
    }
}
