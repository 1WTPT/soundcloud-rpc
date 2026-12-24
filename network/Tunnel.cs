using System;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;

namespace SoundCloudDirect
{
    internal sealed class Tunnel : IDisposable
    {
        static readonly Regex Target = new Regex(
            @"\A(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*(?:soundcloud\.com|sndcdn\.com|soundcloud\.cloud)\z",
            RegexOptions.CultureInvariant | RegexOptions.Compiled);
        internal static bool Allowed(string host) { return host.Length <= 253 && Target.IsMatch(host); }
        static readonly byte[] Ok = Encoding.ASCII.GetBytes("HTTP/1.1 200 Connection Established\r\n\r\n");
        static readonly byte[] Deny = Encoding.ASCII.GetBytes("HTTP/1.1 403 Forbidden\r\nConnection: close\r\nContent-Length: 0\r\n\r\n");
        static readonly byte[] Failed = Encoding.ASCII.GetBytes("HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\nContent-Length: 0\r\n\r\n");
        readonly TcpListener listener = new TcpListener(IPAddress.Loopback, 0);
        readonly SemaphoreSlim slots = new SemaphoreSlim(64);
        readonly Uplink uplink;
        readonly Resolver resolver;
        internal int Port { get; private set; }
        internal int Connections, Errors, Rejected, MediaCount;
        internal long MediaBytes;
        volatile bool stopping;

        internal Tunnel(Uplink link)
        {
            uplink = link;
            resolver = new Resolver(link);
            int workers, io;
            ThreadPool.GetMinThreads(out workers, out io);
            ThreadPool.SetMinThreads(Math.Max(32, workers), io);
            listener.ExclusiveAddressUse = true;
            listener.Start(64);
            Port = ((IPEndPoint)listener.LocalEndpoint).Port;
            var thread = new Thread(Accept) { IsBackground = true };
            thread.Start();
        }

        internal string BrowserFlags
        {
            get
            {
                string pac = @"function FindProxyForURL(url,host){" +
                  @"if (/(^|\.)(soundcloud\.com|sndcdn\.com|soundcloud\.cloud)\.?$/i.test(host)) " +
                  "return 'PROXY 127.0.0.1:" + Port + "';return 'DIRECT';}";
                return "--disable-quic --proxy-pac-url=data:application/x-ns-proxy-autoconfig;base64," +
                    Convert.ToBase64String(Encoding.ASCII.GetBytes(pac));
            }
        }

        void Accept()
        {
            while (!stopping)
            {
                try
                {
                    TcpClient client = listener.AcceptTcpClient();
                    if (!slots.Wait(0)) { client.Close(); continue; }
                    ThreadPool.QueueUserWorkItem(Handle, client);
                }
                catch (ObjectDisposedException) { return; }
                catch (SocketException) { if (!stopping) Thread.Sleep(100); }
            }
        }

        // Read up to the end of the local CONNECT header. Leave TLS in the socket.
        static string GetTarget(NetworkStream input)
        {
            input.ReadTimeout = 5000;
            byte[] line = new byte[8192];
            int end = 0;
            var timer = System.Diagnostics.Stopwatch.StartNew();
            for (int i = 0; i < line.Length; i++)
            {
                if (timer.ElapsedMilliseconds > 5000) return null;
                int b = input.ReadByte();
                if (b < 0) return null;
                line[i] = (byte)b;
                if (b != '\n' || i < 1 || line[i-1] != '\r') continue;
                if (end == 0) end = i - 1;
                if (i < 3 || line[i-2] != '\n' || line[i-3] != '\r') continue;
                var first = Encoding.ASCII.GetString(line, 0, end);
                var match = Regex.Match(first, @"\ACONNECT ([a-zA-Z0-9.-]+):443 HTTP/1\.[01]\z");
                if (!match.Success) return null;
                string host = match.Groups[1].Value.ToLowerInvariant();
                if (host.EndsWith(".")) host = host.Substring(0,host.Length-1);
                return Allowed(host) ? host : null;
            }
            return null;
        }

        TcpClient Connect(string host)
        {
            foreach (var ip in resolver.Resolve(host))
            {
                try { return uplink.Dial(ip, true); }
                catch (SocketException) { }
                catch (TimeoutException) { }
            }
            throw new IOException("Соединение не установлено.");
        }

        async Task Forward(Stream source, Stream destination, bool media, Timer watchdog)
        {
            byte[] buf = new byte[32768];
            int count;
            try
            {
                while (!stopping && (count = await source.ReadAsync(buf, 0, buf.Length).ConfigureAwait(false)) > 0)
                {
                    if (media) Interlocked.Add(ref MediaBytes, count);
                    watchdog.Change(120000, Timeout.Infinite);
                    await destination.WriteAsync(buf, 0, count).ConfigureAwait(false);
                }
            }
            catch (IOException) { }
            catch (ObjectDisposedException) { }
            catch (SocketException) { }
        }

        async void Handle(object state)
        {
            var client = (TcpClient)state;
            try
            {
                using (client)
                using (var input = client.GetStream())
                {
                    client.NoDelay = true;
                    var host = GetTarget(input);
                    if (host == null)
                    {
                        Interlocked.Increment(ref Rejected);
                        input.Write(Deny, 0, Deny.Length);
                        return;
                    }
                    TcpClient upstream;
                    try { upstream = Connect(host); }
                    catch (Exception)
                    {
                        Interlocked.Increment(ref Errors);
                        input.Write(Failed, 0, Failed.Length);
                        return;
                    }
                    using (upstream)
                    using (var output = upstream.GetStream())
                    using (var watchdog = new Timer(_ => { client.Close(); upstream.Close(); }, null, 12000, Timeout.Infinite))
                    {
                        bool media = host.EndsWith(".media-streaming.soundcloud.cloud") || host.StartsWith("cf-hls") || host.StartsWith("cf-media.");
                        if (media) Interlocked.Increment(ref MediaCount);
                        Interlocked.Increment(ref Connections);
                        input.ReadTimeout = Timeout.Infinite;
                        input.Write(Ok, 0, Ok.Length);
                        var up = Forward(input, output, false, watchdog);
                        var down = Forward(output, input, media, watchdog);
                        await Task.WhenAny(up, down).ConfigureAwait(false);
                    }
                }
            }
            catch (IOException) { }
            catch (SocketException) { }
            catch (ObjectDisposedException) { }
            catch (Exception) { Interlocked.Increment(ref Errors); client.Close(); }
            finally { slots.Release(); }
        }

        public void Dispose() { stopping = true; listener.Stop(); }
    }
}
