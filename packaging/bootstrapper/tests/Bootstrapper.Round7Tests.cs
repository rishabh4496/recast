using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Net.Sockets;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using RecastBootstrapper;

internal static partial class BootstrapperTests
{
    private sealed class ThrowingHandler : HttpMessageHandler
    {
        internal Exception Error;

        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken token)
        {
            var source = new TaskCompletionSource<HttpResponseMessage>();
            source.SetException(Error);
            return source.Task;
        }
    }

    // A download that another file stopped must not be reported as a cancelled transfer.
    private static void TestSiblingFailureMessage(string dir)
    {
        var handler = new SiblingHandler();
        var changes = new Capture<DownloadProgress>();
        using (var client = new HttpClient(handler))
        using (var downloader = new DownloadCoordinator(client))
        using (var limit = new CancellationTokenSource(5000))
        {
            var items = new[] { "wait", "fail" }.Select(n => new DownloadItem(n, "https://example.invalid/" + n,
                Path.Combine(dir, n), 5, Hello));
            AssertThrows<WebException>(() => downloader.DownloadFilesAsync(items, 2, limit.Token, changes).GetAwaiter().GetResult(),
                "the original failure was lost");
        }
        var wrong = changes.Where(c => c.Name == "wait" && c.Error != null && c.Error.IndexOf("Transfer cancelled", StringComparison.Ordinal) >= 0).ToList();
        Assert(wrong.Count == 0, "sibling reported as cancelled although the user did not cancel: " + wrong.Count + " update(s)");
    }

    // A DNS or connection failure must keep its real cause in the row and log, not only the generic HttpRequestException text.
    private static void TestNetworkFailureMessage(string dir)
    {
        var handler = new ThrowingHandler {
            Error = new HttpRequestException("An error occurred while sending the request.",
                new WebException("The remote name could not be resolved: 'example.invalid'"))
        };
        var changes = new Capture<DownloadProgress>();
        using (var client = new HttpClient(handler))
        using (var downloader = new DownloadCoordinator(client))
        {
            var items = new[] { new DownloadItem("test", "https://example.invalid/test", Path.Combine(dir, "test"), 5, Hello) };
            AssertThrows<HttpRequestException>(() => downloader.DownloadFilesAsync(items, 1, CancellationToken.None, changes)
                .GetAwaiter().GetResult(), "network failure was not raised");
        }
        string last = changes.Where(c => c.State == ItemState.Failed).Select(c => c.Error).LastOrDefault() ?? "(none)";
        Assert(last.IndexOf("could not be resolved", StringComparison.OrdinalIgnoreCase) >= 0,
            "failure report lost the network cause: " + last);
    }

    // A Windows-authenticated proxy answers 407 until the client sends the signed-in user's credentials.
    private static void TestProxyCredentials(string dir)
    {
        var seen = new List<string>();
        var listener = new TcpListener(IPAddress.Loopback, 0);
        listener.Start();
        int port = ((IPEndPoint)listener.LocalEndpoint).Port;
        Thread server = new Thread(delegate()
        {
            while (true)
            {
                TcpClient peer;
                try { peer = listener.AcceptTcpClient(); }
                catch (SocketException) { return; }
                catch (ObjectDisposedException) { return; }
                using (peer)
                {
                    peer.ReceiveTimeout = 5000;
                    NetworkStream stream = peer.GetStream();
                    StringBuilder head = new StringBuilder();
                    byte[] one = new byte[1];
                    while (!head.ToString().EndsWith("\r\n\r\n", StringComparison.Ordinal) && stream.Read(one, 0, 1) == 1)
                        head.Append((char)one[0]);
                    lock (seen) seen.Add(head.ToString());
                    byte[] reply = Encoding.ASCII.GetBytes("HTTP/1.1 407 Proxy Authentication Required\r\n"
                        + "Proxy-Authenticate: NTLM\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
                    stream.Write(reply, 0, reply.Length);
                }
            }
        }) { IsBackground = true };
        server.Start();

        IWebProxy previous = WebRequest.DefaultWebProxy;
        try
        {
            WebRequest.DefaultWebProxy = new WebProxy("127.0.0.1", port);
            using (var downloader = new DownloadCoordinator())
            using (var limit = new CancellationTokenSource(15000))
            {
                var items = new[] { new DownloadItem("test", "http://example.invalid/payload", Path.Combine(dir, "payload"), 5, Hello) };
                string refusal = null;
                try { downloader.DownloadFilesAsync(items, 1, limit.Token, null).GetAwaiter().GetResult(); }
                catch (WebException error) { refusal = error.Message; }
                Assert(refusal != null && refusal.IndexOf("proxy", StringComparison.OrdinalIgnoreCase) >= 0,
                    "proxy refusal was not reported as a proxy problem: " + refusal);
            }
            bool sent;
            lock (seen) sent = seen.Any(h => h.IndexOf("Proxy-Authorization:", StringComparison.OrdinalIgnoreCase) >= 0);
            Assert(sent, "signed-in credentials were never offered to the proxy; requests seen: " + seen.Count);
        }
        finally
        {
            WebRequest.DefaultWebProxy = previous;
            listener.Stop();
        }
    }
}
