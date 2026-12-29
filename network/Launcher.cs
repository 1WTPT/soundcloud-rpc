using System;
using System.Diagnostics;
using System.ComponentModel;
using System.IO;
using System.Reflection;
using System.Threading;
using System.Windows.Forms;
using System.Text;

[assembly: AssemblyTitle("SoundCloud RPC")]
[assembly: AssemblyDescription("SoundCloud RPC · Windows x64")]
[assembly: AssemblyProduct("SoundCloud RPC")]
[assembly: AssemblyVersion("0.2.0.0")]
[assembly: AssemblyFileVersion("0.2.0.0")]

namespace SoundCloudDirect
{
    internal static class Launcher
    {
        internal static readonly string Home = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "SoundCloudRPC");
        static readonly string Setting = Path.Combine(Home, "connection.txt");
        static string report = Path.Combine(Home, "network.log");

        internal static bool Existing()
        {
            int id;
            using (var self = Process.GetCurrentProcess()) id = self.Id;
            bool found = false;
            foreach (string name in new[] { "SoundCloudRPC", "SoundCloudRPC-Direct", "SoundCloudPlayer" })
                foreach (var proc in Process.GetProcessesByName(name))
                    using (proc) if (proc.Id != id) found = true;
            return found;
        }

        internal static bool? ReadMode(string file)
        {
            try
            {
                if (new FileInfo(file).Length > 40) return null;
                string mode = File.ReadAllText(file).Trim();
                if (mode == "direct") return true;
                if (mode == "system") return false;
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
            return null;
        }

        static void Note(string text, bool reset = false)
        {
            try
            {
                if (reset) File.WriteAllText(report, "SoundCloud RPC · v0.2.0\r\n", Encoding.UTF8);
                File.AppendAllText(report, DateTime.Now.ToString("dd.MM HH:mm:ss") + "   " + text + "\r\n", Encoding.UTF8);
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }

        internal static ProcessStartInfo Configure(string folder, Tunnel tunnel, string diagnostic)
        {
            var cfg = new ProcessStartInfo(Path.Combine(folder, Bundle.Player)) {
                WorkingDirectory = folder, UseShellExecute = false, Arguments = diagnostic
            };
            const string key = "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS";
            if (tunnel != null)
            {
                cfg.EnvironmentVariables[key] = ((cfg.EnvironmentVariables[key] ?? "") + " " + tunnel.BrowserFlags).Trim();
                cfg.EnvironmentVariables["SC_DIRECT_PORT"] = tunnel.Port.ToString();
            }
            else cfg.EnvironmentVariables.Remove("SC_DIRECT_PORT");
            cfg.EnvironmentVariables["SC_NETWORK_REPORT"] = report;
            cfg.EnvironmentVariables["SC_HOSTED"] = "1";
            cfg.EnvironmentVariables["PYINSTALLER_RESET_ENVIRONMENT"] = "1";
            return cfg;
        }

        internal static string NextAction(string folder)
        {
            var request = Path.Combine(folder, "action.txt");
            try
            {
                if (!File.Exists(request)) return "";
                if (new FileInfo(request).Length > 32 ||
                    (File.GetAttributes(request) & FileAttributes.ReparsePoint) != 0) return "";
                var action = File.ReadAllText(request).Trim();
                File.Delete(request);
                return action == "restart" || action == "network" ? action : "";
            }
            catch (IOException) { return ""; }
            catch (UnauthorizedAccessException) { return ""; }
        }

        static int RunSession(string folder, string diagnostic, bool direct, out bool choose)
        {
            choose = false;
            var link = direct ? Uplink.Find() : null;
            using (var lease = direct ? new Filter.Lease() : null)
            using (var proxy = direct ? new Tunnel(link) : null)
            {
                Note(direct
                    ? "Без VPN. " + link.Name + ". " + (lease.Owned ? "Встроенный ALT7." : "Уже запущенный zapret.")
                    : "Обычная сеть Windows.", true);
                if (diagnostic.Length == 0)
                {
                    try { File.WriteAllText(Setting, direct ? "direct" : "system", Encoding.ASCII); }
                    catch (IOException) { Note("Не удалось сохранить выбор сети."); }
                    catch (UnauthorizedAccessException) { Note("Не удалось сохранить выбор сети."); }
                }
                int code = 0;
                bool reported = false;
                var clock = Stopwatch.StartNew();
                for (int cycle = 0; ; ++cycle)
                {
                    var player = Configure(folder, proxy, diagnostic);
                    if (diagnostic == "--ui-check" && cycle != 0) player.Arguments = "--ui-close";
                    using (var checkJob = diagnostic.Length > 0 ? new FilterJob() : null)
                    using (var child = Process.Start(player))
                    {
                        // A timed-out diagnostic must not leave its own hidden
                        // PyInstaller and WebView2 processes running.
                        if (checkJob != null)
                        {
                            try { checkJob.Add(child); }
                            catch
                            {
                                if (!child.HasExited) child.Kill();
                                throw;
                            }
                        }
                        var started = Stopwatch.StartNew();
                        while (!child.WaitForExit(750))
                        {
                            if (diagnostic != "" && started.Elapsed.TotalSeconds > (diagnostic == "--stream-check" ? 200 : 85))
                                throw new TimeoutException("Диагностика заняла слишком много времени.");
                            if (!reported && lease != null && !lease.Alive)
                            {
                                Note("Сетевой фильтр остановлен.");
                                reported = true;
                            }
                            if (clock.Elapsed.TotalMinutes >= 5)
                            {
                                Counters(proxy);
                                clock.Restart();
                            }
                        }
                        code = child.ExitCode;
                    }
                    string action = NextAction(folder);
                    if (code != 0)
                    {
                        Note("Код выхода плеера " + code + ".");
                        break;
                    }
                    if (diagnostic == "--ui-check" && (cycle == 0 ? action != "restart" : action != ""))
                        return 9;
                    if (action == "restart" && (diagnostic == "" || diagnostic == "--ui-check"))
                    {
                        Note("Перезапуск плеера.");
                        continue;
                    }
                    choose = action == "network" && diagnostic == "";
                    break;
                }
                Counters(proxy);
                return code;
            }
        }

        static int Start(string diagnostic, bool forcePrompt)
        {
            bool test = diagnostic.Length != 0;
            if (Filter.IsAdmin)
                throw new InvalidOperationException("Откройте приложение обычным двойным щелчком. Для запуска фильтра Windows отдельно запросит права.");
            if (!test && Existing())
            {
                MessageBox.Show("SoundCloud RPC уже открыт.\n\nНажмите Open возле часов. Если открыта старая версия, закройте её через Close и запустите новый EXE.",
                    "SoundCloud RPC", MessageBoxButtons.OK, MessageBoxIcon.Information);
                return 0;
            }
            Directory.CreateDirectory(Home);
            if (test)
            {
                report = Path.Combine(Home, "network-check.log");
                Note("Начало проверки " + diagnostic, true);
            }
            bool? selected = test ? (bool?)(diagnostic == "--network-check" || diagnostic == "--stream-check") :
                (forcePrompt ? null : ReadMode(Setting));
            if (!selected.HasValue) selected = NetworkChoice.Ask();
            if (!selected.HasValue) return 0;
            using (var payload = new Bundle.Session(false))
            {
                while (true)
                {
                    bool choose;
                    int status;
                    try
                    {
                        status = RunSession(payload.Folder, diagnostic, selected.Value, out choose);
                    }
                    catch (Exception e)
                    {
                        if (test || !selected.Value) throw;
                        var win = e as Win32Exception;
                        string message = win != null && win.NativeErrorCode == 1223 ?
                            "Запуск встроенного фильтра отменён." : e.Message;
                        if (MessageBox.Show(message + "\n\nОткрыть SoundCloud через обычную сеть Windows?",
                            "SoundCloud RPC · сеть", MessageBoxButtons.YesNo, MessageBoxIcon.Information) != DialogResult.Yes)
                            return 1;
                        selected = false;
                        continue;
                    }
                    Note("Сеанс завершён.");
                    if (!choose) return status;
                    var choice = NetworkChoice.Ask();
                    if (!choice.HasValue) return 0;
                    selected = choice;
                }
            }
        }

        static void Counters(Tunnel proxy)
        {
            if (proxy == null) return;
            Note(String.Format("Подключений {0}, ошибок подключения {1}, соединений с аудиосервером {2}, получено {3:N0} байт.",
                proxy.Connections, proxy.Errors, proxy.MediaCount, Interlocked.Read(ref proxy.MediaBytes)));
        }

        [STAThread]
        static int Main(string[] args)
        {
            if (args.Length > 0 && args[0] == "--filter")
            {
                try { return Filter.Guard(args); }
                catch (Win32Exception e) { return 1000 + e.NativeErrorCode; }
                catch (Exception) { return 40; }
            }
            if (args.Length > 1) return 3;
            string mode = args.Length == 0 ? "" : args[0];
            bool test = mode == "--network-check" || mode == "--system-check" || mode == "--ui-check" || mode == "--stream-check";
            try
            {
                if (mode == "--check") { Bundle.Verify(); return 0; }
                if (mode != "" && mode != "--settings" && mode != "--licenses" && !test) return 3;
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                if (mode == "--licenses") { NetworkChoice.ShowNotices(); return 0; }
                bool first;
                using (var mutex = new Mutex(true, @"Local\SoundCloudRPC.Portable.2", out first))
                {
                    if (!first)
                    {
                        if (test) return 5;
                        MessageBox.Show("SoundCloud RPC уже запущен. Выберите Open в трее возле часов.",
                            "SoundCloud RPC", MessageBoxButtons.OK, MessageBoxIcon.Information);
                        return 0;
                    }
                    try { return Start(test ? mode : "", mode == "--settings"); }
                    finally { mutex.ReleaseMutex(); }
                }
            }
            catch (Exception ex)
            {
                if (test)
                {
                    var win = ex as Win32Exception;
                    Note("Диагностика остановлена. " + ex.GetType().Name + " " +
                         (win == null ? ex.Message : win.NativeErrorCode.ToString()));
                }
                if (!test && mode != "--check")
                    MessageBox.Show(ex.Message, "SoundCloud RPC", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return 1;
            }
        }
    }
}
