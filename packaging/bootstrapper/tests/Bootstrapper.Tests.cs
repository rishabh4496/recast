using System;
using System.Collections.Generic;
using System.IO;
using System.Diagnostics;
using System.IO.Compression;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using RecastBootstrapper;

internal static partial class BootstrapperTests
{
    private static int passed;
    private static int failed;

    [STAThread]
    private static int Main(string[] args)
    {
        OnlineInstallEngine.LogDirectory = Path.Combine(Path.GetTempPath(), "recast-setup-test-logs");
        if (args.Length > 1 && args[0] == "/VERYSILENT")
        {
            File.WriteAllText(args.Single(a => a.StartsWith("/LOG=")).Substring(5), "Could not copy test payload.");
            return 8;
        }
        if (args.Length == 1 && args[0] == "--pipes")
        {
            for (int n = 0; n < 5000; n++)
            {
                Console.Out.WriteLine("   stdout " + n + new string('a', 80));
                Console.Error.WriteLine("   stderr " + n + new string('b', 80));
            }
            Console.Error.WriteLine("final error");
            return 13;
        }
        if (args.Length == 1 && args[0] == "--inherited-pipe")
        {
            using (Process.Start(new ProcessStartInfo(typeof(BootstrapperTests).Assembly.Location, "--hold-pipe")
                { UseShellExecute = false, CreateNoWindow = true })) return 0;
        }
        if (args.Length == 1 && args[0] == "--hold-pipe") { Thread.Sleep(2000); return 0; }
        if (args.Length == 1 && args[0] == "--sleep") { Thread.Sleep(30000); return 0; }
        if (args.Length != 1)
        {
            Console.Error.WriteLine("Pass the repository root as the only argument.");
            return 2;
        }

        Run("inherited output pipes cannot hang a completed process", TestInheritedPipe);
        Run("runtime manifest parses pinned public third-party sources", delegate { TestRuntimeManifest(args[0]); });
        Run("runtime manifest rejects untrusted hosts and unsafe package args", TestRuntimeManifestSecurity);
        Run("safe zip extractor extracts nested binaries and rejects traversal", TestSafeZipExtractor);
        Run("recommended and custom model picks deduplicate shared files", delegate { TestModelSelection(args[0]); });
        Run("model paths cannot escape the selected directory", TestModelPathSafety);
        Run("SHA-256 validation checks both file size and content", TestIntegrity);
        Run("downloads obey concurrency limit, verify SHA-256, and skip verified files", TestParallelDownloads);
        Run("download redirects stay on HTTPS", () => WithFolder(TestDownloadRedirects));
        Run("process argument quoting handles spaces and embedded quotes", TestArgumentQuoting);

        Run("short bodies resume by byte range and verified files are reused", () => WithFolder(TestResume));
        Run("ignored or invalid ranges restart safely", () => WithFolder(TestRangeRecovery));
        Run("failed verification preserves destination and discards corrupt parts", () => WithFolder(TestDownloadFailure));
        Run("cancel a stalled stream and resume its prefix", () => WithFolder(TestCancelledTransfer));
        Run("disk budgets combine drives and reject unsafe staging", () => WithFolder(TestSpaceAndStaging));
        Run("reruns repair incomplete Python and reuse verified derived models", () => WithFolder(TestRerun));
        Run("process drains both pipes concurrently and keeps error tail", TestPipes);
        Run("process timeout and cancellation stop children", TestProcessCancellation);
        Run("progress snapshots, runtime output, ETA, stages and logs", () => TestProgress(args[0]));
        Run("stalled response times out and resumes with a range", () => WithFolder(TestStall));
        Run("one failure interrupts the other downloads", () => WithFolder(TestSiblings));
        Run("only owned staging with literal shell characters is cleaned", () => WithFolder(TestCleanup));
        Run("retry replacing files briefly held by a scanner", () => WithFolder(TestPromotion));
        Run("Inno arguments, error log, path checks and free space", () => WithFolder(TestSetup));
        Run("Python environment isolation, health cancellation and manifest pins", () => TestEnvironment(args[0]));
        Run("TensorRT skips valid installs, swaps safely and keeps the engine cache", () => WithFolder(TestTensorRt));
        Run("cached runtime stages advance without inventing bandwidth", TestCachedProgress);
        Run("concurrent logs and stage transitions are serialized", TestConcurrentReporting);
        Run("model disk needs include derived outputs and credit partial files", () => WithFolder(TestModelSpace));
        Run("normalized Inno paths retain drive roots", () => WithFolder(TestFolders));
        Run("failed download never installs or registers the app", () => WithFolder(TestDeferredAppInstall));
#if UI_TESTS
        Run("saved model paths, legacy locations and disk estimates", () => WithFolder(TestUiPreflight));
        Run("staging junction cannot claim an unrelated directory", TestStagingJunction);
        Run("welcome summary and terminal headings across repaint batches", () => WithFolder(TestWindow));
        Run("round7: sibling stopped by another failure is not reported as cancelled", () => WithFolder(TestSiblingFailureMessage));
        Run("round7: network failure keeps its real cause", () => WithFolder(TestNetworkFailureMessage));
        Run("round7: Windows-authenticated proxy receives the signed-in credentials", () => WithFolder(TestProxyCredentials));
        Run("round8: finish screen reports temporary files that were kept", () => WithFolder(TestFinishedSummaryReportsKeptFiles));
        Run("update: waits for the running app and never kills it", () => WithFolder(TestCloseRunningApp));
#endif
        Console.WriteLine("{0} passed; {1} failed", passed, failed);
        return failed == 0 ? 0 : 1;
    }

    private static void Run(string name, Action test)
    {
        try
        {
            test();
            passed++;
            Console.WriteLine("PASS " + name);
        }
        catch (Exception error)
        {
            failed++;
            Console.WriteLine("FAIL " + name + ": " + error.GetBaseException().Message);
        }
    }

    private static void Assert(bool condition, string message)
    {
        if (!condition) throw new InvalidOperationException(message);
    }

    private static void AssertThrows<T>(Action action, string message) where T : Exception
    {
        try { action(); }
        catch (T) { return; }
        throw new InvalidOperationException(message);
    }

    private static void TestRuntimeManifest(string root)
    {
        string path = Path.Combine(root, "packaging", "bootstrapper", "runtime-assets.json");
        RuntimeManifest manifest = RuntimeCatalog.Parse(File.ReadAllText(path, Encoding.UTF8));
        Assert(manifest.PythonVersion == "3.12", "runtime manifest should target Python 3.12");
        Assert(manifest.TorchIndexUrl == "https://download.pytorch.org/whl/cu126", "PyTorch CUDA 12.6 index should be pinned");
        Assert(manifest.PypiIndexUrl == "https://pypi.org/simple", "PyPI index should be pinned");
        Assert(manifest.Uv.ExtractFiles.Contains("uv.exe"), "uv archive should extract uv.exe");
        Assert(manifest.Ffmpeg.ExtractFiles.Contains("ffmpeg.exe") && manifest.Ffmpeg.ExtractFiles.Contains("ffprobe.exe"),
            "FFmpeg archive should extract both ffmpeg.exe and ffprobe.exe");
        Assert(manifest.TorchPackages.Any(p => p.StartsWith("torch==2.13.0+cu126", StringComparison.Ordinal)),
            "torch==2.13.0+cu126 CUDA wheel should be pinned");
        Assert(manifest.TensorrtPackages.Any(p => p.StartsWith("tensorrt-rtx-cu12-libs==", StringComparison.Ordinal)),
            "TensorRT RTX libraries should be pinned");
    }

    private static void TestRuntimeManifestSecurity()
    {
        string badHost = "{\"schemaVersion\":1,\"pythonVersion\":\"3.12\","
            + "\"torchIndexUrl\":\"https://evil.example/whl/cu126\",\"pypiIndexUrl\":\"https://pypi.org/simple\","
            + "\"estimatedRuntimeBytes\":100,"
            + "\"uv\":{\"name\":\"uv.zip\",\"url\":\"https://github.com/astral-sh/uv/releases/download/0.1/uv.zip\",\"bytes\":10,\"sha256\":\"" + new string('a', 64) + "\",\"extractFiles\":[\"uv.exe\"]},"
            + "\"ffmpeg\":{\"name\":\"ff.zip\",\"url\":\"https://github.com/GyanD/codexffmpeg/releases/download/1/ff.zip\",\"bytes\":10,\"sha256\":\"" + new string('b', 64) + "\",\"extractFiles\":[\"ffmpeg.exe\"]},"
            + "\"torchPackages\":[\"torch==2.13.0\"],\"insightfaceWheel\":\"app/vendor/x.whl\","
            + "\"engineRequirements\":\"app/requirements-engine.txt\",\"serverRequirements\":\"server/requirements.txt\","
            + "\"tensorrtPackages\":[\"onnxconverter-common==1.16.0\"]}";
        AssertThrows<InvalidDataException>(delegate { RuntimeCatalog.Parse(badHost); },
            "untrusted PyTorch index host should be rejected");

        string badPkg = badHost
            .Replace("https://evil.example/whl/cu126", "https://download.pytorch.org/whl/cu126")
            .Replace("torch==2.13.0", "--extra-index-url");
        AssertThrows<InvalidDataException>(delegate { RuntimeCatalog.Parse(badPkg); },
            "leading dash package specifier should be rejected");
    }

    private static void TestSafeZipExtractor()
    {
        string root = Path.Combine(Path.GetTempPath(), "recast-zip-test-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(root);
        try
        {
            string goodZip = Path.Combine(root, "good.zip");
            using (ZipArchive archive = ZipFile.Open(goodZip, ZipArchiveMode.Create))
            {
                WriteZipEntry(archive, "ffmpeg-9.1/bin/ffmpeg.exe", "fake-ffmpeg");
                WriteZipEntry(archive, "ffmpeg-9.1/bin/ffprobe.exe", "fake-ffprobe");
                WriteZipEntry(archive, "ffmpeg-9.1/README.txt", "ignored");
            }
            string outDir = Path.Combine(root, "out");
            Dictionary<string, string> extracted = SafeZipExtractor.ExtractLeafFiles(
                goodZip, outDir, new string[] { "ffmpeg.exe", "ffprobe.exe" });
            Assert(extracted.Count == 2, "both requested binaries should be extracted");
            Assert(File.ReadAllText(extracted["ffmpeg.exe"]) == "fake-ffmpeg", "ffmpeg.exe contents should match");
            Assert(File.ReadAllText(extracted["ffprobe.exe"]) == "fake-ffprobe", "ffprobe.exe contents should match");
            Assert(!File.Exists(Path.Combine(outDir, "README.txt")), "unrequested files should not be extracted");

            string badZip = Path.Combine(root, "bad.zip");
            using (ZipArchive archive = ZipFile.Open(badZip, ZipArchiveMode.Create))
            {
                WriteZipEntry(archive, "../evil.exe", "nope");
            }
            AssertThrows<InvalidDataException>(delegate
            {
                SafeZipExtractor.ExtractLeafFiles(badZip, outDir, new string[] { "evil.exe" });
            }, "zip traversal entry should be rejected");

            AssertThrows<InvalidDataException>(delegate
            {
                SafeZipExtractor.ExtractLeafFiles(goodZip, outDir, new string[] { "missing.exe" });
            }, "missing requested file should be rejected");
        }
        finally { Directory.Delete(root, true); }
    }

    private static void WriteZipEntry(ZipArchive archive, string entryName, string content)
    {
        ZipArchiveEntry entry = archive.CreateEntry(entryName);
        using (StreamWriter writer = new StreamWriter(entry.Open(), new UTF8Encoding(false)))
            writer.Write(content);
    }

    private static void TestModelSelection(string root)
    {
        string path = Path.Combine(root, "packaging", "bootstrapper", "model-assets.json");
        ModelSelection models = ModelCatalog.Parse(File.ReadAllText(path, Encoding.UTF8));
        Assert(models.Recommended.Count == 11, "recommended list should include default and lazy video assets");
        Assert(models.RecommendedFiles.Contains("transnetv2.onnx"), "recommended should include offline shot detection");
        Assert(models.PostInstall.Count == 6, "post-install checks should cover extracted buffalo files and HyperSwap Zero");
        Assert(models.PostInstall.Any(asset => asset.Path == "hyperswap_zero_256.onnx"),
            "the generated HyperSwap model should have a pinned post-install checksum");
        Assert(models.PostInstall.Any(asset => asset.Path.EndsWith("genderage.onnx", StringComparison.Ordinal)),
            "all five extracted buffalo files should be checked");
        Assert(models.Select(new string[] { "swappers/inswapper", "masks/clip" }).Count
            == models.Recommended.Count + 3, "custom selection should add InSwapper and both CLIP files");
        Assert(models.Select(new string[] { "swappers/hyperswap" }).Count == models.Recommended.Count,
            "HyperSwap 1a is already present as the HyperSwap Zero build input");
        AssertThrows<InvalidDataException>(delegate { models.Select(new string[] { "../outside" }); },
            "unknown model choices should be rejected");
    }

    private static void TestModelPathSafety()
    {
        string root = Path.Combine(Path.GetTempPath(), "Recast model root");
        string resolved = PathPolicy.ResolveUnder(root, "CLIP/ViT-B-16.pt");
        Assert(resolved == Path.Combine(root, "CLIP", "ViT-B-16.pt"), "nested model path should remain under root");
        AssertThrows<InvalidDataException>(delegate { PathPolicy.ResolveUnder(root, "../outside.onnx"); },
            "parent traversal should be rejected");
        AssertThrows<InvalidDataException>(delegate { PathPolicy.ResolveUnder(root, "C:/outside.onnx"); },
            "drive-qualified paths should be rejected");
    }

    private static void TestIntegrity()
    {
        string folder = Path.Combine(Path.GetTempPath(), "recast-bootstrapper-integrity-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(folder);
        try
        {
            string file = Path.Combine(folder, "payload.bin");
            File.WriteAllText(file, "hello", new UTF8Encoding(false));
            Assert(Integrity.IsValidFile(file, 5, "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"),
                "matching content and size should pass");
            Assert(!Integrity.IsValidFile(file, 6, "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"),
                "wrong size should fail");
            Assert(!Integrity.IsValidFile(file, 5, new string('0', 64)), "wrong hash should fail");
        }
        finally { Directory.Delete(folder, true); }
    }

    private static void TestParallelDownloads()
    {
        byte[] payload = Encoding.UTF8.GetBytes("small bootstrapper test payload");
        string hash;
        using (SHA256 sha = SHA256.Create())
            hash = BitConverter.ToString(sha.ComputeHash(payload)).Replace("-", "").ToLowerInvariant();

        TcpListener probe = new TcpListener(IPAddress.Loopback, 0);
        probe.Start();
        int port = ((IPEndPoint)probe.LocalEndpoint).Port;
        probe.Stop();

        HttpListener server = new HttpListener();
        server.Prefixes.Add("http://127.0.0.1:" + port + "/");
        server.Start();
        int active = 0;
        int maximum = 0;
        int requests = 0;
        bool stop = false;
        Task serverTask = Task.Run(delegate
        {
            while (!stop)
            {
                HttpListenerContext context;
                try { context = server.GetContext(); }
                catch (HttpListenerException) { break; }
                Task.Run(delegate
                {
                    Interlocked.Increment(ref requests);
                    int now = Interlocked.Increment(ref active);
                    int old;
                    do { old = maximum; if (now <= old) break; }
                    while (Interlocked.CompareExchange(ref maximum, now, old) != old);
                    Thread.Sleep(120);
                    context.Response.ContentLength64 = payload.Length;
                    context.Response.OutputStream.Write(payload, 0, payload.Length);
                    context.Response.Close();
                    Interlocked.Decrement(ref active);
                });
            }
        });

        string folder = Path.Combine(Path.GetTempPath(), "recast-bootstrapper-download-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(folder);
        try
        {
            List<DownloadItem> items = new List<DownloadItem>();
            for (int i = 0; i < 6; i++)
                items.Add(new DownloadItem("asset-" + i, "http://127.0.0.1:" + port + "/asset-" + i,
                    Path.Combine(folder, "asset-" + i), payload.Length, hash));
            using (DownloadCoordinator coordinator = new DownloadCoordinator())
            {
                coordinator.DownloadFilesAsync(items, 4, CancellationToken.None, null).GetAwaiter().GetResult();
                Assert(maximum <= 4, "no more than four network transfers should overlap");
                Assert(maximum == 4, "four independent files should download concurrently");
                Assert(requests == 6, "first run should fetch all 6 items");
                foreach (DownloadItem item in items)
                    Assert(Integrity.IsValidFile(item.Destination, payload.Length, hash), "download should be verified before commit");

                // Second run should skip all already-verified files with zero network requests
                coordinator.DownloadFilesAsync(items, 4, CancellationToken.None, null).GetAwaiter().GetResult();
                Assert(requests == 6, "verified files should be skipped on retry");
            }
        }
        finally
        {
            stop = true;
            server.Stop();
            server.Close();
            try { serverTask.Wait(1000); } catch { }
            if (Directory.Exists(folder)) Directory.Delete(folder, true);
        }
    }

    private static void TestDownloadRedirects(string dir)
    {
        string githubPath = Path.Combine(dir, "github-model");
        var github = new ScriptedHandler();
        github.Reply = delegate(HttpRequestMessage request)
        {
            if (github.Requests == 1)
            {
                Assert(request.RequestUri.Host == "github.com", "first request should use the manifest host");
                var redirect = new HttpResponseMessage((HttpStatusCode)302);
                redirect.Headers.Location = new Uri("https://release-assets.githubusercontent.com/recast/model");
                return redirect;
            }
            Assert(request.RequestUri.Host == "release-assets.githubusercontent.com", "GitHub asset redirect was not followed");
            return Body("hello");
        };
        Fetch(githubPath, github, null, CancellationToken.None, "https://github.com/recast/model");
        Assert(github.Requests == 2 && File.ReadAllText(githubPath) == "hello", "verified GitHub redirect failed");

        string huggingfacePath = Path.Combine(dir, "huggingface-model");
        var huggingface = new ScriptedHandler();
        huggingface.Reply = delegate(HttpRequestMessage request)
        {
            if (huggingface.Requests == 1)
            {
                var redirect = new HttpResponseMessage((HttpStatusCode)307);
                redirect.Headers.Location = new Uri("https://huggingface.co/recast/model?download=true");
                return redirect;
            }
            if (huggingface.Requests == 2)
            {
                Assert(request.RequestUri.Host == "huggingface.co", "Hugging Face intermediate redirect was not followed");
                var redirect = new HttpResponseMessage((HttpStatusCode)302);
                redirect.Headers.Location = new Uri("https://us.aws.cdn.hf.co/recast/model?signature=test");
                return redirect;
            }
            Assert(request.RequestUri.Host == "us.aws.cdn.hf.co", "Hugging Face CDN redirect was not followed");
            return Body("hello");
        };
        Fetch(huggingfacePath, huggingface, null, CancellationToken.None, "https://huggingface.co/recast/model");
        Assert(huggingface.Requests == 3 && File.ReadAllText(huggingfacePath) == "hello", "verified Hugging Face redirect chain failed");

        foreach (string destination in new[] {
            "http://release-assets.githubusercontent.com/recast/model",
            "https://user@release-assets.githubusercontent.com/recast/model"
        })
        {
            var blocked = new ScriptedHandler();
            blocked.Reply = request => {
                var redirect = new HttpResponseMessage((HttpStatusCode)302);
                redirect.Headers.Location = new Uri(destination);
                return redirect;
            };
            string blockedPath = Path.Combine(dir, "blocked-" + blocked.GetHashCode());
            AssertThrows<WebException>(() => Fetch(blockedPath, blocked, null, CancellationToken.None,
                "https://github.com/recast/model"), "unsafe redirect destination was accepted: " + destination);
            Assert(blocked.Requests == 1 && !File.Exists(blockedPath), "unsafe redirect sent another request or wrote a file");
        }
    }

    private static void TestCloseRunningApp(string dir)
    {
        Assert(OnlineInstallEngine.CloseRunningApp(dir, TimeSpan.Zero, CancellationToken.None), "nothing runs from an empty folder");
        string python = Path.Combine(dir, "python.exe");
        File.Copy(typeof(BootstrapperTests).Assembly.Location, python);
        using (var server = System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(python, "--sleep") { UseShellExecute = false, CreateNoWindow = true }))
        {
            try
            {
                Assert(!OnlineInstallEngine.CloseRunningApp(dir, TimeSpan.FromMilliseconds(600), CancellationToken.None), "a server still runs");
                Assert(!server.HasExited, "setup must not kill the server");
            }
            finally { server.Kill(); server.WaitForExit(5000); }
        }
        Assert(OnlineInstallEngine.CloseRunningApp(dir, TimeSpan.FromSeconds(5), CancellationToken.None), "the server left");
    }

    private static void WithFolder(Action<string> test)
    {
        string path = Path.Combine(Path.GetTempPath(), "recast-engine-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(path);
        try { test(path); }
        finally { Directory.Delete(path, true); }
    }

    private sealed class Capture<T> : List<T>, IProgress<T>
    {
        public void Report(T item) { lock (this) Add(item); }
    }

    private sealed class ScriptedHandler : HttpMessageHandler
    {
        internal Func<HttpRequestMessage, HttpResponseMessage> Reply;
        internal int Requests;

        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken token)
        {
            Requests++;
            return Task.FromResult(Reply(request));
        }
    }

    private static HttpResponseMessage Body(string text, int? offset = null)
    {
        var result = new HttpResponseMessage(offset.HasValue ? HttpStatusCode.PartialContent : HttpStatusCode.OK) {
            Content = new ByteArrayContent(Encoding.ASCII.GetBytes(text))
        };
        if (offset.HasValue) result.Content.Headers.ContentRange = new ContentRangeHeaderValue(offset.Value, 4, 5);
        return result;
    }

    private const string Hello = "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824";

    private static void Fetch(string path, ScriptedHandler handler, IProgress<DownloadProgress> changes = null,
                              CancellationToken token = default(CancellationToken), string url = "https://example.invalid/test")
    {
        using (var client = new HttpClient(handler, false))
        using (var coordinator = new DownloadCoordinator(client))
            coordinator.DownloadFilesAsync(new[] { new DownloadItem("test", url, path, 5, Hello) },
                1, token, changes).GetAwaiter().GetResult();
    }

    private static void TestResume(string dir)
    {
        string path = Path.Combine(dir, "model");
        var changes = new Capture<DownloadProgress>();
        var handler = new ScriptedHandler();
        handler.Reply = delegate(HttpRequestMessage request)
        {
            if (handler.Requests == 1) return Body("he");
            Assert(request.Headers.Range.Ranges.Single().From == 2, "retry must request remaining bytes");
            return Body("llo", 2);
        };
        Fetch(path, handler, changes);
        Assert(handler.Requests == 2 && File.ReadAllText(path) == "hello", "truncated download should resume");
        Assert(changes.Any(c => c.Retry != null) && changes.Any(c => c.State == ItemState.Verifying)
            && changes.Last().State == ItemState.Done, "retry and verification should be visible");
        Assert(!File.Exists(path + ".part"), "successful verification should promote the part");
        changes.Clear();
        Fetch(path, handler, changes);
        Assert(handler.Requests == 2 && changes.Last().State == ItemState.Skipped
            && changes.All(c => c.BytesPerSecond == 0), "a cache hit must not appear as network activity");

        File.Move(path, path + ".part");
        Fetch(path, handler);
        Assert(handler.Requests == 2 && File.Exists(path), "a full verified partial should need no server");
    }

    private static void TestRangeRecovery(string dir)
    {
        string path = Path.Combine(dir, "model");
        var handler = new ScriptedHandler();
        File.WriteAllText(path + ".part", "he");
        handler.Reply = delegate(HttpRequestMessage request)
        {
            if (handler.Requests == 1) return Body("llo", 1);
            Assert(request.Headers.Range == null, "bad range requires a full request");
            return Body("hello");
        };
        Fetch(path, handler);
        Assert(handler.Requests == 2 && File.ReadAllText(path) == "hello", "bad Content-Range was appended");
        File.Delete(path);
        File.WriteAllText(path + ".part", "bad");
        handler.Reply = request => Body("hello");
        Fetch(path, handler);
        Assert(handler.Requests == 3 && File.ReadAllText(path) == "hello", "200 response to Range must replace prefix");
    }

    private static void TestDownloadFailure(string dir)
    {
        string path = Path.Combine(dir, "model");
        File.WriteAllText(path, "prior");
        File.WriteAllText(path + ".part", "oversized part");
        var handler = new ScriptedHandler();
        handler.Reply = request => Body("wrong");
        var changes = new Capture<DownloadProgress>();
        AssertThrows<InvalidDataException>(() => Fetch(path, handler, changes), "corrupt payload should fail");
        Assert(handler.Requests == 3 && File.ReadAllText(path) == "prior" && !File.Exists(path + ".part"),
            "bounded retries must keep the old destination and discard bad bytes");
        Assert(changes.Last().State == ItemState.Failed && changes.Last().Error.Contains("SHA-256"), "missing failure reason");
        handler.Reply = request => new HttpResponseMessage(HttpStatusCode.NotFound);
        AssertThrows<WebException>(() => Fetch(path, handler), "404 should fail");
        Assert(handler.Requests == 4, "permanent HTTP error should not retry");
        handler.Reply = request => Body("hello");
        Fetch(path, handler);
        Assert(File.ReadAllText(path) == "hello", "rerun should repair broken destination");
    }

    private sealed class BlockingStream : MemoryStream
    {
        public override Task<int> ReadAsync(byte[] buffer, int offset, int count, CancellationToken token)
        {
            if (Position == 0) return base.ReadAsync(buffer, offset, 2, token);
            // Older Framework response streams can ignore the token. Only disposing
            // the response interrupts this read.
            return stalled.Task;
        }
        private readonly TaskCompletionSource<int> stalled = new TaskCompletionSource<int>();
        protected override void Dispose(bool disposing)
        {
            stalled.TrySetCanceled();
            base.Dispose(disposing);
        }
        internal BlockingStream() : base(Encoding.ASCII.GetBytes("hello")) { }
    }

    private static void TestCancelledTransfer(string dir)
    {
        string path = Path.Combine(dir, "payload");
        var handler = new ScriptedHandler();
        var changes = new Capture<DownloadProgress>();
        handler.Reply = request => new HttpResponseMessage(HttpStatusCode.OK) { Content = new StreamContent(new BlockingStream()) };
        using (var cancellation = new CancellationTokenSource(900))
            AssertThrows<OperationCanceledException>(() => Fetch(path, handler, changes, cancellation.Token),
                "cancellation should interrupt a stalled response");
        Assert(!File.Exists(path) && File.ReadAllText(path + ".part") == "he", "cancelled file should keep only its prefix");
        Assert(changes.Any(c => c.BytesPerSecond > 0 && c.Received == 2) && changes.Count <= 5, "live speed and throttling");
        handler.Reply = request => Body("llo", 2);
        Fetch(path, handler);
        Assert(handler.Requests == 2 && File.ReadAllText(path) == "hello", "resume after cancellation failed");
        using (var cancelled = new CancellationTokenSource())
        {
            cancelled.Cancel();
            AssertThrows<OperationCanceledException>(() => Integrity.IsValidFile(path, 5, Hello, cancelled.Token),
                "integrity check should respect cancellation");
        }
    }

    private static void TestSpaceAndStaging(string dir)
    {
        string app = Path.Combine(dir, "app");
        string models = Path.Combine(dir, "models");
        long minimum = OnlineInstallEngine.MinimumAppFreeBytes + OnlineInstallEngine.MinimumTempFreeBytes;
        AssertThrows<IOException>(() => OnlineInstallEngine.CheckVolumes(app, dir, models, 100, drive => minimum),
            "combined requirements must be checked on a shared volume");
        int checks = 0;
        OnlineInstallEngine.CheckVolumes(app, dir, models, 100, delegate { checks++; return minimum + 100 + 64L * 1024 * 1024; });
        Assert(checks == 1, "drive should be counted once");
        string part = Path.Combine(dir, "model");
        File.WriteAllText(part + ".part", "he");
        Assert(OnlineInstallEngine.MissingBytes(part, 5) == 3 && OnlineInstallEngine.MissingBytes(part, 1) == 1,
            "space calculation should credit only usable prefixes");
        string staging = OnlineInstallEngine.ValidateFolders(app, dir, models, "1");
        Directory.CreateDirectory(staging);
        File.WriteAllText(Path.Combine(staging, "mine"), "keep");
        AssertThrows<IOException>(() => OnlineInstallEngine.ValidateFolders(app, dir, models, "1"), "unowned staging accepted");
        AssertThrows<IOException>(() => OnlineInstallEngine.ValidateFolders(Path.Combine(staging, "app"), dir, models, "1"),
            "app under temporary cleanup root accepted");
        AssertThrows<InvalidDataException>(() => OnlineInstallEngine.ValidateFolders(app, dir, models, "../x"), "unsafe version accepted");
    }

    private static void TestRerun(string dir)
    {
        string source = Path.Combine(dir, "source");
        string dest = Path.Combine(dir, "python");
        Directory.CreateDirectory(source);
        Directory.CreateDirectory(dest + ".installing");
        File.WriteAllText(Path.Combine(dest + ".installing", "broken"), "x");
        File.WriteAllText(Path.Combine(source, "python.exe"), "ready");
        OnlineInstallEngine.InstallPythonTree(source, dest, CancellationToken.None);
        Assert(!File.Exists(Path.Combine(dest, "broken")) && File.ReadAllText(Path.Combine(dest, "python.exe")) == "ready",
            "stale intermediate Python should be replaced");
        AssertThrows<DirectoryNotFoundException>(() => OnlineInstallEngine.InstallPythonTree(
            Path.Combine(dir, "missing"), dest, CancellationToken.None), "broken copy should fail");
        Assert(File.ReadAllText(Path.Combine(dest, "python.exe")) == "ready", "failed copy removed the current Python");

        Directory.Move(dest, dest + ".previous");
        OnlineInstallEngine.InstallPythonTree(source, dest, CancellationToken.None);
        Assert(File.ReadAllText(Path.Combine(dest, "python.exe")) == "ready" && !Directory.Exists(dest + ".previous"),
            "interrupted Python swap should recover backup");

        var catalog = new ModelSelection { PostInstall = new List<ModelAsset> {
            new ModelAsset { Path = "buffalo_l/test", Bytes = 5, Sha256 = Hello },
            new ModelAsset { Path = "hyperswap_zero_256.onnx", Bytes = 5, Sha256 = Hello }
        } };
        Directory.CreateDirectory(Path.Combine(dir, "buffalo_l"));
        foreach (ModelAsset asset in catalog.PostInstall) File.WriteAllText(Path.Combine(dir, asset.Path), "hello");
        var engine = new OnlineInstallEngine(new RuntimeManifest(), catalog, () => null);
        Assert(engine.PreparedInputs(dir, CancellationToken.None).Count == 3, "valid derived models must skip consumed inputs");
        File.WriteAllText(Path.Combine(dir, "buffalo_l", "test"), "wrong");
        Assert(!engine.PreparedInputs(dir, CancellationToken.None).Contains("buffalo_l.zip"), "corrupt Buffalo should be restored");
    }


    private static ProcessRunResult Child(string mode, Action<string> line, CancellationToken token, int timeout)
    {
        return ProcessRunner.RunAsync(typeof(BootstrapperTests).Assembly.Location, new[] { mode }, Path.GetTempPath(),
            null, null, line, token, timeout).GetAwaiter().GetResult();
    }

    private static void TestPipes()
    {
        int count = 0;
        ProcessRunResult result = Child("--pipes", line => count++, CancellationToken.None, 15000);
        Assert(count == 10001 && result.ExitCode == 13, "missing process lines or exit code");
        Assert(result.StandardError.Length <= 128 * 1024 && result.StandardError.Contains("final error")
            && result.StandardOutput.Contains("stdout 4999"), "expected a bounded tail of each pipe");
        AssertThrows<IOException>(() => Child("--pipes", line => { throw new Exception("observer"); },
            CancellationToken.None, 15000), "a failing callback should not deadlock the child");
    }

    private static void TestInheritedPipe()
    {
        Stopwatch watch = Stopwatch.StartNew();
        AssertThrows<TimeoutException>(() => Child("--inherited-pipe", null, CancellationToken.None, 500),
            "a child still held its parent's pipes");
        Assert(watch.ElapsedMilliseconds < 1800, "post-exit drain was unbounded");
    }

    private static void TestProcessCancellation()
    {
        AssertThrows<TimeoutException>(() => Child("--sleep", null, CancellationToken.None, 250), "timeout ignored");
        using (var stop = new CancellationTokenSource(250))
            AssertThrows<OperationCanceledException>(() => Child("--sleep", null, stop.Token, 10000), "cancellation ignored");
    }

    private static void TestProgress(string root)
    {
        string folder = Path.Combine(root, "packaging", "bootstrapper");
        RuntimeManifest runtime = RuntimeCatalog.Parse(File.ReadAllText(Path.Combine(folder, "runtime-assets.json")));
        ModelSelection catalog = ModelCatalog.Parse(File.ReadAllText(Path.Combine(folder, "model-assets.json")));
        var engine = new OnlineInstallEngine(runtime, catalog, () => null);
        var plan = engine.PlanItems(new InstallOptions { OptionalModelKeys = new[] { "masks/clip", "swappers/hyperswap" } });
        Assert(plan.All(i => i.State == ItemState.Queued) && plan.Count(i => i.Kind == "tool") == 2
            && plan.Count(i => i.Kind == "model") == 13 && plan.Any(i => i.DisplayName == "PyTorch")
            && plan.Select(i => i.Id).Distinct().Count() == plan.Count, "unexpected queued items");
        Assert(String.Join(",", OnlineInstallEngine.Stages.Select(s => s.Id)) ==
            "downloads,extract,python,pytorch,libraries,tensorrt,app,verify,cleanup", "stage order changed");
        var sink = new Capture<SetupStatus>();
        var log = new StringWriter();
        var session = new InstallProgress(plan, runtime.EstimatedRuntimeBytes, sink, log);
        session.Begin("downloads", "Fetching");
        foreach (ItemProgress item in plan.Where(i => i.Kind == "model" || i.Kind == "tool"))
        {
            session.Report(new DownloadProgress { Name = item.Id, Received = item.TotalBytes / 2,
                BytesPerSecond = 1000000, State = ItemState.Downloading });
            Assert(sink.Last().EtaSeconds > 0 && sink.Last().BytesPerSecond == 1000000, "missing ETA");
            session.Report(new DownloadProgress { Name = item.Id, Received = 0, State = ItemState.Downloading });
            session.Report(new DownloadProgress { Name = item.Id, Received = item.TotalBytes, State = ItemState.Done });
        }
        Assert(sink[1].Item.State == ItemState.Downloading && sink[1].Item.ReceivedBytes > 0, "snapshot changed later");
        Assert(sink.Last().StagePercent == 100 && sink.Last().BytesPerSecond == 0 && sink.Last().EtaSeconds == -1,
            "idle speed or download totals are wrong");
        session.Begin("extract", "Extract");
        session.Begin("python", "Python");
        session.FinishPackages(null);
        session.Begin("pytorch", "PyTorch");
        session.ReadTraffic = () => 1048576;
        session.UvLine("Downloading torch (2.4GiB)");
        Assert(sink.Last().Item.DisplayName == "PyTorch" && sink.Last().StagePercent == -1, "missing runtime item");
        Assert(sink.Last().Item.TotalBytes > 2000000000 && sink.Last().Item.ReceivedBytes == 0,
            "only the size estimate is known while uv downloads");
        Thread.Sleep(250);
        session.SampleTraffic();
        Assert(sink.Last().BytesPerSecond > 0 && sink.Last().EtaSeconds == -1
            && sink.Last().Message.Contains("PC network speed"), "missing adapter speed or wrong attribution");
        session.UvLine(" Downloaded torch");
        Assert(sink.Last().Item.State == ItemState.Verifying && sink.Last().Item.ReceivedBytes > 2000000000,
            "uv size or verify transition lost");
        session.FinishPackages(null);
        session.Begin("libraries", "Libraries");
        session.UvLine("Downloading package_unknown");
        Assert(sink.Last().Item.TotalBytes == 0 && sink.Last().Item.Kind == "runtime", "unknown sizes must be indeterminate");
        session.FinishPackages("failed");
        Assert(sink.Last().Item.Error == "failed" && sink.Last().Item.State == ItemState.Failed, "runtime error lost");
        session.Begin("tensorrt", "TensorRT");
        session.Begin("app", "Recast app");
        session.Begin("verify", "Verify");
        session.Line("verified output");
        session.Begin("cleanup", "Clean");
        session.Finish("Ready");
        Assert(sink.Last().Percent == 100 && sink.Take(sink.Count - 1).All(s => s.Percent < 100), "premature 100%");
        Assert(sink.Zip(sink.Skip(1), (a,b) => a.Percent <= b.Percent).All(value => value), "progress regressed");
        Assert(sink.Where(s => s.LogLine != null).All(s => log.ToString().Contains(s.LogLine))
            && log.ToString().Contains(" Downloaded torch") && log.ToString().Contains("verified output"), "lost raw log lines");

        var rate = new TransferRate(0);
        rate.Sample(1000, 1);
        rate.Sample(100, 2);
        Assert(rate.Value > 100 && rate.Value < 1000, "speed should be smoothed");
        rate.Sample(0, 5);
        Assert(rate.Value == 0, "idle rate should drop to zero");
    }

    private static void TestStall(string dir)
    {
        var handler = new ScriptedHandler();
        handler.Reply = request => handler.Requests == 1
            ? new HttpResponseMessage(HttpStatusCode.OK) { Content = new StreamContent(new BlockingStream()) }
            : Body("llo", 2);
        string file = Path.Combine(dir, "model");
        using (var client = new HttpClient(handler))
        using (var downloader = new DownloadCoordinator(client) { IdleTimeoutMs = 250 })
        using (var timeout = new CancellationTokenSource(5000))
            downloader.DownloadFilesAsync(new[] { new DownloadItem("test", "https://example.invalid", file, 5, Hello) },
                1, timeout.Token, null).GetAwaiter().GetResult();
        Assert(handler.Requests == 2 && File.ReadAllText(file) == "hello", "stalled transfer did not resume");
    }

    private sealed class SiblingHandler : HttpMessageHandler
    {
        internal readonly TaskCompletionSource<bool> Waiting = new TaskCompletionSource<bool>();
        internal bool Cancelled;

        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken token)
        {
            if (request.RequestUri.AbsolutePath == "/wait")
            {
                Waiting.TrySetResult(true);
                try { await Task.Delay(Timeout.Infinite, token); }
                catch (OperationCanceledException) { Cancelled = true; throw; }
            }
            await Waiting.Task;
            return new HttpResponseMessage(HttpStatusCode.Forbidden);
        }
    }

    private static void TestSiblings(string dir)
    {
        var handler = new SiblingHandler();
        using (var client = new HttpClient(handler))
        using (var downloader = new DownloadCoordinator(client))
        using (var limit = new CancellationTokenSource(5000))
        {
            var items = new[] { "wait", "fail" }.Select(n => new DownloadItem(n, "https://example.invalid/" + n,
                Path.Combine(dir, n), 5, Hello));
            AssertThrows<WebException>(() => downloader.DownloadFilesAsync(items, 2, limit.Token, null).GetAwaiter().GetResult(),
                "the original failure was lost");
            Assert(handler.Cancelled && !limit.IsCancellationRequested, "sibling was not cancelled");
        }
    }

    private static void TestCleanup(string dir)
    {
        string cache = Path.Combine(dir, "test & %TEMP%");
        Directory.CreateDirectory(cache);
        File.WriteAllText(Path.Combine(cache, "saved"), "x");
        OnlineInstallEngine.CleanupStagingAsync(cache, null, null, s => { }, CancellationToken.None).GetAwaiter().GetResult();
        Assert(File.Exists(Path.Combine(cache, "saved")), "unowned files removed");
        File.WriteAllText(Path.Combine(cache, ".recast-bootstrapper-cache"), "ok");
        OnlineInstallEngine.CleanupStagingAsync(cache, null, null, s => { }, CancellationToken.None).GetAwaiter().GetResult();
        Assert(!Directory.Exists(cache) && Directory.Exists(dir), "owned cache not cleaned");
    }

    private static void TestPromotion(string dir)
    {
        string file = Path.Combine(dir, "model");
        File.WriteAllText(file, "previous");
        File.WriteAllText(file + ".part", "new");
        using (var handle = File.OpenRead(file))
        {
            Task release = Task.Run(async delegate { await Task.Delay(200); handle.Dispose(); });
            Integrity.Promote(file + ".part", file, CancellationToken.None);
            release.GetAwaiter().GetResult();
        }
        Assert(File.ReadAllText(file) == "new", "recoverable sharing violation persisted");
    }

    private static void TestSetup(string dir)
    {
        Assert(OnlineInstallEngine.SetupArguments(dir, Path.Combine(dir, "models"), true, "test.log").Contains("/TASKS=desktopicon")
            && OnlineInstallEngine.SetupArguments(dir, Path.Combine(dir, "models"), false, "test.log").Contains("/TASKS="),
            "shortcut option not passed to Inno");
        Assert(OnlineInstallEngine.FreeBytes(Path.GetPathRoot(dir)) > 0, "Windows disk check failed");
        Assert(OnlineInstallEngine.IsAppProcess(dir, Path.Combine(dir, "runtime", "python.exe"))
            && !OnlineInstallEngine.IsAppProcess(dir, Path.Combine(dir + "-other", "Recast.exe")), "bad running process scope");
        string fake = Path.Combine(dir, "test setup.exe");
        File.Copy(typeof(BootstrapperTests).Assembly.Location, fake);
        var lines = new List<string>();
        AssertThrows<IOException>(() => OnlineInstallEngine.RunEmbeddedAppInstallerAsync(fake, dir, Path.Combine(dir, "models"),
            false, lines.Add, CancellationToken.None).GetAwaiter().GetResult(), "fake Inno failure was ignored");
        Assert(lines.Any(line => line.Contains("Could not copy test payload.")), "Inno log tail missing");
    }

    private static void TestEnvironment(string root)
    {
        string[] names = { "UV_INDEX_URL", "PIP_EXTRA_INDEX_URL", "VIRTUAL_ENV", "CONDA_PREFIX", "PYTHONHOME" };
        var previous = names.ToDictionary(name => name, name => Environment.GetEnvironmentVariable(name));
        try
        {
            foreach (string name in names) Environment.SetEnvironmentVariable(name, "test");
            string[] removals = OnlineInstallEngine.PythonEnvironmentRemovals();
            Assert(names.All(removals.Contains), "possibly conflicting Python settings leaked");
            Assert(OnlineInstallEngine.BuildUvEnvironment("python", "cache")["UV_NO_CONFIG"] == "1", "user config not isolated");
        }
        finally
        {
            foreach (string name in names) Environment.SetEnvironmentVariable(name, previous[name]);
        }

        string folder = Path.Combine(root, "packaging", "bootstrapper");
        RuntimeManifest runtime = RuntimeCatalog.Parse(File.ReadAllText(Path.Combine(folder, "runtime-assets.json")));
        ModelSelection catalog = ModelCatalog.Parse(File.ReadAllText(Path.Combine(folder, "model-assets.json")));
        runtime.TorchPackages[0] = "torch==99.1+cu999";
        runtime.InsightfaceWheel = "insightface-1.5-cp312-win.whl";
        var engine = new OnlineInstallEngine(runtime, catalog, () => null);
        Assert(engine.RuntimeVersions().SequenceEqual(new[] { "99.1+cu999", "1.5" }), "manifest version changes ignored");
        AssertThrows<OperationCanceledException>(() => engine.IsHealthyPython312Async(folder, null,
            new CancellationToken(true)).GetAwaiter().GetResult(), "health check swallowed cancellation");
        WithFolder(delegate(string dir)
        {
            foreach (var asset in catalog.PostInstall)
            {
                string file = Path.Combine(dir, asset.Path);
                Directory.CreateDirectory(Path.GetDirectoryName(file));
                File.WriteAllText(file, "hello");
                asset.Sha256 = Hello;
                asset.Bytes = 5;
            }
            var plan = engine.PlanItems(new InstallOptions { ModelsDir = dir });
            Assert(plan.Count(i => i.State == ItemState.Skipped) == 3, "verified derived files absent from preflight plan");
            var context = SynchronizationContext.Current;
            try
            {
                SynchronizationContext.SetSynchronizationContext(new SynchronizationContext());
                var initial = engine.PlanItems(new InstallOptions { ModelsDir = dir });
                Assert(initial.All(item => item.State == ItemState.Queued), "UI should defer checksum reads to the worker");
            }
            finally { SynchronizationContext.SetSynchronizationContext(context); }
        });
    }

    private static void TestTensorRt(string dir)
    {
        string target = Path.Combine(dir, "tensorrt-rtx");
        string cache = Path.Combine(target, "cache", "engines");
        string payload = Path.Combine(target, "version");
        Directory.CreateDirectory(cache);
        File.WriteAllText(Path.Combine(cache, "engine"), "expensive");
        File.WriteAllText(payload, "current");
        var lines = new List<string>();
        Func<string, Task<bool>> valid = p => Task.FromResult(File.ReadAllText(Path.Combine(p, "version")) == "current");
        Action<Action<string>> update = install => OnlineInstallEngine.EnsureTensorRtAsync(target, valid,
            p => { install(p); return Task.FromResult(0); }, lines.Add, CancellationToken.None).GetAwaiter().GetResult();
        update(p => { throw new InvalidOperationException("should reuse valid TensorRT"); });
        File.WriteAllText(payload, "old");
        AssertThrows<IOException>(() => update(p => { throw new IOException("offline"); }), "download failed silently");
        AssertThrows<InvalidDataException>(() => update(p => File.WriteAllText(Path.Combine(p, "version"), "bad")),
            "invalid candidate was installed");
        Assert(File.ReadAllText(payload) == "old", "original TensorRT disappeared after failed verification");
        AssertThrows<IOException>(() => update(p =>
        {
            File.WriteAllText(Path.Combine(p, "version"), "current");
            Directory.CreateDirectory(Path.Combine(p, "cache")); // block the cache move after promotion
        }), "cache conflict did not roll back");
        Assert(File.ReadAllText(payload) == "old" && Directory.Exists(cache), "rollback lost previous installation");

        string interrupted = target + ".recast-update";
        OnlineInstallEngine.PrepareStaging(interrupted);
        Directory.Move(target, Path.Combine(interrupted, "previous"));
        update(p =>
        {
            Assert(File.ReadAllText(payload) == "old", "interrupted swap not restored before retry");
            File.WriteAllText(Path.Combine(p, "version"), "current");
        });
        Assert(File.ReadAllText(payload) == "current" && !Directory.Exists(interrupted), "promotion failed");
        Assert(File.ReadAllText(Path.Combine(cache, "engine")) == "expensive", "cache was lost on upgrade");
    }

    private static void TestCachedProgress()
    {
        var sink = new Capture<SetupStatus>();
        var session = new InstallProgress(new[] { InstallProgress.Package("python", "python"),
            InstallProgress.Package("pytorch", "torch==2"), InstallProgress.Package("tensorrt", "bindings") },
            3050000000L, sink, TextWriter.Null);
        foreach (string stage in new[] { "python", "pytorch", "libraries", "tensorrt" })
        {
            session.Begin(stage, stage);
            int before = sink.Last().Percent;
            if (stage == "pytorch") session.UvLine(" + torch==2.13.0+cu126");
            if (stage == "libraries") session.UvLine(" + tiny_wheel==1.2.3 (from file:///tiny.whl)");
            session.FinishPackages(null);
            Assert(sink.Last().Percent > before && sink.Last().StagePercent == 100, "no cached credit for " + stage);
        }
        int completed = sink.Last().Percent;
        session.Begin("verify", "verify");
        Assert(sink.Last().Percent == completed, "runtime credit delayed until verification");
        Assert(sink.All(s => s.BytesPerSecond == 0 && s.DownloadedBytes == 0 && s.EtaSeconds == -1),
            "cached runtime appeared as live traffic");
        foreach (string id in new[] { "pytorch/torch", "libraries/tiny-wheel" })
            Assert(sink.Last(s => s.Item != null && s.Item.Id == id).Item.State == ItemState.Done,
                "cached or small wheel marked as skipped");
    }

    private static void TestConcurrentReporting()
    {
        var sink = new Capture<SetupStatus>();
        var output = new StringWriter();
        var progress = new InstallProgress(new ItemProgress[0], 100, sink, output);
        progress.Begin("app", "start");
        Parallel.Invoke(
            () => { for (int i = 0; i < 300; i++) progress.Line("worker-" + i); },
            () => { for (int i = 0; i < 300; i++) progress.UvLine("process-" + i); },
            () => { foreach (var stage in OnlineInstallEngine.Stages) {
                progress.Begin(stage.Id, stage.Title);
                progress.Local(0.5, stage.Title);
            } });
        progress.Finish("end");
        string[] lines = output.ToString().Split(new[] { Environment.NewLine }, StringSplitOptions.RemoveEmptyEntries);
        var events = sink.Where(s => s.LogLine != null).ToList();
        Assert(lines.Length == 611 && events.Count == lines.Length, "lost log entries");
        for (int i = 0; i < lines.Length; i++)
            Assert(lines[i].EndsWith("[" + events[i].StageId + "] " + events[i].LogLine), "log and terminal diverged");
    }

    private static void TestModelSpace(string dir)
    {
        var catalog = new ModelSelection { PostInstall = new List<ModelAsset> {
            new ModelAsset { Path = "buffalo_l/extracted", Bytes = 20 },
            new ModelAsset { Path = "hyperswap_zero_256.onnx", Bytes = 10 }
        }};
        var files = new List<ModelAsset> {
            new ModelAsset { Path = "buffalo_l.zip", Bytes = 15 },
            new ModelAsset { Path = "hyperswap_1b_256.onnx", Bytes = 10 },
            new ModelAsset { Path = "hyperswap_1c_256.onnx", Bytes = 10 },
            new ModelAsset { Path = "other", Bytes = 10 }
        };
        File.WriteAllBytes(Path.Combine(dir, "other.part"), new byte[4]);
        ModelSpace plan = OnlineInstallEngine.CalculateModelSpace(dir, catalog, files);
        Assert(plan.DownloadBytes == 41 && plan.OutputBytes == 30, "missing archive, blend or partial credit");
        Directory.CreateDirectory(Path.Combine(dir, "buffalo_l"));
        foreach (var asset in catalog.PostInstall) File.WriteAllBytes(Path.Combine(dir, asset.Path), new byte[asset.Bytes]);
        Assert(OnlineInstallEngine.CalculateModelSpace(dir, catalog, files).Required == 6, "derived models charged twice");
        File.WriteAllBytes(Path.Combine(dir, "other"), new byte[10]);
        Assert(OnlineInstallEngine.CalculateModelSpace(dir, catalog, files).Required == 0, "existing file charged twice");
    }

    private static void TestFolders(string dir)
    {
        string root = Path.GetPathRoot(dir);
        Assert(PathPolicy.Folder(root) == root, "drive root lost its separator");
        AssertThrows<ArgumentException>(() => PathPolicy.Folder(@"C:drive-relative"), "drive-relative path allowed");
        AssertThrows<ArgumentException>(() => PathPolicy.Folder(@"\relative"), "current-drive path allowed");
        string[] args = OnlineInstallEngine.SetupArguments(dir + "\\", dir + "\\models\\", false, "test.log");
        Assert(args.Contains("/DIR=" + dir) && args.Contains("/MODELDIR=" + dir + "\\models"),
            "trailing slash leaked into Inno arguments");
    }

    private static void TestDeferredAppInstall(string dir)
    {
        TcpListener probe = new TcpListener(IPAddress.Loopback, 0);
        probe.Start();
        int port = ((IPEndPoint)probe.LocalEndpoint).Port;
        probe.Stop();

        HttpListener server = new HttpListener();
        server.Prefixes.Add("http://127.0.0.1:" + port + "/");
        server.Start();
        Task serverTask = Task.Run(delegate
        {
            while (server.IsListening)
            {
                HttpListenerContext context;
                try { context = server.GetContext(); }
                catch (HttpListenerException) { break; }
                catch (ObjectDisposedException) { break; }
                context.Response.StatusCode = 404;
                context.Response.Close();
            }
        });

        try
        {
            RuntimeManifest runtime = new RuntimeManifest {
                PythonVersion = "3.12",
                EstimatedRuntimeBytes = 100,
                Uv = new RuntimeArchiveAsset { Name = "uv.zip", Url = "http://127.0.0.1:" + port + "/uv.zip", Bytes = 5, Sha256 = Hello, ExtractFiles = new List<string> { "uv.exe" } },
                Ffmpeg = new RuntimeArchiveAsset { Name = "ff.zip", Url = "http://127.0.0.1:" + port + "/ff.zip", Bytes = 5, Sha256 = Hello, ExtractFiles = new List<string> { "ffmpeg.exe", "ffprobe.exe" } },
                TorchPackages = new List<string> { "torch==2.13.0+cu126" },
                TensorrtPackages = new List<string> { "onnxconverter-common==1.16.0" },
                InsightfaceWheel = "app/vendor/insightface.whl",
                EngineRequirements = "app/requirements-engine.txt",
                ServerRequirements = "server/requirements.txt"
            };
            ModelSelection catalog = new ModelSelection {
                Recommended = new List<ModelAsset>(),
                PostInstall = new List<ModelAsset>(),
                RecommendedFiles = new List<string>(),
                Optional = new Dictionary<string, List<string>>(),
                Assets = new Dictionary<string, ModelAsset>()
            };
            int appInstallCalls = 0;
            var engine = new OnlineInstallEngine(runtime, catalog, () => new MemoryStream(new byte[] { 1 }));
            engine.AppInstaller = delegate
            {
                Interlocked.Increment(ref appInstallCalls);
                return Task.FromResult(0);
            };

            string appDir = Path.Combine(dir, "app");
            string tempDir = Path.Combine(dir, "temp");
            string modelsDir = Path.Combine(dir, "models");
            Directory.CreateDirectory(appDir);
            Directory.CreateDirectory(tempDir);
            Directory.CreateDirectory(modelsDir);

            InstallOptions options = new InstallOptions {
                Version = "1.0",
                AppDir = appDir,
                TempRoot = tempDir,
                ModelsDir = modelsDir,
                OptionalModelKeys = new string[0]
            };
            AssertThrows<WebException>(() => engine.RunAsync(options, null, CancellationToken.None).GetAwaiter().GetResult(),
                "download failure should abort install");
            Assert(appInstallCalls == 0, "app installer ran before downloads succeeded");
            Assert(!File.Exists(Path.Combine(appDir, "Recast.exe")), "Recast.exe should not exist after failed download");
            Assert(!Directory.Exists(Path.Combine(appDir, "bin")), "bin folder should not be written before app install");
            Assert(!File.Exists(Path.Combine(appDir, "allow-model-downloads.marker")), "marker should not be written after failed download");
            string stagingDir = Path.Combine(tempDir, "RecastOnlineSetup-v1.0");
            Assert(File.Exists(Path.Combine(stagingDir, ".recast-bootstrapper-cache")),
                "staging ownership marker must be written before downloads so cleanup and retries work");
        }
        finally
        {
            server.Stop();
            server.Close();
            try { serverTask.Wait(1000); } catch { }
        }
    }

    private static void TestArgumentQuoting()
    {
        Assert(ProcessRunner.QuoteArgument("simple") == "simple", "plain argument should stay unquoted");
        Assert(ProcessRunner.QuoteArgument("/DIR=C:\\Program Files\\Recast") == "\"/DIR=C:\\Program Files\\Recast\"",
            "paths with spaces should be quoted");
        Assert(ProcessRunner.QuoteArgument("a\"b") == "\"a\\\"b\"", "embedded quotes should be escaped");
    }
}
