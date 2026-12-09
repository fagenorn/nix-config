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

    /// <summary>The bytes of the file <paramref name="handle"/> is open on, from its start to its end. A handle that cannot seek
    /// (a named pipe) is read sequentially to its end and closed with it; a file of <see cref="Array.MaxLength"/> bytes or more
    /// is an <see cref="IOException"/>.</summary>
    public static byte[] Read(SafeFileHandle handle)
    {
        long length;
        FileStream? sequential = null;
        try
        {
            length = Math.Max(RandomAccess.GetLength(handle), 0);
        }
        catch (NotSupportedException)
        {
            length = 0;
            sequential = new FileStream(handle, FileAccess.Read, bufferSize: 1);
        }

        using (sequential)
        {
            if (length >= Array.MaxLength)
            {
                throw new IOException("the file is too long to read whole");
            }

            var bytes = new byte[length + 1];
            var read = 0;
            while (true)
            {
                if (read == bytes.Length)
                {
                    if (read == Array.MaxLength)
                    {
                        throw new IOException("the file is too long to read whole");
                    }

                    Array.Resize(ref bytes, (int)Math.Min((long)bytes.Length + Math.Max(bytes.Length, Chunk), Array.MaxLength));
                }

                var count = sequential is null ? RandomAccess.Read(handle, bytes.AsSpan(read), read) : sequential.Read(bytes.AsSpan(read));
                if (count == 0)
                {
                    return bytes.AsSpan(0, read).ToArray();
                }

                read += count;
            }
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
