// Local regression checks. The optional VM check loads a driver with
// interception disabled. No UAC prompt, DNS or external sockets.
using System;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Text;

namespace SoundCloudDirect
{
    static class NetworkChecks
    {
        static void Check(bool valid, string reason)
        {
            if (!valid) throw new InvalidOperationException(reason);
        }

        static void Rejected(int port, string line)
        {
            using (var socket = new TcpClient("127.0.0.1", port))
            using (var s = socket.GetStream())
            {
                s.ReadTimeout = 3500;
                byte[] hdr = Encoding.ASCII.GetBytes(line + "\r\n\r\n");
                s.Write(hdr, 0, hdr.Length);
                var status = new StreamReader(s).ReadLine();
                Check(status == "HTTP/1.1 403 Forbidden", "Unexpected response to " + line);
            }
        }

        static void Main(string[] args)
        {
            if (args.Length > 0)
            {
                Environment.Exit(args[0] == "--filter" ? Filter.Guard(args) : 3);
                return;
            }
            Bundle.Verify();
            Filter.CheckNativeArguments();
            Filter.CheckFilterLifecycle();
            Check(Bundle.Network.Length == 7 && !Bundle.Network.Contains(Bundle.Player), "Unexpected elevated file");
            string notices = Bundle.ReadNotices();
            Check(notices.Contains("Cygwin") && notices.Contains("WinDivert") && notices.Contains("Flowseal"), "Missing notices");
            bool bad = false;
            try { Bundle.Check("winws2.exe", new MemoryStream(new byte[] { 0,1,2 })); }
            catch (InvalidDataException) { bad = true; }
            Check(bad, "Modified resource accepted");
            string rule = Filter.Arguments("SoundCloudRPC (1).exe");
            Check(rule.Contains("--applist=player:SoundCloudRPC (1).exe") && rule.Contains("--filter-applist=player")
                && rule.Contains("soundcloud.com,sndcdn.com,soundcloud.cloud")
                && rule.Contains("tcp.SrcPort >= 40600") && rule.Contains("tcp.SrcPort <= 41099")
                && rule.Contains("--wf-tcp-out=443") && !rule.Contains("--wf-udp"), "Filter scope changed");
            foreach (var filename in new[] { "bad,other.exe", "x\".exe", "x\n.exe", @"..\other.exe", "@test.exe" })
            {
                bad = false;
                try { Filter.Arguments(filename); }
                catch (InvalidOperationException) { bad = true; }
                Check(bad, "Unexpected process input accepted");
            }
            string dir = Directory.CreateDirectory(Path.Combine(Path.GetTempPath(), Guid.NewGuid().ToString("N"))).FullName;
            string file = Path.Combine(dir, "action.txt");
            try
            {
                Check(!Launcher.ReadMode(file).HasValue, "Missing preference was accepted");
                foreach (var value in new[] { "direct", "system", "garbage", new string('a', 100) })
                {
                    File.WriteAllText(file, value);
                    bool? expected = value == "system" ? false : value == "direct" ? true : (bool?)null;
                    Check(Launcher.ReadMode(file) == expected, "Mode parser");
                }
                foreach (string action in new[] { "network", "restart", "any-other-command" })
                {
                    File.WriteAllText(file, action);
                    Check(Launcher.NextAction(dir) == (action == "any-other-command" ? "" : action), "Invalid action");
                    Check(Launcher.NextAction(dir) == "", "Request consumed twice");
                }
            }
            finally { File.Delete(file); Directory.Delete(dir); }
            foreach (var h in new[] { "soundcloud.com", "w.soundcloud.com", "sndcdn.com",
                    "i1.sndcdn.com", "a-v2.sndcdn.com", "soundcloud.cloud",
                    "playback.media-streaming.soundcloud.cloud" })
                Check(Tunnel.Allowed(h), "Allowed domain rejected " + h);
            foreach (var h in new[] { "localhost", "127.0.0.1", "soundcloud.com.example.org",
                    "sndcdn.com.example.org", "soundcloud.cloud.example.org", "xsoundcloud.com",
                    "x-sndcdn.com", "not-soundcloud.cloud", "-a.soundcloud.com", "a-.sndcdn.com",
                    "a..soundcloud.cloud", "soundcloud.com@127.0.0.1", "x\n.soundcloud.com",
                    new string('a', 64) + ".soundcloud.com", "soundcloud.com\0" })
                Check(!Tunnel.Allowed(h), "Unexpected domain accepted " + h);
            foreach (var address in new[] { "0.0.0.0", "::1", "127.1.2.3", "10.0.0.1",
                    "172.16.0.1", "172.31.255.254", "192.168.1.1", "169.254.169.254", "100.64.0.1",
                    "100.127.255.254", "198.18.0.1", "192.0.2.9", "198.51.100.2", "203.0.113.8",
                    "224.0.0.1", "255.255.255.255" })
                Check(!Resolver.IsInternet(IPAddress.Parse(address)), "Unexpected IP " + address);
            Check(Resolver.IsInternet(IPAddress.Parse("8.8.8.8")), "Public address rejected");

            const string key = "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS";
            string before = Environment.GetEnvironmentVariable(key);
            int port;
            // No valid uplink on purpose. All requests below must stop before DNS.
            using (var t = new Tunnel(null))
            {
                port = t.Port;
                string[] lines = { "CONNECT soundcloud.com:80 HTTP/1.1",
                    "CONNECT soundcloud.com:1443 HTTP/1.1", "CONNECT example.org:443 HTTP/1.1",
                    "CONNECT localhost:443 HTTP/1.1", "CONNECT 127.0.0.1:443 HTTP/1.0",
                    "CONNECT foo.soundcloud.com.evil.com:443 HTTP/1.1", "GET / HTTP/1.1",
                    "CONNECT user@soundcloud.com:443 HTTP/1.1", "CONNECT [::1]:443 HTTP/1.1" };
                foreach (string line in lines) Rejected(port, line);
                Check(t.Connections == 0 && t.Errors == 0 && t.Rejected == lines.Length,
                      "Request escaped local validation");
                var player = Launcher.Configure(dir, t, "");
                var system = Launcher.Configure(dir, null, "");
                Check(system.EnvironmentVariables["SC_DIRECT_PORT"] == null, "Port in system mode");
                Check(system.EnvironmentVariables[key] == before, "PAC in system mode");
                Check(player.EnvironmentVariables["SC_DIRECT_PORT"] == port.ToString(), "Port mismatch");
                Check(player.EnvironmentVariables[key].EndsWith(t.BrowserFlags), "Missing PAC");
                Check(Environment.GetEnvironmentVariable(key) == before, "Parent environment changed");
                var listeners = System.Net.NetworkInformation.IPGlobalProperties.GetIPGlobalProperties()
                    .GetActiveTcpListeners();
                Check(listeners.Any(x => x.Port == port && IPAddress.Loopback.Equals(x.Address)),
                      "Local listener not started");
                Check(!listeners.Any(x => x.Port == port && IPAddress.Any.Equals(x.Address)),
                      "Unexpected wildcard listener");
                // The test harness evaluates only this repository's generated PAC.
                Console.WriteLine(port + " " + t.BrowserFlags.Split(new[] { ',' }, 2)[1]);
            }
            var after = System.Net.NetworkInformation.IPGlobalProperties.GetIPGlobalProperties()
                .GetActiveTcpListeners();
            Check(!after.Any(x => x.Port == port && IPAddress.Loopback.Equals(x.Address)), "Listener leak");
        }
    }
}
