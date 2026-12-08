using global::System.Text;
using Microsoft.Win32.SafeHandles;

namespace AgentTools.System;

/// <summary>Whole files read and written in-process and synchronously, where a caller cannot be async (a statusline asks on
/// every render, issue 2187 P1). Reads go to the end of the file, whatever size it reports (a procfs file reports 0).</summary>
public static class FileBytes
{
    private const int Chunk = 4096;

    public static byte[] Read(string path)
    {
        using var handle = File.OpenHandle(path);
        return Read(handle);
    }

    /// <summary>The bytes of the file <paramref name="handle"/> is open on, from its start to its end.</summary>
    public static byte[] Read(SafeFileHandle handle)
    {
        var bytes = new byte[Math.Max(RandomAccess.GetLength(handle), 0) + 1];
        var read = 0;
        while (true)
        {
            if (read == bytes.Length)
            {
                Array.Resize(ref bytes, bytes.Length + Math.Max(bytes.Length, Chunk));
            }

            var count = RandomAccess.Read(handle, bytes.AsSpan(read), read);
            if (count == 0)
            {
                return bytes.AsSpan(0, read).ToArray();
            }

            read += count;
        }
    }

    /// <summary>Replaces the file at <paramref name="path"/>, creating it, with <paramref name="text"/> in UTF-8 without a byte order mark.</summary>
    public static void Write(string path, string text) => Write(path, new UTF8Encoding(false).GetBytes(text));

    /// <summary>Replaces the file at <paramref name="path"/>, creating it, with <paramref name="bytes"/>.</summary>
    public static void Write(string path, ReadOnlySpan<byte> bytes)
    {
        using var handle = File.OpenHandle(path, FileMode.Create, FileAccess.Write);
        RandomAccess.Write(handle, bytes, 0);
    }
}
