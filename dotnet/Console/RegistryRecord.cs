using global::System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;

namespace AgentTools.Console;

/// <summary>Opens a registry record the way <c>claim_takeover</c> does (<c>O_RDONLY | O_NOFOLLOW | O_NONBLOCK</c>, then
/// <c>fstat</c>): one open that never follows a symlink and never waits on a FIFO, and the descriptor it opened is checked
/// to be a regular file, so nothing swapped in between a check and the read is ever read.</summary>
public static class RegistryRecord
{
    private const int NoSuchFile = 2; // ENOENT
    private const int FileTypeMask = 0xF000; // S_IFMT
    private const int RegularFile = 0x8000; // S_IFREG
    private const int StatusBytes = 512; // room for the runtime's FileStatus, whose first two fields are the flags and the mode

    /// <summary>The record at <paramref name="path"/> opened for reading; null for a name that vanished.</summary>
    /// <exception cref="IOException">The entry is a symlink, a directory, a FIFO or anything but a readable regular file.</exception>
    public static Stream? Open(string path)
    {
        var descriptor = OpenDescriptor(path, Flags());
        if (descriptor < 0)
        {
            var error = Marshal.GetLastPInvokeError();
            return error == NoSuchFile ? null : throw new IOException($"cannot open {path}: errno {error}");
        }

        var handle = new SafeFileHandle(descriptor, ownsHandle: true);
        try
        {
            var status = new byte[StatusBytes];
            if (FileStatus(handle, status) != 0)
            {
                throw new IOException($"cannot stat {path}: errno {Marshal.GetLastPInvokeError()}");
            }

            if ((BitConverter.ToInt32(status, 4) & FileTypeMask) != RegularFile)
            {
                throw new IOException($"not a regular file: {path}");
            }

            return new FileStream(handle, FileAccess.Read, bufferSize: 1);
        }
        catch
        {
            handle.Dispose();
            throw;
        }
    }

    // O_NONBLOCK | O_NOFOLLOW | O_CLOEXEC; the values differ between the systems and, on Linux, between the architectures.
    private static int Flags()
    {
        if (OperatingSystem.IsMacOS())
        {
            return 0x4 | 0x100 | 0x1000000;
        }

        if (OperatingSystem.IsLinux())
        {
            var noFollow = RuntimeInformation.ProcessArchitecture is Architecture.Arm or Architecture.Arm64 or Architecture.Ppc64le ? 0x8000 : 0x20000;
            return 0x800 | noFollow | 0x80000;
        }

        throw new PlatformNotSupportedException("registry records are read on Linux and macOS");
    }

    [DllImport("libc", EntryPoint = "open", SetLastError = true)]
    private static extern int OpenDescriptor([MarshalAs(UnmanagedType.LPUTF8Str)] string path, int flags);

    [DllImport("libSystem.Native", EntryPoint = "SystemNative_FStat", SetLastError = true)]
    private static extern int FileStatus(SafeFileHandle descriptor, [Out] byte[] status);
}
