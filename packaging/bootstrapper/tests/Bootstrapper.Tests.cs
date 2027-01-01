using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using RecastBootstrapper;

internal static class BootstrapperTests
{
    private static int passed;
    private static int failed;

    [STAThread]
    private static int Main(string[] args)
    {
        if (args.Length != 1)
        {
            Console.Error.WriteLine("Pass the repository root as the only argument.");
            return 2;
        }

        Run("runtime manifest parses pinned public third-party sources", delegate { TestRuntimeManifest(args[0]); });
        Run("runtime manifest rejects untrusted hosts and unsafe package args", TestRuntimeManifestSecurity);
        Run("safe zip extractor extracts nested binaries and rejects traversal", TestSafeZipExtractor);
        Run("recommended and custom model picks deduplicate shared files", delegate { TestModelSelection(args[0]); });
        Run("model paths cannot escape the selected directory", TestModelPathSafety);
        Run("SHA-256 validation checks both file size and content", TestIntegrity);
        Run("downloads obey concurrency limit, verify SHA-256, and skip verified files", TestParallelDownloads);
        Run("process argument quoting handles spaces and embedded quotes", TestArgumentQuoting);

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
                coordinator.DownloadFilesAsync(items, 2, CancellationToken.None, null).GetAwaiter().GetResult();
                Assert(maximum <= 2, "no more than two network transfers should overlap");
                Assert(maximum == 2, "independent files should download concurrently");
                Assert(requests == 6, "first run should fetch all 6 items");
                foreach (DownloadItem item in items)
                    Assert(Integrity.IsValidFile(item.Destination, payload.Length, hash), "download should be verified before commit");

                // Second run should skip all already-verified files with zero network requests
                coordinator.DownloadFilesAsync(items, 2, CancellationToken.None, null).GetAwaiter().GetResult();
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

    private static void TestArgumentQuoting()
    {
        Assert(ProcessRunner.QuoteArgument("simple") == "simple", "plain argument should stay unquoted");
        Assert(ProcessRunner.QuoteArgument("/DIR=C:\\Program Files\\Recast") == "\"/DIR=C:\\Program Files\\Recast\"",
            "paths with spaces should be quoted");
        Assert(ProcessRunner.QuoteArgument("a\"b") == "\"a\\\"b\"", "embedded quotes should be escaped");
    }
}
