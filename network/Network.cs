// Private WebView2 transport for the local SoundCloud RPC installation.
// The browser performs TLS. No proxy certificates, cookies or saved URLs.
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Management;
using System.Net;
using System.Net.NetworkInformation;
using System.Net.Security;
using System.Net.Sockets;
using System.Security.Authentication;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace SoundCloudDirect
{
    internal sealed class Uplink
    {
        internal const int FirstPort = 40600, LastPort = 41099;
        internal readonly IPAddress Address;
        internal readonly int Index;
        internal readonly string Name;
        int next = Guid.NewGuid().GetHashCode() & 0xffff;

        Uplink(NetworkInterface nic, IPAddress address)
        {
            Index = nic.GetIPProperties().GetIPv4Properties().Index;
            Name = nic.NetworkInterfaceType == NetworkInterfaceType.Wireless80211 ? "Wi-Fi" : "Ethernet";
            Address = address;
        }

        internal static Uplink Find()
        {
            var ids = new HashSet<int>();
            using (var search = new ManagementObjectSearcher(@"root\StandardCimv2",
                "SELECT InterfaceIndex FROM MSFT_NetAdapter WHERE HardwareInterface=TRUE AND Virtual=FALSE"))
            using (var result = search.Get())
                foreach (ManagementObject adapter in result)
                    using (adapter) ids.Add(Convert.ToInt32(adapter["InterfaceIndex"]));

            var physical = NetworkInterface.GetAllNetworkInterfaces()
                .Where(n => n.OperationalStatus == OperationalStatus.Up && n.Supports(NetworkInterfaceComponent.IPv4))
                .Where(n => ids.Contains(n.GetIPProperties().GetIPv4Properties().Index))
                .Where(n => n.GetIPProperties().GatewayAddresses.Any(g => g.Address.AddressFamily == AddressFamily.InterNetwork))
                .OrderBy(n => n.NetworkInterfaceType == NetworkInterfaceType.Ethernet ? 0 : 1);
            foreach (var nic in physical)
            {
                var v4 = nic.GetIPProperties().UnicastAddresses.FirstOrDefault(a =>
                    a.Address.AddressFamily == AddressFamily.InterNetwork &&
                    !IPAddress.IsLoopback(a.Address) && !a.Address.ToString().StartsWith("169.254."));
                if (v4 != null) return new Uplink(nic, v4.Address);
            }
            throw new InvalidOperationException("Нет активного Ethernet или Wi-Fi со шлюзом IPv4. Проверьте подключение.");
        }

        internal TcpClient Dial(IPAddress ip, bool scoped)
        {
            for (int i = 0; ; i++)
            {
                try { return TryDial(ip, scoped); }
                catch (SocketException ex)
                {
                    if (!scoped || i >= 15 || ex.SocketErrorCode != SocketError.AddressAlreadyInUse) throw;
                    // A previous connection to this destination may still be in TIME_WAIT.
                }
            }
        }

        TcpClient TryDial(IPAddress ip, bool scoped)
        {
            var tcp = new TcpClient(AddressFamily.InterNetwork);
            try
            {
                var socket = tcp.Client;
                socket.ExclusiveAddressUse = true;
                socket.NoDelay = true;
                // Windows IP_UNICAST_IF takes the interface index in network byte order.
                socket.SetSocketOption(SocketOptionLevel.IP, (SocketOptionName)31, IPAddress.HostToNetworkOrder(Index));
                if (scoped)
                {
                    const int count = LastPort - FirstPort + 1;
                    for (int i = 0; i < count; i++)
                    {
                        int port = FirstPort + (int)((uint)Interlocked.Increment(ref next) % count);
                        try { socket.Bind(new IPEndPoint(Address, port)); break; }
                        catch (SocketException e)
                        {
                            if (e.SocketErrorCode != SocketError.AddressAlreadyInUse && e.SocketErrorCode != SocketError.AccessDenied) throw;
                        }
                    }
                    if (!socket.IsBound) throw new IOException("Свободные порты SoundCloud закончились.");
                }
                else socket.Bind(new IPEndPoint(Address, 0)); // DNS does not go into the filter.
                var pending = socket.BeginConnect(new IPEndPoint(ip, 443), null, null);
                using (var signal = pending.AsyncWaitHandle)
                {
                    if (!signal.WaitOne(3000)) throw new TimeoutException("Нет ответа от узла.");
                    socket.EndConnect(pending);
                }
                var local = (IPEndPoint)socket.LocalEndPoint;
                if (!Address.Equals(local.Address) || (scoped && (local.Port < FirstPort || local.Port > LastPort)))
                    throw new IOException("Не удалось выбрать прямое подключение.");
                return tcp;
            }
            catch { tcp.Close(); throw; }
        }
    }

    internal sealed class Resolver
    {
        // Only A records for the exact SoundCloud suffixes are requested via HTTPS.
        internal sealed class Record { public int type { get; set; } public string data { get; set; } public int TTL { get; set; } }
        internal sealed class Result { public int Status { get; set; } public Record[] Answer { get; set; } }
        sealed class CacheEntry
        {
            public IPAddress[] Addresses;
            public DateTime Until;
            public int Next;
        }

        readonly Uplink uplink;
        readonly Dictionary<string, CacheEntry> records = new Dictionary<string, CacheEntry>();
        internal Resolver(Uplink link) { uplink = link; }

        internal static bool IsInternet(IPAddress ip)
        {
            if (ip.AddressFamily != AddressFamily.InterNetwork) return false;
            byte[] b = ip.GetAddressBytes();
            return b[0] != 0 && b[0] != 10 && b[0] != 127 && b[0] < 224 &&
                !(b[0] == 100 && b[1] >= 64 && b[1] < 128) &&
                !(b[0] == 169 && b[1] == 254) && !(b[0] == 172 && b[1] >= 16 && b[1] <= 31) &&
                !(b[0] == 192 && (b[1] == 168 || b[1] == 0)) &&
                !(b[0] == 198 && (b[1] == 18 || b[1] == 19 || (b[1] == 51 && b[2] == 100))) &&
                !(b[0] == 203 && b[1] == 0 && b[2] == 113);
        }

        Record[] Query(string host, string server)
        {
            using (var tcp = uplink.Dial(IPAddress.Parse(server), false))
            using (var stream = new SslStream(tcp.GetStream(), false))
            {
                stream.ReadTimeout = stream.WriteTimeout = 3500;
                stream.AuthenticateAsClient("dns.google", null, SslProtocols.Tls12, false);
                byte[] q = Encoding.ASCII.GetBytes("GET /resolve?name=" + host + "&type=A HTTP/1.0\r\n" +
                    "Host: dns.google\r\nAccept: application/dns-json\r\nConnection: close\r\n\r\n");
                stream.Write(q, 0, q.Length);
                byte[] buf = new byte[32768];
                int n, used = 0;
                while ((n = stream.Read(buf, used, buf.Length - used)) > 0)
                {
                    used += n;
                    if (used == buf.Length) throw new IOException("Большой ответ DNS.");
                }
                string response = Encoding.UTF8.GetString(buf, 0, used);
                int end = response.IndexOf("\r\n\r\n", StringComparison.Ordinal);
                if (end < 0 || !Regex.IsMatch(response, @"^HTTP/1\.[01] 200 ")) throw new IOException("Ошибка DNS.");
                var parsed = new JavaScriptSerializer().Deserialize<Result>(response.Substring(end + 4));
                if (parsed == null || parsed.Status != 0 || parsed.Answer == null) throw new IOException("Нет DNS-записи.");
                return parsed.Answer.Where(r => r.type == 1).ToArray();
            }
        }

        internal IPAddress[] Resolve(string host)
        {
            if (!Tunnel.Allowed(host)) throw new ArgumentException("Домен не разрешён.");
            CacheEntry entry;
            lock (records)
            {
                if (!records.TryGetValue(host, out entry))
                {
                    if (records.Count >= 256) records.Clear();
                    records.Add(host, entry = new CacheEntry());
                }
            }
            lock (entry)
            {
                if (entry.Until <= DateTime.UtcNow)
                {
                    Record[] answers;
                    try { answers = Query(host, "8.8.8.8"); }
                    catch (Exception) { answers = Query(host, "8.8.4.4"); }
                    var results = answers.Select(r => IPAddress.Parse(r.data)).Where(IsInternet).Distinct().Take(8).ToArray();
                    if (results.Length == 0) throw new IOException("Нет внешнего IPv4.");
                    entry.Addresses = results;
                    entry.Next = 0;
                    entry.Until = DateTime.UtcNow.AddSeconds(Math.Max(1, Math.Min(120, answers.Min(r => r.TTL))));
                }
                int start = entry.Next;
                entry.Next = (start + 1) % entry.Addresses.Length;
                return entry.Addresses.Skip(start).Concat(entry.Addresses.Take(start)).ToArray();
            }
        }
    }
}
