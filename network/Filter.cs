using System;
using System.IO;
using System.Diagnostics;
using System.ComponentModel;
using System.Reflection;
using System.Text.RegularExpressions;
using System.Security.Principal;
using System.Threading;
using System.Globalization;
using System.Runtime.InteropServices;

namespace SoundCloudDirect
{
    internal static class Filter
    {
        internal static bool IsAdmin
        {
            get { return new WindowsPrincipal(WindowsIdentity.GetCurrent()).IsInRole(WindowsBuiltInRole.Administrator); }
        }

        internal static bool Running()
        {
            foreach (string name in new[] { "winws2", "winws" })
            {
                // GetProcessesByName enumerates elevated processes without opening
                // privileged handles. HasExited may require unavailable access.
                var found = Process.GetProcessesByName(name);
                foreach (Process process in found) process.Dispose();
                if (found.Length > 0) return true;
            }
            return false;
        }

        // The only variable filter argument is the actual launcher basename. Restrict
        // syntax before giving it to either the Windows parser or winws2.
        internal static string Arguments(string application)
        {
            if (!Regex.IsMatch(application, @"\A[a-zA-Z0-9_][a-zA-Z0-9_ ().-]{0,110}\.[Ee][Xx][Ee]\z",
                    RegexOptions.CultureInvariant))
                throw new InvalidOperationException("Для встроенного режима переименуйте файл в SoundCloudRPC.exe.");

            string a = Uplink.FirstPort.ToString(), b = Uplink.LastPort.ToString();
            string match = "((outbound and tcp.SrcPort >= " + a + " and tcp.SrcPort <= " + b +
                ") or (inbound and tcp.DstPort >= " + a + " and tcp.DstPort <= " + b + "))";
            return String.Join(" ", new[] {
                "--wf-tcp-out=443", "--wf-raw-filter=\"" + match + "\"",
                "--lua-init=@zapret-lib.lua", "--lua-init=@zapret-antidpi.lua",
                "--blob=tls_google3:@tls-google3.bin", "--name=SoundCloudRPC-ALT7",
                "\"--applist=player:" + application + "\"", "--filter-applist=player",
                "--filter-tcp=443", "--hostlist-domains=soundcloud.com,sndcdn.com,soundcloud.cloud",
                "--payload=tls_client_hello",
                "--lua-desync=multisplit:pos=2,sld+2,midsld+2,endhost-3:seqovl=600:seqovl_pattern=tls_google3"
            });
        }

        static string Channel(string token, string suffix) { return @"Local\SoundCloudDirect." + token + "." + suffix; }

        // The UI and proxy continue to run as the desktop user. The privileged
        // child monitors its specific parent and owns only its own winws2.
        internal static int Guard(string[] args)
        {
            int pid;
            long creation;
            Guid key;
            if (args.Length != 4 || !IsAdmin || !Int32.TryParse(args[1], out pid) ||
                !Int64.TryParse(args[2], out creation) || !Guid.TryParseExact(args[3], "N", out key)) return 10;
            using (var owner = Process.GetProcessById(pid))
            using (var ready = EventWaitHandle.OpenExisting(Channel(args[3], "ready")))
            using (var done = EventWaitHandle.OpenExisting(Channel(args[3], "done")))
            {
                if (owner.StartTime.ToUniversalTime().ToFileTimeUtc() != creation ||
                    !String.Equals(owner.MainModule.FileName, Assembly.GetExecutingAssembly().Location, StringComparison.OrdinalIgnoreCase)) return 11;
                if (owner.HasExited || done.WaitOne(0)) return 12;
                if (Running()) return 13;
                string rules = Arguments(Path.GetFileName(Assembly.GetExecutingAssembly().Location));
#if CHECK_BUNDLE
                // The test executable never intercepts traffic. A bounded
                // timer keeps winws2 alive long enough to test the real lease.
                rules = "--intercept=0 " + rules +
                    " \"--lua-init=timer_set('SC_CHECK',function() end,15000,true)\"";
#endif
                using (var payload = new Bundle.Session(true))
                using (var job = new FilterJob())
                using (var worker = Process.Start(StartInfo(payload.Folder, rules)))
                {
                    try
                    {
                        job.Add(worker);
                        if (worker.WaitForExit(1500)) return 20;
                        ready.Set();
                        while (!owner.HasExited && !done.WaitOne(350))
                            if (worker.HasExited) return 21;
                        return 0;
                    }
                    finally
                    {
                        if (!worker.HasExited) { worker.Kill(); worker.WaitForExit(2500); }
                    }
                }
            }
        }

        static ProcessStartInfo StartInfo(string folder, string rules)
        {
            var start = new ProcessStartInfo(Path.Combine(folder, "winws2.exe"), rules) {
                UseShellExecute = false, CreateNoWindow = true, WorkingDirectory = folder
            };
            // Don't search user-controlled executable or Lua paths from an elevated process.
            string system = Environment.SystemDirectory;
            start.EnvironmentVariables.Clear();
            start.EnvironmentVariables["SystemRoot"] = Path.GetDirectoryName(system);
            start.EnvironmentVariables["windir"] = Path.GetDirectoryName(system);
            start.EnvironmentVariables["PATH"] = system;
            start.EnvironmentVariables["TEMP"] = folder;
            start.EnvironmentVariables["TMP"] = folder;
            start.EnvironmentVariables["LANG"] = "C.UTF-8";
            return start;
        }

#if CHECK_BUNDLE
        // Test binary only. The default --dry-run exits before driver initialization.
        internal static void CheckNativeArguments()
        {
            if (!IsAdmin) return;
            bool checkDriver = Environment.GetEnvironmentVariable("SC_TEST_DRIVER") == "1";
            var payload = new Bundle.Session(true);
            string folder = payload.Folder;
            using (payload)
            {
                var rules = Arguments("SoundCloudRPC.exe");
                NativeCheck(folder, "--dry-run " + rules, false);
                // Explicit manual integration test on an ephemeral Windows VM only.
                // --intercept=0 uses the WinDivert filter 'false', retains the sandbox,
                // initializes Lua and exits. It cannot capture packets.
                if (checkDriver)
                {
                    NativeCheck(folder, "--intercept=0 " + rules +
                        " \"--lua-init=assert(type(multisplit)=='function' and #tls_google3==600);print('SC_LUA_OK')\"", true);
                }
            }
            if (!Directory.Exists(folder)) return;
            var remaining = Directory.GetFileSystemEntries(folder);
            if (!checkDriver || !payload.DriverCleanupScheduled || remaining.Length != 1 ||
                Path.GetFileName(remaining[0]) != "WinDivert64.sys")
                throw new IOException("Unexpected files after native check: " +
                    String.Join(", ", Array.ConvertAll(remaining, p => Path.GetFileName(p))));
            using (var data = File.OpenRead(remaining[0])) Bundle.Check("WinDivert64.sys", data);
            Console.Error.WriteLine("Only the verified driver is still loaded. Its removal is scheduled at reboot.");
        }

        internal static void CheckFilterLifecycle()
        {
            if (!IsAdmin || Environment.GetEnvironmentVariable("SC_TEST_DRIVER") != "1") return;
            if (Running()) throw new InvalidOperationException("Requires a clean test VM");
            using (var test = new Lease())
            {
                if (!test.Owned || !test.Alive || !Running())
                    throw new InvalidOperationException("No owned filter after ready signal");
                Console.Error.WriteLine("SC_FILTER_READY");
            }
            if (Running()) throw new InvalidOperationException("Owned filter still running after Close");
            Console.Error.WriteLine("SC_FILTER_CLOSED");
        }

        static void NativeCheck(string folder, string arguments, bool requireLua)
        {
            var start = StartInfo(folder, arguments);
            start.RedirectStandardError = true;
            start.RedirectStandardOutput = true;
            using (var job = new FilterJob())
            using (var child = Process.Start(start))
            {
                if (requireLua) job.Add(child);
                var stdout = child.StandardOutput.ReadToEndAsync();
                var stderr = child.StandardError.ReadToEndAsync();
                if (!child.WaitForExit(15000))
                {
                    child.Kill();
                    throw new TimeoutException("Native argument check timed out");
                }
                Console.Error.WriteLine(stdout.Result);
                Console.Error.WriteLine(stderr.Result);
                if (child.ExitCode != 0 || (requireLua && !(stdout.Result + stderr.Result).Contains("SC_LUA_OK")))
                    throw new InvalidOperationException("Filter check failed with code " + child.ExitCode);
            }
        }
#endif

        internal sealed class Lease : IDisposable
        {
            EventWaitHandle done;
            Process helper;
            internal bool Alive { get { return helper == null ? Running() : !helper.HasExited; } }
            internal bool Owned { get { return helper != null; } }
            internal Lease()
            {
                if (Running()) return;
                Arguments(Path.GetFileName(Assembly.GetExecutingAssembly().Location));
                string token = Guid.NewGuid().ToString("N");
                using (var parent = Process.GetCurrentProcess())
                using (var ready = new EventWaitHandle(false, EventResetMode.ManualReset, Channel(token, "ready")))
                {
                    done = new EventWaitHandle(false, EventResetMode.ManualReset, Channel(token, "done"));
                    try
                    {
                        var args = "--filter " + parent.Id + " " + parent.StartTime.ToUniversalTime().ToFileTimeUtc().ToString(CultureInfo.InvariantCulture) + " " + token;
                        helper = Process.Start(new ProcessStartInfo(Assembly.GetExecutingAssembly().Location, args) {
#if CHECK_BUNDLE
                            // The integration test runs on an already elevated VM.
                            UseShellExecute = false, CreateNoWindow = true,
#else
                            UseShellExecute = true, Verb = "runas", WindowStyle = ProcessWindowStyle.Hidden,
#endif
                            WorkingDirectory = Environment.SystemDirectory
                        });
                        for (int i = 0; i < 100; i++)
                        {
                            if (ready.WaitOne(150)) return;
                            if (helper.HasExited)
                            {
                                int code = helper.ExitCode;
                                if (code == 13 && Running()) { Dispose(); return; }
                                throw new InvalidOperationException("Не удалось запустить профиль SoundCloud (" + code + ").\nПроверьте, разрешает ли Windows запуск WinDivert. Можно выбрать обычную сеть.");
                            }
                        }
                        throw new TimeoutException("Нет ответа от zapret. Попробуйте снова.");
                    }
                    catch { Dispose(); throw; }
                }
            }
            public void Dispose()
            {
                if (done != null) { done.Set(); done.Dispose(); done = null; }
                if (helper != null) { helper.WaitForExit(5000); helper.Dispose(); helper = null; }
            }
        }
    }

    // Tie the lifetime of this specific elevated child to its owner even on a crash.
    internal sealed class FilterJob : IDisposable
    {
        [DllImport("kernel32.dll", SetLastError=true, CharSet=CharSet.Unicode)]
        static extern IntPtr CreateJobObject(IntPtr attributes, string name);
        [DllImport("kernel32.dll", SetLastError=true)]
        static extern bool SetInformationJobObject(IntPtr job, int kind, IntPtr info, uint size);
        [DllImport("kernel32.dll", SetLastError=true)]
        static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
        [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
        IntPtr handle;
        public FilterJob()
        {
            // JOBOBJECT_EXTENDED_LIMIT_INFORMATION, Windows x64.
            if (IntPtr.Size != 8) throw new PlatformNotSupportedException();
            handle = CreateJobObject(IntPtr.Zero, null);
            if (handle == IntPtr.Zero) throw new Win32Exception();
            var buffer = new byte[144];
            Buffer.BlockCopy(BitConverter.GetBytes(0x2000), 0, buffer, 16, 4); // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            var pin = GCHandle.Alloc(buffer, GCHandleType.Pinned);
            try
            {
                if (!SetInformationJobObject(handle, 9, pin.AddrOfPinnedObject(), (uint)buffer.Length))
                { int error = Marshal.GetLastWin32Error(); Dispose(); throw new Win32Exception(error); }
            }
            finally { pin.Free(); }
        }
        public void Add(Process process)
        {
            if (!AssignProcessToJobObject(handle, process.Handle)) throw new Win32Exception();
        }
        public void Dispose() { if (handle != IntPtr.Zero) { CloseHandle(handle); handle = IntPtr.Zero; } }
    }
}
