using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace RecastBootstrapper
{
    internal static class JsonHelper
    {
        public static Dictionary<string, object> ParseObject(string json, string what)
        {
            if (String.IsNullOrWhiteSpace(json)) throw new InvalidDataException("Empty " + what + " JSON.");
            JavaScriptSerializer serializer = new JavaScriptSerializer();
            serializer.MaxJsonLength = 2 * 1024 * 1024;
            object parsed;
            try { parsed = serializer.DeserializeObject(json); }
            catch (Exception error) { throw new InvalidDataException("Invalid " + what + " JSON.", error); }
            Dictionary<string, object> result = parsed as Dictionary<string, object>;
            if (result == null) throw new InvalidDataException("Invalid " + what + " object.");
            return result;
        }

        public static Dictionary<string, object> RequiredObject(Dictionary<string, object> item, string key, string what)
        {
            object value;
            if (item == null || !item.TryGetValue(key, out value))
                throw new InvalidDataException("The " + what + " is missing " + key + ".");
            Dictionary<string, object> result = value as Dictionary<string, object>;
            if (result == null) throw new InvalidDataException("The " + what + " has an invalid " + key + " object.");
            return result;
        }

        public static string RequiredString(Dictionary<string, object> item, string key, string what)
        {
            object value;
            string text = item != null && item.TryGetValue(key, out value) ? value as string : null;
            if (String.IsNullOrWhiteSpace(text))
                throw new InvalidDataException("The " + what + " is missing " + key + ".");
            return text;
        }

        public static long RequiredInteger(Dictionary<string, object> item, string key, string what)
        {
            object value;
            if (item == null || !item.TryGetValue(key, out value))
                throw new InvalidDataException("The " + what + " is missing " + key + ".");
            try { return Convert.ToInt64(value, CultureInfo.InvariantCulture); }
            catch (Exception error) { throw new InvalidDataException("The " + what + " has an invalid " + key + ".", error); }
        }

        public static object[] RequiredArray(Dictionary<string, object> item, string key, string what)
        {
            object value;
            if (item == null || !item.TryGetValue(key, out value))
                throw new InvalidDataException("The " + what + " is missing " + key + ".");
            object[] array = value as object[];
            if (array == null) throw new InvalidDataException("The " + what + " has an invalid " + key + " list.");
            return array;
        }

        public static List<string> RequiredStringList(Dictionary<string, object> item, string key, string what)
        {
            object value;
            if (item == null || !item.TryGetValue(key, out value))
                throw new InvalidDataException("The " + what + " is missing " + key + ".");
            return ToStringList(value, key, what);
        }

        public static List<string> ToStringList(object value, string label, string what)
        {
            IEnumerable sequence = value as IEnumerable;
            if (sequence == null || value is string)
                throw new InvalidDataException("The " + what + " has an invalid " + label + " list.");
            List<string> result = new List<string>();
            foreach (object item in sequence)
            {
                string text = item as string;
                if (String.IsNullOrWhiteSpace(text))
                    throw new InvalidDataException("The " + what + " has an empty entry in " + label + ".");
                result.Add(text);
            }
            return result;
        }
    }

    public sealed class RuntimeArchiveAsset
    {
        public string Name { get; set; }
        public string Url { get; set; }
        public long Bytes { get; set; }
        public string Sha256 { get; set; }
        public List<string> ExtractFiles { get; set; }
    }

    public sealed class RuntimeManifest
    {
        public string PythonVersion { get; set; }
        public string TorchIndexUrl { get; set; }
        public string PypiIndexUrl { get; set; }
        public long EstimatedRuntimeBytes { get; set; }
        public RuntimeArchiveAsset Uv { get; set; }
        public RuntimeArchiveAsset Ffmpeg { get; set; }
        public List<string> TorchPackages { get; set; }
        public string InsightfaceWheel { get; set; }
        public string EngineRequirements { get; set; }
        public string ServerRequirements { get; set; }
        public List<string> TensorrtPackages { get; set; }
    }

    public static class RuntimeCatalog
    {
        private static readonly Regex DigestPattern = new Regex(@"^[0-9a-fA-F]{64}$", RegexOptions.CultureInvariant);
        private static readonly Regex PythonVersionPattern = new Regex(@"^\d+\.\d+$", RegexOptions.CultureInvariant);
        private static readonly Regex LeafFilePattern = new Regex(@"^[^/\\:*?""<>|\0]+$", RegexOptions.CultureInvariant);

        public static RuntimeManifest Parse(string json)
        {
            Dictionary<string, object> root = JsonHelper.ParseObject(json, "runtime manifest");
            if (JsonHelper.RequiredInteger(root, "schemaVersion", "runtime manifest") != 1)
                throw new InvalidDataException("This installer does not support the runtime manifest version.");

            string pythonVersion = JsonHelper.RequiredString(root, "pythonVersion", "runtime manifest");
            if (!PythonVersionPattern.IsMatch(pythonVersion))
                throw new InvalidDataException("The runtime manifest specifies an invalid Python version.");

            string torchIndexUrl = ValidateHttpsUrl(
                JsonHelper.RequiredString(root, "torchIndexUrl", "runtime manifest"),
                new string[] { "download.pytorch.org" }, "torchIndexUrl");
            string pypiIndexUrl = ValidateHttpsUrl(
                JsonHelper.RequiredString(root, "pypiIndexUrl", "runtime manifest"),
                new string[] { "pypi.org" }, "pypiIndexUrl");

            long estimatedRuntimeBytes = JsonHelper.RequiredInteger(root, "estimatedRuntimeBytes", "runtime manifest");
            if (estimatedRuntimeBytes <= 0)
                throw new InvalidDataException("The runtime manifest has an invalid estimatedRuntimeBytes value.");

            RuntimeArchiveAsset uv = ParseArchive(JsonHelper.RequiredObject(root, "uv", "runtime manifest"), "uv");
            RuntimeArchiveAsset ffmpeg = ParseArchive(JsonHelper.RequiredObject(root, "ffmpeg", "runtime manifest"), "ffmpeg");

            List<string> torchPackages = ValidatePackages(JsonHelper.RequiredStringList(root, "torchPackages", "runtime manifest"), "torchPackages");
            List<string> tensorrtPackages = ValidatePackages(JsonHelper.RequiredStringList(root, "tensorrtPackages", "runtime manifest"), "tensorrtPackages");

            string insightfaceWheel = JsonHelper.RequiredString(root, "insightfaceWheel", "runtime manifest");
            string engineRequirements = JsonHelper.RequiredString(root, "engineRequirements", "runtime manifest");
            string serverRequirements = JsonHelper.RequiredString(root, "serverRequirements", "runtime manifest");
            PathPolicy.ResolveUnder(Path.GetTempPath(), insightfaceWheel);
            PathPolicy.ResolveUnder(Path.GetTempPath(), engineRequirements);
            PathPolicy.ResolveUnder(Path.GetTempPath(), serverRequirements);

            return new RuntimeManifest {
                PythonVersion = pythonVersion,
                TorchIndexUrl = torchIndexUrl,
                PypiIndexUrl = pypiIndexUrl,
                EstimatedRuntimeBytes = estimatedRuntimeBytes,
                Uv = uv,
                Ffmpeg = ffmpeg,
                TorchPackages = torchPackages,
                InsightfaceWheel = insightfaceWheel,
                EngineRequirements = engineRequirements,
                ServerRequirements = serverRequirements,
                TensorrtPackages = tensorrtPackages
            };
        }

        private static RuntimeArchiveAsset ParseArchive(Dictionary<string, object> item, string label)
        {
            string name = JsonHelper.RequiredString(item, "name", "runtime manifest");
            if (!LeafFilePattern.IsMatch(name) || name == "." || name == "..")
                throw new InvalidDataException("The runtime manifest has an unsafe archive name for " + label + ".");
            string url = ValidateHttpsUrl(JsonHelper.RequiredString(item, "url", "runtime manifest"),
                new string[] { "github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com" }, label);
            long bytes = JsonHelper.RequiredInteger(item, "bytes", "runtime manifest");
            string sha = JsonHelper.RequiredString(item, "sha256", "runtime manifest");
            if (bytes <= 0 || !DigestPattern.IsMatch(sha))
                throw new InvalidDataException("The runtime manifest has an invalid size or SHA-256 for " + label + ".");
            List<string> extractFiles = JsonHelper.RequiredStringList(item, "extractFiles", "runtime manifest");
            if (extractFiles.Count == 0)
                throw new InvalidDataException("The runtime manifest must list files to extract for " + label + ".");
            HashSet<string> seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (string file in extractFiles)
            {
                if (!LeafFilePattern.IsMatch(file) || file == "." || file == ".." || !seen.Add(file))
                    throw new InvalidDataException("The runtime manifest has an invalid or duplicate extract file for " + label + ".");
            }
            return new RuntimeArchiveAsset {
                Name = name,
                Url = url,
                Bytes = bytes,
                Sha256 = sha.ToLowerInvariant(),
                ExtractFiles = extractFiles
            };
        }

        private static List<string> ValidatePackages(List<string> packages, string label)
        {
            if (packages.Count == 0)
                throw new InvalidDataException("The runtime manifest must list packages for " + label + ".");
            foreach (string spec in packages)
            {
                if (spec.StartsWith("-", StringComparison.Ordinal) || spec.Any(Char.IsWhiteSpace))
                    throw new InvalidDataException("The runtime manifest has an invalid package specifier in " + label + ".");
            }
            return packages;
        }

        private static string ValidateHttpsUrl(string url, string[] allowedHosts, string label)
        {
            Uri uri;
            if (!Uri.TryCreate(url, UriKind.Absolute, out uri) || uri.Scheme != Uri.UriSchemeHttps
                || !String.IsNullOrEmpty(uri.UserInfo) || !String.IsNullOrEmpty(uri.Fragment)
                || !allowedHosts.Any(host => String.Equals(uri.Host, host, StringComparison.OrdinalIgnoreCase)))
                throw new InvalidDataException("The runtime manifest contains an unsafe URL for " + label + ".");
            return url;
        }
    }

    public sealed class ModelAsset
    {
        public string Path { get; set; }
        public string Url { get; set; }
        public long Bytes { get; set; }
        public string Sha256 { get; set; }
    }

    public sealed class ModelSelection
    {
        public List<ModelAsset> Recommended { get; set; }
        public List<ModelAsset> PostInstall { get; set; }
        public List<string> RecommendedFiles { get; set; }
        public Dictionary<string, List<string>> Optional { get; set; }
        public Dictionary<string, ModelAsset> Assets { get; set; }

        public List<ModelAsset> Select(IEnumerable<string> choices)
        {
            List<ModelAsset> selected = new List<ModelAsset>();
            HashSet<string> seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (ModelAsset item in Recommended)
            {
                if (seen.Add(item.Path)) selected.Add(item);
            }
            foreach (string choice in choices ?? Enumerable.Empty<string>())
            {
                List<string> files;
                if (!Optional.TryGetValue(choice, out files))
                    throw new InvalidDataException("That optional model choice is not in the installer manifest.");
                foreach (string file in files)
                {
                    if (seen.Add(file)) selected.Add(Assets[file]);
                }
            }
            return selected;
        }
    }

    public static class ModelCatalog
    {
        private static readonly Regex DigestPattern = new Regex(@"^[0-9a-fA-F]{64}$", RegexOptions.CultureInvariant);

        public static ModelSelection Parse(string json)
        {
            Dictionary<string, object> root = JsonHelper.ParseObject(json, "model manifest");
            if (JsonHelper.RequiredInteger(root, "schemaVersion", "model manifest") != 1)
                throw new InvalidDataException("This bootstrapper does not support the model manifest version.");

            Dictionary<string, ModelAsset> assets = new Dictionary<string, ModelAsset>(StringComparer.OrdinalIgnoreCase);
            foreach (object raw in JsonHelper.RequiredArray(root, "assets", "model manifest"))
            {
                Dictionary<string, object> item = raw as Dictionary<string, object>;
                if (item == null) throw new InvalidDataException("The model manifest contains a malformed asset.");
                string path = JsonHelper.RequiredString(item, "path", "model manifest");
                PathPolicy.ResolveUnder(Path.GetTempPath(), path);
                string url = JsonHelper.RequiredString(item, "url", "model manifest");
                Uri uri;
                if (!Uri.TryCreate(url, UriKind.Absolute, out uri) || uri.Scheme != Uri.UriSchemeHttps
                    || !String.IsNullOrEmpty(uri.UserInfo) || !String.IsNullOrEmpty(uri.Fragment)
                    || !IsAllowedModelHost(uri.Host))
                    throw new InvalidDataException("The model manifest contains an unsafe download URL.");
                long bytes = JsonHelper.RequiredInteger(item, "bytes", "model manifest");
                string sha = JsonHelper.RequiredString(item, "sha256", "model manifest");
                if (bytes <= 0 || !DigestPattern.IsMatch(sha))
                    throw new InvalidDataException("The model manifest contains an invalid size or SHA-256 for " + path + ".");
                if (assets.ContainsKey(path)) throw new InvalidDataException("The model manifest repeats " + path + ".");
                assets.Add(path, new ModelAsset { Path = path, Url = url, Bytes = bytes, Sha256 = sha.ToLowerInvariant() });
            }

            List<string> recommendedFiles = JsonHelper.RequiredStringList(root, "recommended", "model manifest");
            EnsureUniqueAndKnown(recommendedFiles, assets, "recommended");
            List<ModelAsset> recommended = recommendedFiles.Select(file => assets[file]).ToList();
            List<ModelAsset> postInstall = ReadPostInstallChecks(root);
            Dictionary<string, object> optionalObject = JsonHelper.RequiredObject(root, "optional", "model manifest");
            Dictionary<string, List<string>> optional = new Dictionary<string, List<string>>(StringComparer.Ordinal);
            foreach (KeyValuePair<string, object> pair in optionalObject)
            {
                List<string> files = JsonHelper.ToStringList(pair.Value, pair.Key, "model manifest");
                EnsureUniqueAndKnown(files, assets, pair.Key);
                optional.Add(pair.Key, files);
            }
            return new ModelSelection {
                Recommended = recommended,
                PostInstall = postInstall,
                RecommendedFiles = recommendedFiles,
                Optional = optional,
                Assets = assets
            };
        }

        private static List<ModelAsset> ReadPostInstallChecks(Dictionary<string, object> root)
        {
            object[] checks = JsonHelper.RequiredArray(root, "postInstall", "model manifest");
            if (checks.Length == 0)
                throw new InvalidDataException("The model manifest is missing its post-install checksum list.");

            List<ModelAsset> result = new List<ModelAsset>();
            HashSet<string> seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (object raw in checks)
            {
                Dictionary<string, object> item = raw as Dictionary<string, object>;
                if (item == null) throw new InvalidDataException("The model manifest contains a malformed post-install checksum.");
                string path = JsonHelper.RequiredString(item, "path", "model manifest");
                PathPolicy.ResolveUnder(Path.GetTempPath(), path);
                long bytes = JsonHelper.RequiredInteger(item, "bytes", "model manifest");
                string sha = JsonHelper.RequiredString(item, "sha256", "model manifest");
                if (bytes <= 0 || !DigestPattern.IsMatch(sha) || !seen.Add(path))
                    throw new InvalidDataException("The model manifest contains an invalid post-install checksum for " + path + ".");
                result.Add(new ModelAsset { Path = path, Bytes = bytes, Sha256 = sha.ToLowerInvariant() });
            }
            return result;
        }

        private static bool IsAllowedModelHost(string host)
        {
            return String.Equals(host, "github.com", StringComparison.OrdinalIgnoreCase)
                || String.Equals(host, "huggingface.co", StringComparison.OrdinalIgnoreCase)
                || String.Equals(host, "openaipublic.azureedge.net", StringComparison.OrdinalIgnoreCase);
        }

        private static void EnsureUniqueAndKnown(List<string> files, Dictionary<string, ModelAsset> assets, string label)
        {
            HashSet<string> seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (string file in files)
            {
                if (!seen.Add(file) || !assets.ContainsKey(file))
                    throw new InvalidDataException("The model manifest has a duplicate or unknown file in " + label + ".");
            }
        }
    }

    public static class PathPolicy
    {
        public static string ResolveUnder(string root, string relative)
        {
            if (String.IsNullOrWhiteSpace(root) || String.IsNullOrWhiteSpace(relative))
                throw new InvalidDataException("A relative path is empty.");
            string normalized = relative.Replace('\\', '/');
            if (normalized.StartsWith("/", StringComparison.Ordinal) || normalized.IndexOf(':') >= 0
                || normalized.IndexOf('\0') >= 0)
                throw new InvalidDataException("A relative path must stay inside its selected folder.");
            string[] parts = normalized.Split('/');
            if (parts.Any(part => String.IsNullOrWhiteSpace(part) || part == "." || part == ".."))
                throw new InvalidDataException("A path contains an unsafe directory component.");

            string fullRoot = Path.GetFullPath(root);
            string fullPath = Path.GetFullPath(Path.Combine(fullRoot, Path.Combine(parts)));
            string rootPrefix = fullRoot.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar)
                + Path.DirectorySeparatorChar;
            if (String.Equals(fullPath, fullRoot, StringComparison.OrdinalIgnoreCase)
                || !fullPath.StartsWith(rootPrefix, StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException("A path escapes its selected folder.");
            return fullPath;
        }
    }

    public static class Integrity
    {
        public static bool IsValidFile(string path, long expectedBytes, string expectedSha256)
        {
            if (String.IsNullOrWhiteSpace(path) || expectedBytes <= 0 || !IsSha256(expectedSha256)) return false;
            FileInfo info;
            try { info = new FileInfo(path); if (!info.Exists || info.Length != expectedBytes) return false; }
            catch (IOException) { return false; }
            catch (UnauthorizedAccessException) { return false; }

            byte[] expected = HexBytes(expectedSha256);
            using (FileStream source = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read))
            using (SHA256 sha = SHA256.Create())
            {
                byte[] actual = sha.ComputeHash(source);
                int difference = actual.Length ^ expected.Length;
                for (int index = 0; index < actual.Length && index < expected.Length; index++)
                    difference |= actual[index] ^ expected[index];
                return difference == 0;
            }
        }

        public static bool IsSha256(string value)
        {
            if (value == null || value.Length != 64) return false;
            foreach (char c in value)
                if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F'))) return false;
            return true;
        }

        private static byte[] HexBytes(string value)
        {
            byte[] result = new byte[value.Length / 2];
            for (int index = 0; index < result.Length; index++)
                result[index] = Byte.Parse(value.Substring(index * 2, 2), NumberStyles.HexNumber, CultureInfo.InvariantCulture);
            return result;
        }
    }

    public static class SafeZipExtractor
    {
        public static Dictionary<string, string> ExtractLeafFiles(string zipPath, string destinationDir, IEnumerable<string> requestedFileNames)
        {
            if (String.IsNullOrWhiteSpace(zipPath) || !File.Exists(zipPath))
                throw new FileNotFoundException("Archive was not found.", zipPath);
            if (String.IsNullOrWhiteSpace(destinationDir))
                throw new ArgumentException("Destination directory is required.", "destinationDir");
            List<string> wanted = (requestedFileNames ?? Enumerable.Empty<string>()).ToList();
            if (wanted.Count == 0)
                throw new ArgumentException("At least one file name is required.", "requestedFileNames");

            HashSet<string> wantedSet = new HashSet<string>(wanted, StringComparer.OrdinalIgnoreCase);
            Dictionary<string, string> extracted = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            Directory.CreateDirectory(destinationDir);

            using (ZipArchive archive = ZipFile.OpenRead(zipPath))
            {
                foreach (ZipArchiveEntry entry in archive.Entries)
                {
                    if (String.IsNullOrEmpty(entry.Name)) continue;
                    // Reject any archive entry containing traversal or rooted segments.
                    PathPolicy.ResolveUnder(destinationDir, entry.FullName);

                    if (!wantedSet.Contains(entry.Name)) continue;
                    if (extracted.ContainsKey(entry.Name))
                        throw new InvalidDataException("Archive contains duplicate entries for " + entry.Name + ".");

                    string destination = PathPolicy.ResolveUnder(destinationDir, entry.Name);
                    string partial = destination + ".part";
                    if (File.Exists(partial)) File.Delete(partial);
                    try
                    {
                        using (Stream input = entry.Open())
                        using (FileStream output = new FileStream(partial, FileMode.CreateNew, FileAccess.Write, FileShare.None,
                                                                   256 * 1024, FileOptions.SequentialScan))
                        {
                            input.CopyTo(output);
                            output.Flush(true);
                        }
                        if (File.Exists(destination)) File.Replace(partial, destination, null);
                        else File.Move(partial, destination);
                    }
                    finally
                    {
                        if (File.Exists(partial)) File.Delete(partial);
                    }
                    extracted.Add(entry.Name, destination);
                }
            }

            foreach (string file in wanted)
            {
                if (!extracted.ContainsKey(file))
                    throw new InvalidDataException("Archive " + Path.GetFileName(zipPath) + " is missing required file " + file + ".");
            }
            return extracted;
        }
    }

    public sealed class DownloadItem
    {
        public string Name { get; private set; }
        public string Url { get; private set; }
        public string Destination { get; private set; }
        public long Size { get; private set; }
        public string Sha256 { get; private set; }

        public DownloadItem(string name, string url, string destination, long size, string sha256)
        {
            Name = name; Url = url; Destination = destination; Size = size; Sha256 = sha256;
        }
    }

    public sealed class DownloadProgress
    {
        public string Name { get; set; }
        public long Received { get; set; }
        public long Total { get; set; }
        public long OverallReceived { get; set; }
        public long OverallTotal { get; set; }
    }

    public sealed class DownloadCoordinator : IDisposable
    {
        private readonly HttpClient publicClient;
        private readonly bool ownsClient;

        public DownloadCoordinator()
            : this(CreatePublicClient(), true)
        {
        }

        public DownloadCoordinator(HttpClient publicClient)
            : this(publicClient, false)
        {
        }

        private DownloadCoordinator(HttpClient publicClient, bool ownsClient)
        {
            if (publicClient == null) throw new ArgumentNullException("publicClient");
            this.publicClient = publicClient;
            this.ownsClient = ownsClient;
        }

        public void Dispose()
        {
            if (ownsClient) publicClient.Dispose();
        }

        public Task DownloadFilesAsync(IEnumerable<DownloadItem> items, int maxConcurrency,
                                       CancellationToken cancellationToken,
                                       IProgress<DownloadProgress> progress)
        {
            if (items == null) throw new ArgumentNullException("items");
            if (maxConcurrency < 1 || maxConcurrency > 8)
                throw new ArgumentOutOfRangeException("maxConcurrency", "Use between one and eight parallel downloads.");
            List<DownloadItem> list = items.ToList();
            if (list.Select(item => item.Destination).Distinct(StringComparer.OrdinalIgnoreCase).Count() != list.Count)
                throw new InvalidDataException("Two downloads use the same destination path.");
            return DownloadAllAsync(list, maxConcurrency, cancellationToken, progress);
        }

        private async Task DownloadAllAsync(List<DownloadItem> items, int maxConcurrency,
                                            CancellationToken cancellationToken,
                                            IProgress<DownloadProgress> progress)
        {
            using (SemaphoreSlim gate = new SemaphoreSlim(maxConcurrency, maxConcurrency))
            {
                long totalBytes = items.Sum(item => item.Size);
                long[] itemProgress = new long[items.Count];
                List<Task> workers = new List<Task>();
                for (int itemIndex = 0; itemIndex < items.Count; itemIndex++)
                {
                    int index = itemIndex;
                    DownloadItem item = items[index];
                    workers.Add(Task.Run(async delegate
                    {
                        await gate.WaitAsync(cancellationToken).ConfigureAwait(false);
                        try
                        {
                            if (Integrity.IsValidFile(item.Destination, item.Size, item.Sha256))
                            {
                                Interlocked.Exchange(ref itemProgress[index], item.Size);
                                Report(progress, item, item.Size, SumProgress(itemProgress), totalBytes);
                                return;
                            }
                            await DownloadOneAsync(item, cancellationToken, delegate(long received)
                            {
                                Interlocked.Exchange(ref itemProgress[index], received);
                                Report(progress, item, received, SumProgress(itemProgress), totalBytes);
                            }).ConfigureAwait(false);
                            Interlocked.Exchange(ref itemProgress[index], item.Size);
                            Report(progress, item, item.Size, SumProgress(itemProgress), totalBytes);
                        }
                        finally { gate.Release(); }
                    }));
                }
                await Task.WhenAll(workers).ConfigureAwait(false);
            }
        }

        private static long SumProgress(long[] progress)
        {
            long total = 0;
            for (int index = 0; index < progress.Length; index++) total += Interlocked.Read(ref progress[index]);
            return total;
        }

        private async Task DownloadOneAsync(DownloadItem item, CancellationToken cancellationToken,
                                            Action<long> report)
        {
            if (item == null || String.IsNullOrWhiteSpace(item.Name) || item.Size <= 0
                || !Integrity.IsSha256(item.Sha256))
                throw new InvalidDataException("The download manifest contains an invalid asset.");
            string destination = System.IO.Path.GetFullPath(item.Destination);
            string directory = System.IO.Path.GetDirectoryName(destination);
            Directory.CreateDirectory(directory);
            string partial = destination + ".part";
            if (File.Exists(partial)) File.Delete(partial);
            try
            {
                using (HttpResponseMessage response = await publicClient.GetAsync(
                    item.Url, HttpCompletionOption.ResponseHeadersRead, cancellationToken).ConfigureAwait(false))
                {
                    if (!response.IsSuccessStatusCode)
                        throw new IOException("The download for " + item.Name + " failed (HTTP "
                            + ((int)response.StatusCode).ToString(CultureInfo.InvariantCulture) + ").");
                    long declared = response.Content.Headers.ContentLength.GetValueOrDefault(-1);
                    if (declared > item.Size)
                        throw new InvalidDataException("The download for " + item.Name + " exceeds its expected size.");
                    using (Stream input = await response.Content.ReadAsStreamAsync().ConfigureAwait(false))
                    using (FileStream output = new FileStream(partial, FileMode.CreateNew, FileAccess.Write, FileShare.None,
                                                               1024 * 1024, FileOptions.SequentialScan))
                    {
                        byte[] buffer = new byte[1024 * 1024];
                        long copied = 0;
                        long lastReportedTicks = 0;
                        while (true)
                        {
                            int count = await input.ReadAsync(buffer, 0, buffer.Length, cancellationToken).ConfigureAwait(false);
                            if (count == 0) break;
                            copied += count;
                            if (copied > item.Size)
                                throw new InvalidDataException("The download for " + item.Name + " exceeds its expected size.");
                            await output.WriteAsync(buffer, 0, count, cancellationToken).ConfigureAwait(false);
                            long nowTicks = DateTime.UtcNow.Ticks;
                            if (nowTicks - lastReportedTicks >= TimeSpan.TicksPerMillisecond * 200 || copied == item.Size)
                            {
                                lastReportedTicks = nowTicks;
                                report(copied);
                            }
                        }
                        output.Flush(true);
                    }
                }
                if (!Integrity.IsValidFile(partial, item.Size, item.Sha256))
                    throw new InvalidDataException("The download for " + item.Name + " failed its SHA-256 or size check.");
                if (File.Exists(destination)) File.Replace(partial, destination, null);
                else File.Move(partial, destination);
            }
            finally
            {
                if (File.Exists(partial)) File.Delete(partial);
            }
        }

        private static void Report(IProgress<DownloadProgress> progress, DownloadItem item,
                                   long received, long overallReceived, long overallTotal)
        {
            if (progress != null)
                progress.Report(new DownloadProgress {
                    Name = item.Name, Received = received, Total = item.Size,
                    OverallReceived = Math.Min(overallReceived, overallTotal), OverallTotal = overallTotal
                });
        }

        private static HttpClient CreatePublicClient()
        {
            HttpClientHandler handler = new HttpClientHandler { AllowAutoRedirect = true, MaxAutomaticRedirections = 8 };
            HttpClient client = new HttpClient(handler);
            client.Timeout = Timeout.InfiniteTimeSpan;
            client.DefaultRequestHeaders.UserAgent.ParseAdd("Recast-Windows-Bootstrapper");
            return client;
        }
    }

    public sealed class ProcessRunResult
    {
        public int ExitCode { get; set; }
        public string StandardOutput { get; set; }
        public string StandardError { get; set; }
    }

    public static class ProcessRunner
    {
        public static async Task<ProcessRunResult> RunAsync(
            string fileName,
            IEnumerable<string> arguments,
            string workingDirectory,
            Dictionary<string, string> envOverrides,
            IEnumerable<string> envRemovals,
            Action<string> onOutputLine,
            CancellationToken cancellationToken,
            int timeoutMs = 1800000)
        {
            string argLine = String.Join(" ", (arguments ?? Enumerable.Empty<string>()).Select(QuoteArgument));
            ProcessStartInfo start = new ProcessStartInfo(fileName, argLine) {
                WorkingDirectory = String.IsNullOrWhiteSpace(workingDirectory) ? Environment.CurrentDirectory : workingDirectory,
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                StandardOutputEncoding = Encoding.UTF8,
                StandardErrorEncoding = Encoding.UTF8
            };
            if (envRemovals != null)
            {
                foreach (string key in envRemovals) start.EnvironmentVariables.Remove(key);
            }
            if (envOverrides != null)
            {
                foreach (KeyValuePair<string, string> pair in envOverrides)
                    start.EnvironmentVariables[pair.Key] = pair.Value;
            }

            using (Process process = Process.Start(start))
            {
                if (process == null) throw new IOException("Windows did not start " + Path.GetFileName(fileName) + ".");
                StringBuilder stdout = new StringBuilder();
                StringBuilder stderr = new StringBuilder();
                object sync = new object();

                using (CancellationTokenRegistration registration = cancellationToken.Register(delegate { KillTree(process); }))
                {
                    Task readOut = ReadLinesAsync(process.StandardOutput, stdout, sync, onOutputLine);
                    Task readErr = ReadLinesAsync(process.StandardError, stderr, sync, onOutputLine);
                    bool exited = await Task.Run(delegate { return process.WaitForExit(timeoutMs); }).ConfigureAwait(false);
                    if (!exited)
                    {
                        KillTree(process);
                        throw new TimeoutException(Path.GetFileName(fileName) + " timed out.");
                    }
                    await Task.WhenAll(readOut, readErr).ConfigureAwait(false);
                }

                cancellationToken.ThrowIfCancellationRequested();
                return new ProcessRunResult {
                    ExitCode = process.ExitCode,
                    StandardOutput = stdout.ToString(),
                    StandardError = stderr.ToString()
                };
            }
        }

        private static async Task ReadLinesAsync(StreamReader reader, StringBuilder buffer, object sync, Action<string> onLine)
        {
            while (true)
            {
                string line = await reader.ReadLineAsync().ConfigureAwait(false);
                if (line == null) break;
                lock (sync)
                {
                    if (buffer.Length < 128 * 1024) buffer.AppendLine(line);
                }
                if (onLine != null && !String.IsNullOrWhiteSpace(line))
                    onLine(line.Trim());
            }
        }

        public static string QuoteArgument(string value)
        {
            if (String.IsNullOrEmpty(value)) return "\"\"";
            if (!value.Any(c => Char.IsWhiteSpace(c) || c == '"')) return value;
            StringBuilder builder = new StringBuilder();
            builder.Append('"');
            int backslashes = 0;
            foreach (char ch in value)
            {
                if (ch == '\\') { backslashes++; }
                else if (ch == '"')
                {
                    builder.Append('\\', backslashes * 2 + 1);
                    builder.Append('"');
                    backslashes = 0;
                }
                else
                {
                    if (backslashes > 0) { builder.Append('\\', backslashes); backslashes = 0; }
                    builder.Append(ch);
                }
            }
            if (backslashes > 0) builder.Append('\\', backslashes * 2);
            builder.Append('"');
            return builder.ToString();
        }

        private static void KillTree(Process process)
        {
            try
            {
                if (process == null || process.HasExited) return;
                try
                {
                    ProcessStartInfo killer = new ProcessStartInfo("taskkill.exe",
                        "/PID " + process.Id.ToString(CultureInfo.InvariantCulture) + " /T /F") {
                        UseShellExecute = false, CreateNoWindow = true
                    };
                    using (Process killProc = Process.Start(killer))
                    {
                        if (killProc != null) killProc.WaitForExit(5000);
                    }
                }
                catch { }
                if (!process.HasExited) process.Kill();
            }
            catch { }
        }
    }

    public sealed class SetupStatus
    {
        public int Percent { get; set; }
        public string Message { get; set; }
    }

    public sealed class InstallOptions
    {
        public string Version { get; set; }
        public string AppDir { get; set; }
        public string TempRoot { get; set; }
        public string ModelsDir { get; set; }
        public string[] OptionalModelKeys { get; set; }
    }

    public sealed class OnlineInstallEngine
    {
        public const long MinimumAppFreeBytes = 12L * 1024 * 1024 * 1024;
        public const long MinimumTempFreeBytes = 4L * 1024 * 1024 * 1024;
        public const long HyperSwapOutputBytes = 402742682L;
        private const string BuffaloArchive = "buffalo_l.zip";
        private const string HyperSwapPartB = "hyperswap_1b_256.onnx";
        private const string HyperSwapPartC = "hyperswap_1c_256.onnx";

        private readonly RuntimeManifest runtimeManifest;
        private readonly ModelSelection modelCatalog;
        private readonly Func<Stream> openEmbeddedAppSetup;

        public OnlineInstallEngine(RuntimeManifest runtimeManifest, ModelSelection modelCatalog, Func<Stream> openEmbeddedAppSetup)
        {
            if (runtimeManifest == null) throw new ArgumentNullException("runtimeManifest");
            if (modelCatalog == null) throw new ArgumentNullException("modelCatalog");
            if (openEmbeddedAppSetup == null) throw new ArgumentNullException("openEmbeddedAppSetup");
            this.runtimeManifest = runtimeManifest;
            this.modelCatalog = modelCatalog;
            this.openEmbeddedAppSetup = openEmbeddedAppSetup;
        }

        public async Task RunAsync(InstallOptions options, IProgress<SetupStatus> progress, CancellationToken cancellationToken)
        {
            string appDir = Path.GetFullPath(options.AppDir.Trim());
            string tempRoot = Path.GetFullPath(options.TempRoot.Trim());
            string modelsDir = Path.GetFullPath(options.ModelsDir.Trim());
            string stagingDir = Path.Combine(tempRoot, "RecastOnlineSetup-v" + options.Version);

            List<ModelAsset> selectedModels = modelCatalog.Select(options.OptionalModelKeys);

            // Step 1: Extract & run tiny embedded Recast app setup (~16 MB)
            Report(progress, 2, "Installing Recast app files...");
            string embeddedSetupPath = ExtractEmbeddedAppSetup(stagingDir, options.Version);
            await RunEmbeddedAppInstallerAsync(embeddedSetupPath, appDir, modelsDir, cancellationToken).ConfigureAwait(false);
            cancellationToken.ThrowIfCancellationRequested();

            // Step 2: Download uv, FFmpeg, and all selected AI models in parallel (SHA-256 verified)
            Report(progress, 6, "Downloading runtime tools and selected AI models...");
            string uvZipPath = Path.Combine(stagingDir, runtimeManifest.Uv.Name);
            string ffmpegZipPath = Path.Combine(stagingDir, runtimeManifest.Ffmpeg.Name);

            List<DownloadItem> downloads = new List<DownloadItem> {
                new DownloadItem(runtimeManifest.Uv.Name, runtimeManifest.Uv.Url, uvZipPath,
                    runtimeManifest.Uv.Bytes, runtimeManifest.Uv.Sha256),
                new DownloadItem(runtimeManifest.Ffmpeg.Name, runtimeManifest.Ffmpeg.Url, ffmpegZipPath,
                    runtimeManifest.Ffmpeg.Bytes, runtimeManifest.Ffmpeg.Sha256)
            };
            foreach (ModelAsset asset in selectedModels)
            {
                downloads.Add(new DownloadItem(asset.Path, asset.Url,
                    PathPolicy.ResolveUnder(modelsDir, asset.Path), asset.Bytes, asset.Sha256));
            }

            IProgress<DownloadProgress> dlProgress = new Progress<DownloadProgress>(delegate(DownloadProgress update)
            {
                if (update == null) return;
                int pct = 6;
                if (update.OverallTotal > 0)
                    pct = 6 + (int)Math.Max(0, Math.Min(38, update.OverallReceived * 38.0 / update.OverallTotal));
                Report(progress, pct, "Downloading " + Path.GetFileName(update.Name) + "  ·  "
                    + FormatBytes(update.Received) + " of " + FormatBytes(update.Total));
            });
            using (DownloadCoordinator downloader = new DownloadCoordinator())
                await downloader.DownloadFilesAsync(downloads, 4, cancellationToken, dlProgress).ConfigureAwait(false);

            // Step 3: Extract uv.exe and FFmpeg / FFprobe
            Report(progress, 45, "Extracting uv and FFmpeg...");
            string toolsDir = Path.Combine(stagingDir, "tools");
            Dictionary<string, string> uvFiles = SafeZipExtractor.ExtractLeafFiles(
                uvZipPath, toolsDir, runtimeManifest.Uv.ExtractFiles);
            string uvExe = uvFiles["uv.exe"];

            string binDir = Path.Combine(appDir, "bin");
            SafeZipExtractor.ExtractLeafFiles(ffmpegZipPath, binDir, runtimeManifest.Ffmpeg.ExtractFiles);
            await VerifyFfmpegAsync(binDir, cancellationToken).ConfigureAwait(false);

            // Step 4: Download & install embedded standalone Python 3.12 via uv
            string uvPythonDir = Path.Combine(stagingDir, "uv-python");
            string uvCacheDir = Path.Combine(stagingDir, "uv-cache");
            Directory.CreateDirectory(uvPythonDir);
            Directory.CreateDirectory(uvCacheDir);

            Dictionary<string, string> uvEnv = BuildUvEnvironment(uvPythonDir, uvCacheDir);
            string[] pythonEnvRemovals = new string[] { "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP" };

            string runtimeRoot = Path.Combine(appDir, "runtime", "python");
            string runtimePython = Path.Combine(runtimeRoot, "python.exe");

            if (!await IsHealthyPython312Async(runtimeRoot, cancellationToken).ConfigureAwait(false))
            {
                Report(progress, 49, "Downloading embedded Python " + runtimeManifest.PythonVersion + "...");
                await RunCheckedUvAsync(uvExe, new string[] { "python", "install", runtimeManifest.PythonVersion },
                    stagingDir, uvEnv, pythonEnvRemovals,
                    line => Report(progress, 51, "Python " + runtimeManifest.PythonVersion + ": " + Truncate(line, 90)),
                    cancellationToken).ConfigureAwait(false);

                ProcessRunResult findResult = await RunCheckedUvAsync(uvExe,
                    new string[] { "python", "find", runtimeManifest.PythonVersion },
                    stagingDir, uvEnv, pythonEnvRemovals, null, cancellationToken).ConfigureAwait(false);

                string foundPython = (findResult.StandardOutput ?? "")
                    .Split(new char[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries)
                    .Select(s => s.Trim())
                    .FirstOrDefault(s => !String.IsNullOrWhiteSpace(s));
                if (String.IsNullOrWhiteSpace(foundPython) || !File.Exists(foundPython))
                    throw new IOException("uv did not return a standalone Python " + runtimeManifest.PythonVersion + " interpreter.");

                string pythonSourceRoot = Path.GetDirectoryName(foundPython);
                Report(progress, 54, "Setting up embedded Python runtime...");
                if (Directory.Exists(runtimeRoot)) Directory.Delete(runtimeRoot, true);
                CopyDirectoryRecursive(pythonSourceRoot, runtimeRoot);
                string externallyManaged = Path.Combine(runtimeRoot, "Lib", "EXTERNALLY-MANAGED");
                if (File.Exists(externallyManaged)) File.Delete(externallyManaged);
            }

            if (!await IsHealthyPython312Async(runtimeRoot, cancellationToken).ConfigureAwait(false))
                throw new IOException("The installed Python " + runtimeManifest.PythonVersion + " runtime failed its health check.");

            // Step 5: Install PyTorch + CUDA 12.6
            Report(progress, 58, "Downloading and installing PyTorch + CUDA 12.6 (this may take a few minutes)...");
            List<string> torchArgs = new List<string> {
                "pip", "install", "--python", runtimePython, "--system", "--break-system-packages",
                "--link-mode=copy", "--index-strategy", "unsafe-best-match"
            };
            torchArgs.AddRange(runtimeManifest.TorchPackages);
            torchArgs.Add("--index-url");
            torchArgs.Add(runtimeManifest.TorchIndexUrl);
            torchArgs.Add("--extra-index-url");
            torchArgs.Add(runtimeManifest.PypiIndexUrl);
            await RunCheckedUvAsync(uvExe, torchArgs, appDir, uvEnv, pythonEnvRemovals,
                line => Report(progress, 66, "PyTorch + CUDA: " + Truncate(line, 90)),
                cancellationToken, 2400000).ConfigureAwait(false);

            // Step 6: Install ONNX Runtime GPU, InsightFace, OpenCV, FastAPI & backend packages
            Report(progress, 75, "Downloading and installing ONNX Runtime GPU and Recast libraries...");
            string insightfaceWheelPath = PathPolicy.ResolveUnder(appDir, runtimeManifest.InsightfaceWheel);
            string engineReqPath = PathPolicy.ResolveUnder(appDir, runtimeManifest.EngineRequirements);
            string serverReqPath = PathPolicy.ResolveUnder(appDir, runtimeManifest.ServerRequirements);
            if (!File.Exists(insightfaceWheelPath))
                throw new FileNotFoundException("The bundled InsightFace wheel is missing from the Recast app.", insightfaceWheelPath);
            if (!File.Exists(engineReqPath) || !File.Exists(serverReqPath))
                throw new FileNotFoundException("Recast's Python requirement files are missing from the app folder.");

            List<string> depsArgs = new List<string> {
                "pip", "install", "--python", runtimePython, "--system", "--break-system-packages", "--link-mode=copy",
                insightfaceWheelPath, "numpy>=1.26,<2.0", "-r", engineReqPath, "-r", serverReqPath
            };
            await RunCheckedUvAsync(uvExe, depsArgs, appDir, uvEnv, pythonEnvRemovals,
                line => Report(progress, 81, "Libraries: " + Truncate(line, 90)),
                cancellationToken, 1800000).ConfigureAwait(false);

            // Step 7: Install TensorRT RTX libraries into app\optional\tensorrt-rtx
            Report(progress, 85, "Downloading and installing TensorRT RTX acceleration libraries...");
            string trtTarget = Path.Combine(appDir, "app", "optional", "tensorrt-rtx");
            if (Directory.Exists(trtTarget)) Directory.Delete(trtTarget, true);
            Directory.CreateDirectory(trtTarget);

            List<string> trtArgs = new List<string> {
                "pip", "install", "--python", runtimePython, "--target", trtTarget,
                "--no-deps", "--only-binary=:all:", "--link-mode=copy"
            };
            trtArgs.AddRange(runtimeManifest.TensorrtPackages);
            await RunCheckedUvAsync(uvExe, trtArgs, appDir, uvEnv, pythonEnvRemovals,
                line => Report(progress, 89, "TensorRT RTX: " + Truncate(line, 90)),
                cancellationToken, 1200000).ConfigureAwait(false);

            // Step 8: Ensure MSVC runtime DLLs + verify Python/PyTorch/ONNX/TensorRT + write TensorRT marker
            Report(progress, 92, "Verifying Python, PyTorch, ONNX Runtime, and TensorRT...");
            EnsureMsvcRuntimeDlls(runtimeRoot);
            await VerifyRuntimeAndWriteMarkerAsync(appDir, runtimePython, trtTarget, cancellationToken).ConfigureAwait(false);

            // Step 9: Run offline preflight & verify all model SHA-256 checksums
            Report(progress, 95, "Checking the standard workflow and AI models offline...");
            await RunOfflinePreflightAsync(appDir, modelsDir, cancellationToken).ConfigureAwait(false);
            VerifyOfflineModels(modelsDir, selectedModels);

            // Step 10: Cleanup temporary staging directory
            Report(progress, 99, "Cleaning up temporary setup files...");
            await CleanupStagingAsync(stagingDir, uvExe, uvEnv).ConfigureAwait(false);
            Report(progress, 100, "Recast v" + options.Version + " is installed and ready.");
        }

        private string ExtractEmbeddedAppSetup(string stagingDir, string version)
        {
            Directory.CreateDirectory(stagingDir);
            string markerPath = Path.Combine(stagingDir, ".recast-bootstrapper-cache");
            if (!File.Exists(markerPath))
                File.WriteAllText(markerPath, "Recast online setup cache\r\n", Encoding.ASCII);

            string destination = Path.Combine(stagingDir, "Recast-App-Setup-v" + version + ".exe");
            string partial = destination + ".part";
            if (File.Exists(partial)) File.Delete(partial);
            try
            {
                using (Stream input = openEmbeddedAppSetup())
                {
                    if (input == null)
                        throw new InvalidDataException("The embedded Recast app installer is missing.");
                    using (FileStream output = new FileStream(partial, FileMode.CreateNew, FileAccess.Write, FileShare.None,
                                                               256 * 1024, FileOptions.SequentialScan))
                    {
                        input.CopyTo(output);
                        output.Flush(true);
                    }
                }
                if (File.Exists(destination)) File.Replace(partial, destination, null);
                else File.Move(partial, destination);
            }
            finally
            {
                if (File.Exists(partial)) File.Delete(partial);
            }
            return destination;
        }

        private static async Task RunEmbeddedAppInstallerAsync(string installerExe, string appDir, string modelsDir, CancellationToken cancellationToken)
        {
            string[] args = new string[] {
                "/VERYSILENT",
                "/SUPPRESSMSGBOXES",
                "/NORESTART",
                "/SP-",
                "/BOOTSTRAP=1",
                "/DIR=" + appDir,
                "/MODELDIR=" + modelsDir
            };
            ProcessRunResult result = await ProcessRunner.RunAsync(
                installerExe, args, Path.GetDirectoryName(installerExe), null, null, null, cancellationToken, 600000)
                .ConfigureAwait(false);
            if (result.ExitCode != 0)
                throw new IOException("Recast app installation stopped with installer code "
                    + result.ExitCode.ToString(CultureInfo.InvariantCulture) + ".");

            if (!File.Exists(Path.Combine(appDir, "Recast.exe")))
                throw new IOException("Recast app installation finished without Recast.exe.");

            string dataDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Recast", "data");
            Directory.CreateDirectory(dataDir);
            File.WriteAllText(Path.Combine(dataDir, "models.path"), modelsDir + Environment.NewLine, new UTF8Encoding(false));
            File.WriteAllText(Path.Combine(appDir, "allow-model-downloads.marker"), "1" + Environment.NewLine, new UTF8Encoding(false));
            string oldPicks = Path.Combine(dataDir, "initial-model-picks.txt");
            if (File.Exists(oldPicks)) File.Delete(oldPicks);
        }

        private static async Task VerifyFfmpegAsync(string binDir, CancellationToken cancellationToken)
        {
            string ffmpeg = Path.Combine(binDir, "ffmpeg.exe");
            string ffprobe = Path.Combine(binDir, "ffprobe.exe");
            if (!File.Exists(ffmpeg) || !File.Exists(ffprobe))
                throw new IOException("FFmpeg binaries were not extracted cleanly.");
            ProcessRunResult result = await ProcessRunner.RunAsync(
                ffmpeg, new string[] { "-version" }, binDir, null, null, null, cancellationToken, 60000)
                .ConfigureAwait(false);
            if (result.ExitCode != 0)
                throw new IOException("FFmpeg failed its startup check: " + Tail(result.StandardError + "\n" + result.StandardOutput));
        }

        private static Dictionary<string, string> BuildUvEnvironment(string uvPythonDir, string uvCacheDir)
        {
            return new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase) {
                { "UV_PYTHON_INSTALL_DIR", uvPythonDir },
                { "UV_CACHE_DIR", uvCacheDir },
                { "UV_PYTHON_PREFERENCE", "only-managed" },
                { "UV_NO_PROGRESS", "1" },
                { "PYTHONNOUSERSITE", "1" },
                { "PYTHONUTF8", "1" }
            };
        }

        private static async Task<ProcessRunResult> RunCheckedUvAsync(
            string uvExe,
            IEnumerable<string> args,
            string workingDirectory,
            Dictionary<string, string> env,
            string[] envRemovals,
            Action<string> onLine,
            CancellationToken cancellationToken,
            int timeoutMs = 1200000)
        {
            ProcessRunResult result = await ProcessRunner.RunAsync(
                uvExe, args, workingDirectory, env, envRemovals, onLine, cancellationToken, timeoutMs)
                .ConfigureAwait(false);
            if (result.ExitCode != 0)
                throw new IOException("Runtime installation step failed (exit code "
                    + result.ExitCode.ToString(CultureInfo.InvariantCulture) + "): "
                    + Tail(result.StandardError + "\n" + result.StandardOutput));
            return result;
        }

        private async Task<bool> IsHealthyPython312Async(string runtimeRoot, CancellationToken cancellationToken)
        {
            string python = Path.Combine(runtimeRoot, "python.exe");
            if (!File.Exists(python) || File.Exists(Path.Combine(runtimeRoot, "pyvenv.cfg")))
                return false;
            try
            {
                string[] parts = runtimeManifest.PythonVersion.Split('.');
                string check = "import sys, tkinter; assert sys.version_info[:2] == (" + parts[0] + ", " + parts[1] + "); print(tkinter.TkVersion)";
                Dictionary<string, string> env = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase) {
                    { "PYTHONNOUSERSITE", "1" },
                    { "PYTHONDONTWRITEBYTECODE", "1" }
                };
                ProcessRunResult result = await ProcessRunner.RunAsync(
                    python, new string[] { "-B", "-c", check }, runtimeRoot, env,
                    new string[] { "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP" }, null, cancellationToken, 60000)
                    .ConfigureAwait(false);
                return result.ExitCode == 0;
            }
            catch { return false; }
        }

        private static void EnsureMsvcRuntimeDlls(string runtimeRoot)
        {
            string[] names = new string[] { "vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll" };
            string system32 = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows), "System32");
            string sklearnLibs = Path.Combine(runtimeRoot, "Lib", "site-packages", "sklearn", ".libs");
            foreach (string name in names)
            {
                string dest = Path.Combine(runtimeRoot, name);
                if (File.Exists(dest)) continue;
                string[] candidates = new string[] {
                    Path.Combine(system32, name),
                    Path.Combine(sklearnLibs, name)
                };
                string source = candidates.FirstOrDefault(File.Exists);
                if (!String.IsNullOrEmpty(source))
                    File.Copy(source, dest, true);
            }
        }

        private async Task VerifyRuntimeAndWriteMarkerAsync(string appDir, string runtimePython, string trtTarget, CancellationToken cancellationToken)
        {
            string verifyScript =
                "import json, pathlib, sys\n" +
                "root = pathlib.Path(sys.argv[1])\n" +
                "target = pathlib.Path(sys.argv[2])\n" +
                "sys.path.insert(0, str(root))\n" +
                "import torch, numpy, insightface, onnxruntime, cv2, fastapi, uvicorn, tkinter\n" +
                "from server.setup import TENSORRT_PACKAGES, fingerprint, python_version, tensorrt_satisfied\n" +
                "if not torch.__version__.startswith('2.13.0'):\n" +
                "    raise RuntimeError('Unexpected torch version: ' + torch.__version__)\n" +
                "if not torch.version.cuda:\n" +
                "    raise RuntimeError('PyTorch was installed without CUDA support: ' + torch.__version__)\n" +
                "if not numpy.__version__.startswith('1.'):\n" +
                "    raise RuntimeError('Unexpected numpy version: ' + numpy.__version__)\n" +
                "if insightface.__version__ != '0.7.3':\n" +
                "    raise RuntimeError('Unexpected insightface version: ' + insightface.__version__)\n" +
                "if not tensorrt_satisfied(target):\n" +
                "    raise RuntimeError('TensorRT RTX package verification failed')\n" +
                "marker = {\n" +
                "    'packages': TENSORRT_PACKAGES,\n" +
                "    'python': '" + runtimeManifest.PythonVersion + "',\n" +
                "    'install_mode': 'online-bootstrapper',\n" +
                "    'fingerprint': fingerprint(root, [], (*TENSORRT_PACKAGES, python_version())),\n" +
                "}\n" +
                "(target / '.recast-setup-tensorrt.json').write_text(json.dumps(marker, indent=2) + '\\n', encoding='utf-8')\n" +
                "print('OK', torch.__version__, onnxruntime.__version__)\n";

            Dictionary<string, string> env = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase) {
                { "PYTHONNOUSERSITE", "1" },
                { "PYTHONDONTWRITEBYTECODE", "1" },
                { "PYTHONUTF8", "1" },
                { "NO_ALBUMENTATIONS_UPDATE", "1" }
            };
            string tempScript = Path.Combine(Path.GetTempPath(), "recast-verify-" + Guid.NewGuid().ToString("N") + ".py");
            File.WriteAllText(tempScript, verifyScript, new UTF8Encoding(false));
            try
            {
                ProcessRunResult result = await ProcessRunner.RunAsync(
                    runtimePython, new string[] { "-B", tempScript, appDir, trtTarget }, appDir, env,
                    new string[] { "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP" }, null, cancellationToken, 300000)
                    .ConfigureAwait(false);
                if (result.ExitCode != 0)
                    throw new IOException("Runtime verification failed: " + Tail(result.StandardError + "\n" + result.StandardOutput));
            }
            finally
            {
                try { if (File.Exists(tempScript)) File.Delete(tempScript); } catch { }
            }
        }

        private static async Task RunOfflinePreflightAsync(string appDir, string modelsDir, CancellationToken cancellationToken)
        {
            string python = Path.Combine(appDir, "runtime", "python", "python.exe");
            string appCode = Path.Combine(appDir, "app");
            string bin = Path.Combine(appDir, "bin");
            string dataDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Recast", "data");

            Dictionary<string, string> env = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase) {
                { "PYTHONNOUSERSITE", "1" },
                { "PYTHONDONTWRITEBYTECODE", "1" },
                { "PYTHONUTF8", "1" },
                { "PYTHONPATH", appCode },
                { "RECAST_STANDALONE", "1" },
                { "RECAST_OFFLINE", "1" },
                { "RECAST_MODELS_DIR", modelsDir },
                { "RECAST_CLIP_CACHE_DIR", Path.Combine(modelsDir, "CLIP") },
                { "RECAST_DATA", dataDir },
                { "RECAST_FFMPEG_DIR", bin },
                { "NO_ALBUMENTATIONS_UPDATE", "1" },
                { "PATH", bin + Path.PathSeparator + (Environment.GetEnvironmentVariable("PATH") ?? "") }
            };

            ProcessRunResult result = await ProcessRunner.RunAsync(
                python,
                new string[] { "-B", "-c", "from roop.core import pre_check; raise SystemExit(0 if pre_check() else 1)" },
                appDir, env, new string[] { "PYTHONHOME", "PYTHONSTARTUP" }, null, cancellationToken, 600000)
                .ConfigureAwait(false);
            if (result.ExitCode != 0)
                throw new IOException("Recast's standard model check failed while offline. "
                    + Tail(result.StandardError + Environment.NewLine + result.StandardOutput));
        }

        private void VerifyOfflineModels(string modelsDir, List<ModelAsset> selected)
        {
            foreach (ModelAsset expected in modelCatalog.PostInstall)
            {
                string path = PathPolicy.ResolveUnder(modelsDir, expected.Path);
                if (!Integrity.IsValidFile(path, expected.Bytes, expected.Sha256))
                    throw new InvalidDataException("A prepared default model failed its offline checksum check: " + expected.Path);
            }

            HashSet<string> consumed = new HashSet<string>(StringComparer.OrdinalIgnoreCase) {
                BuffaloArchive, HyperSwapPartB, HyperSwapPartC
            };
            foreach (ModelAsset asset in selected)
            {
                if (consumed.Contains(asset.Path)) continue;
                string path = PathPolicy.ResolveUnder(modelsDir, asset.Path);
                if (!Integrity.IsValidFile(path, asset.Bytes, asset.Sha256))
                    throw new InvalidDataException("A selected model did not pass its offline checksum check: " + asset.Path);
            }
        }

        private static async Task CleanupStagingAsync(string stagingDir, string uvExe, Dictionary<string, string> uvEnv)
        {
            try
            {
                if (!String.IsNullOrWhiteSpace(uvExe) && File.Exists(uvExe))
                {
                    await ProcessRunner.RunAsync(uvExe, new string[] { "cache", "clean" },
                        Path.GetTempPath(), uvEnv, null, null, CancellationToken.None, 120000).ConfigureAwait(false);
                }
            }
            catch { }
            try
            {
                if (Directory.Exists(stagingDir))
                {
                    string full = Path.GetFullPath(stagingDir);
                    string longPath = full.StartsWith(@"\\?\", StringComparison.Ordinal) ? full : @"\\?\" + full;
                    await ProcessRunner.RunAsync("cmd.exe", new string[] { "/c", "rd", "/s", "/q", longPath },
                        Path.GetTempPath(), null, null, null, CancellationToken.None, 120000).ConfigureAwait(false);
                }
            }
            catch { }
            try
            {
                if (Directory.Exists(stagingDir))
                    Directory.Delete(stagingDir, true);
            }
            catch { }
        }

        private static void CopyDirectoryRecursive(string sourceDir, string destinationDir)
        {
            Directory.CreateDirectory(destinationDir);
            foreach (string file in Directory.GetFiles(sourceDir))
            {
                string destFile = Path.Combine(destinationDir, Path.GetFileName(file));
                File.Copy(file, destFile, true);
            }
            foreach (string dir in Directory.GetDirectories(sourceDir))
            {
                string destSubDir = Path.Combine(destinationDir, Path.GetFileName(dir));
                CopyDirectoryRecursive(dir, destSubDir);
            }
        }

        private static void Report(IProgress<SetupStatus> progress, int percent, string message)
        {
            if (progress != null)
                progress.Report(new SetupStatus {
                    Percent = Math.Max(0, Math.Min(100, percent)),
                    Message = message
                });
        }

        public static string FormatBytes(long bytes)
        {
            string[] units = new string[] { "B", "KiB", "MiB", "GiB", "TiB" };
            double value = Math.Max(0, bytes);
            int index = 0;
            while (value >= 1024 && index < units.Length - 1) { value /= 1024; index++; }
            return value.ToString(index == 0 ? "N0" : "N1", CultureInfo.InvariantCulture) + " " + units[index];
        }

        private static string Truncate(string text, int max)
        {
            if (String.IsNullOrEmpty(text) || text.Length <= max) return text;
            return text.Substring(0, max - 1) + "...";
        }

        private static string Tail(string text)
        {
            if (String.IsNullOrWhiteSpace(text)) return "Check that the selected folders have enough space and internet access.";
            string[] lines = text.Split(new char[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries);
            string result = String.Join(" ", lines.Skip(Math.Max(0, lines.Length - 4)));
            return result.Length > 420 ? result.Substring(result.Length - 420) : result;
        }
    }
}
