using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Threading;

namespace SoundCloudDirect
{
    // The privileged helper only opens resources from its own managed image.
    // No archive extraction, configurable filenames or shared writable driver cache.
    internal static class Bundle
    {
        internal const string Player = "SoundCloudPlayer.exe";
        internal const string Notices = "Notices.txt";
        internal static readonly string[] Network = { "winws2.exe", "WinDivert.dll",
            "WinDivert64.sys", "cygwin1.dll", "zapret-lib.lua", "zapret-antidpi.lua", "tls-google3.bin" };
        static readonly string[] Files = Network.Concat(new[] { Player, Notices }).ToArray();
        static readonly Dictionary<string,string> Hashes = ReadManifest();

        static Dictionary<string,string> ReadManifest()
        {
            var result = new Dictionary<string,string>(StringComparer.Ordinal);
            using (var reader = new StreamReader(Assembly.GetExecutingAssembly().GetManifestResourceStream("files.sha256")))
            {
                string line;
                while ((line = reader.ReadLine()) != null)
                {
                    string[] parts = line.Split(' ');
                    if (parts.Length != 2 || !Files.Contains(parts[0]) || parts[1].Length != 64)
                        throw new InvalidDataException("Некорректный список файлов.");
                    result.Add(parts[0], parts[1]);
                }
            }
            if (result.Count != Files.Length) throw new InvalidDataException("Неполный комплект приложения.");
            return result;
        }

        static Stream Resource(string name)
        {
            if (!Hashes.ContainsKey(name)) throw new InvalidDataException();
            var s = Assembly.GetExecutingAssembly().GetManifestResourceStream("payload." + name);
            if (s == null) throw new InvalidDataException("В сборке отсутствует " + name);
            return s;
        }

        internal static void Check(string name, Stream data)
        {
            using (var sha = SHA256.Create())
            {
                var actual = BitConverter.ToString(sha.ComputeHash(data)).Replace("-", "");
                if (actual != Hashes[name]) throw new InvalidDataException("Проверка файла не пройдена. " + name);
            }
        }

        internal static void Verify()
        {
            foreach (var name in Files)
                using (var data = Resource(name)) Check(name, data);
        }

        internal static string ReadNotices()
        {
            using (var data = Resource(Notices))
            {
                Check(Notices, data);
                data.Position = 0;
                using (var reader = new StreamReader(data)) return reader.ReadToEnd();
            }
        }

        [StructLayout(LayoutKind.Sequential)]
        struct SecurityAttributes
        {
            public int size;
            public IntPtr descriptor;
            public int inherit;
        }
        [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
        static extern bool CreateDirectory(string path, ref SecurityAttributes security);

        // Use a new directory, inaccessible to normal processes, for every elevated run.
        // CreateDirectory creates its ACL atomically and refuses an existing path.
        static string NewFolder(bool elevated)
        {
            var root = Environment.GetFolderPath(elevated ?
                Environment.SpecialFolder.ProgramFiles : Environment.SpecialFolder.LocalApplicationData);
            if (String.IsNullOrWhiteSpace(root) || !Path.IsPathRooted(root) ||
                (File.GetAttributes(root) & FileAttributes.ReparsePoint) != 0)
                throw new IOException("Недоступна локальная папка приложения.");
            string path = Path.Combine(root, "SoundCloudRPC-" + (elevated ? "Net-" : "Player-") + Guid.NewGuid().ToString("N"));
            byte[] security = null;
            var attr = new SecurityAttributes { size = Marshal.SizeOf(typeof(SecurityAttributes)) };
            if (elevated)
            {
                var acl = new DirectorySecurity();
                acl.SetSecurityDescriptorSddlForm("O:BAG:BAD:P(A;OICI;FA;;;BA)(A;OICI;FA;;;SY)");
                security = acl.GetSecurityDescriptorBinaryForm();
            }
            var pin = GCHandle.Alloc(security, GCHandleType.Pinned);
            try
            {
                if (security != null) attr.descriptor = pin.AddrOfPinnedObject();
                if (!CreateDirectory(path, ref attr)) throw new Win32Exception();
                return path;
            }
            finally { pin.Free(); }
        }

        internal sealed class Session : IDisposable
        {
            internal readonly string Folder;
            readonly List<string> created = new List<string>();
            readonly List<FileStream> locks = new List<FileStream>();
            internal Session(bool elevated)
            {
                if (elevated != Filter.IsAdmin) throw new InvalidOperationException("Неподходящий уровень прав.");
                Folder = NewFolder(elevated);
                try
                {
                    foreach (var name in elevated ? Network : new[] { Player })
                    {
                        string path = Path.Combine(Folder, name);
                        using (var input = Resource(name))
                        using (var output = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                        {
                            created.Add(path);
                            input.CopyTo(output);
                        }
                        var held = File.Open(path, FileMode.Open, FileAccess.Read, FileShare.Read);
                        locks.Add(held);
                        Check(name, held);
                    }
                }
                catch { Dispose(); throw; }
            }

            public void Dispose()
            {
                foreach (var file in locks) file.Dispose();
                locks.Clear();
                for (int attempt = 0; attempt < 6; ++attempt)
                {
                    try
                    {
                        foreach (string file in created) File.Delete(file);
                        Directory.Delete(Folder, false);
                        return;
                    }
                    catch (DirectoryNotFoundException) { return; }
                    catch (IOException) { }
                    catch (UnauthorizedAccessException) { }
                    Thread.Sleep(150);
                }
            }
        }
    }
}
