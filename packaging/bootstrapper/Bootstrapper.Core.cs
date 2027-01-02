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
using System.Net.Http.Headers;
using System.Net.NetworkInformation;
using System.Runtime.InteropServices;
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
        internal static string Folder(string value)
        {
            string text = value.Trim().Trim('"').Replace('/', '\\');
            string root = Path.GetPathRoot(text);
            if (String.IsNullOrEmpty(root) || root.Length < 3 ||
                (root.StartsWith(@"\\") && root.Trim('\\').Split('\\').Length != 2))
                throw new ArgumentException("An absolute folder path is required.");
            string full = Path.GetFullPath(text);
            string trimmed = full.TrimEnd('\\');
            return trimmed.Length <= Path.GetPathRoot(full).Length ? full : trimmed;
        }

        internal static bool IsLegacyModels(string app, string models)
        {
            return String.Equals(Path.Combine(app, "app", "models"), models, StringComparison.OrdinalIgnoreCase)
                && Directory.Exists(models);
        }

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
            return IsValidFile(path, expectedBytes, expectedSha256, CancellationToken.None);
        }

        internal static bool IsValidFile(string path, long expectedBytes, string expectedSha256,
                                         CancellationToken token, Action<long> progress = null)
        {
            token.ThrowIfCancellationRequested();
            if (String.IsNullOrWhiteSpace(path) || expectedBytes <= 0 || !IsSha256(expectedSha256)) return false;
            FileInfo info;
            try { info = new FileInfo(path); if (!info.Exists || info.Length != expectedBytes) return false; }
            catch (IOException) { return false; }
            catch (UnauthorizedAccessException) { return false; }

            byte[] expected = HexBytes(expectedSha256);
            using (FileStream source = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read))
            using (SHA256 sha = SHA256.Create())
            {
                byte[] buffer = new byte[256 * 1024];
                int count;
                while ((count = source.Read(buffer, 0, buffer.Length)) > 0)
                {
                    token.ThrowIfCancellationRequested();
                    sha.TransformBlock(buffer, 0, count, null, 0);
                    if (progress != null) progress(source.Position);
                }
                token.ThrowIfCancellationRequested();
                sha.TransformFinalBlock(buffer, 0, 0);
                byte[] actual = sha.Hash;
                int difference = actual.Length ^ expected.Length;
                for (int index = 0; index < actual.Length && index < expected.Length; index++)
                    difference |= actual[index] ^ expected[index];
                return difference == 0;
            }
        }

        internal static void Promote(string partial, string destination, CancellationToken token)
        {
            for (int attempt = 0; ; attempt++)
            {
                token.ThrowIfCancellationRequested();
                try
                {
                    if (File.Exists(destination)) File.Replace(partial, destination, null);
                    else File.Move(partial, destination);
                    return;
                }
                catch (Exception error)
                {
                    // Antivirus scanners briefly hold new executables without delete sharing.
                    int code = error.HResult & 0xffff;
                    if (attempt >= 5 || (code != 5 && code != 32 && code != 33)) throw;
                    token.WaitHandle.WaitOne(100 * (attempt + 1));
                }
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
        internal static void CopyStream(Stream input, Stream output, CancellationToken token)
        {
            byte[] buffer = new byte[256 * 1024];
            int count;
            while ((count = input.Read(buffer, 0, buffer.Length)) != 0)
            {
                token.ThrowIfCancellationRequested();
                output.Write(buffer, 0, count);
            }
            token.ThrowIfCancellationRequested();
        }

        public static Dictionary<string, string> ExtractLeafFiles(string zipPath, string destinationDir, IEnumerable<string> requestedFileNames,
                                                                   CancellationToken token = default(CancellationToken))
        {
            token.ThrowIfCancellationRequested();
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
                            CopyStream(input, output, token);
                            output.Flush(true);
                        }
                        Integrity.Promote(partial, destination, token);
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
        public ItemState State;
        public string Error;
        public string Retry;
        public double BytesPerSecond;
    }

    // Sample deltas on a monotonic clock. A resumed prefix or a cache hit is never bandwidth.
    internal sealed class TransferRate
    {
        private double previous;
        private double lastTraffic;
        internal double Value { get; private set; }

        internal TransferRate(double now) { previous = lastTraffic = now; }

        internal bool Ready(double now) { return now - previous >= 0.2; }

        internal void Sample(long bytes, double now)
        {
            double elapsed = now - previous;
            if (elapsed <= 0) return;
            previous = now;
            if (bytes > 0) lastTraffic = now;
            double weight = Value == 0 ? 1 : 1 - Math.Exp(-elapsed / 1.5);
            Value = now - lastTraffic >= 2 ? 0 : Value + weight * (bytes / elapsed - Value);
        }
    }

    public sealed class DownloadCoordinator : IDisposable
    {
        private readonly HttpClient publicClient;
        private readonly bool ownsClient;
        internal int IdleTimeoutMs = 60000;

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
            if (list.Any(item => item == null || String.IsNullOrWhiteSpace(item.Name)
                || item.Size <= 0 || !Integrity.IsSha256(item.Sha256)))
                throw new InvalidDataException("The download manifest contains an invalid asset.");
            if (list.SelectMany(item => new[] { Path.GetFullPath(item.Destination), Path.GetFullPath(item.Destination) + ".part" })
                .Distinct(StringComparer.OrdinalIgnoreCase).Count() != list.Count * 2)
                throw new InvalidDataException("Two downloads use the same destination path.");
            return DownloadAllAsync(list, maxConcurrency, cancellationToken, progress);
        }

        // Serialize transitions and timer samples. Progress<T> posts asynchronously, so the
        // engine implements IProgress directly to keep the last update ahead of the next stage.
        private sealed class Transfer
        {
            internal DownloadItem Item;
            internal long Received;
            internal long NetworkBytes;
            internal ItemState State;
            internal TransferRate Rate;
        }

        private async Task DownloadAllAsync(List<DownloadItem> items, int maxConcurrency,
                                            CancellationToken cancellationToken, IProgress<DownloadProgress> progress)
        {
            long total = items.Sum(item => item.Size);
            Transfer[] transfers = items.Select(item => new Transfer { Item = item }).ToArray();
            Stopwatch clock = Stopwatch.StartNew();
            using (var stop = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken))
            using (var gate = new SemaphoreSlim(maxConcurrency))
            {
                Action<Transfer, ItemState, long, string> report = delegate(Transfer t, ItemState state, long bytes, string detail)
                {
                    lock (transfers)
                    {
                        if (state == ItemState.Downloading && t.State != state)
                        {
                            t.Rate = new TransferRate(clock.Elapsed.TotalSeconds);
                            t.NetworkBytes = 0;
                        }
                        t.State = state;
                        t.Received = bytes;
                        if (progress != null)
                            progress.Report(new DownloadProgress {
                                Name = t.Item.Name, Total = t.Item.Size, Received = bytes, State = state,
                                OverallReceived = transfers.Sum(x => x.Received), OverallTotal = total,
                                BytesPerSecond = state == ItemState.Downloading ? t.Rate.Value : 0,
                                Error = state == ItemState.Failed ? detail : null,
                                Retry = state == ItemState.Downloading ? detail : null
                            });
                    }
                };

                Task workers = Task.WhenAll(transfers.Select(t => Task.Run(async delegate
                {
                    await gate.WaitAsync(stop.Token).ConfigureAwait(false);
                    try
                    {
                        await DownloadOneAsync(t.Item, stop.Token,
                            (state, bytes, detail) => report(t, state, bytes, detail),
                            delegate(int count)
                            {
                                lock (transfers) { t.NetworkBytes += count; t.Received += count; }
                            }).ConfigureAwait(false);
                    }
                    catch (Exception error)
                    {
                        if (stop.IsCancellationRequested)
                        {
                            // Stopped by the person or by another file's failure. The prefix is kept, so this is not a failed transfer.
                            report(t, ItemState.Queued, t.Received, null);
                            stop.Token.ThrowIfCancellationRequested();
                        }
                        report(t, ItemState.Failed, t.Received, Describe(error));
                        stop.Cancel();
                        throw;
                    }
                    finally { gate.Release(); }
                })));
                while (await Task.WhenAny(workers, Task.Delay(250)).ConfigureAwait(false) != workers)
                {
                    lock (transfers)
                    {
                        foreach (Transfer t in transfers.Where(x => x.State == ItemState.Downloading))
                        {
                            if (!t.Rate.Ready(clock.Elapsed.TotalSeconds)) continue;
                            t.Rate.Sample(t.NetworkBytes, clock.Elapsed.TotalSeconds);
                            t.NetworkBytes = 0;
                            report(t, t.State, t.Received, null);
                        }
                    }
                }
                await workers.ConfigureAwait(false);
                cancellationToken.ThrowIfCancellationRequested();
            }
        }

        private async Task DownloadOneAsync(DownloadItem item, CancellationToken token,
                                            Action<ItemState, long, string> report, Action<int> received)
        {
            string destination = Path.GetFullPath(item.Destination);
            Directory.CreateDirectory(Path.GetDirectoryName(destination));
            string partial = destination + ".part";
            if (File.Exists(destination))
            {
                report(ItemState.Verifying, 0, null);
                if (Integrity.IsValidFile(destination, item.Size, item.Sha256, token))
                {
                    File.Delete(partial);
                    report(ItemState.Skipped, item.Size, null);
                    return;
                }
            }

            string retry = null;
            for (int attempt = 1; ; attempt++)
            {
                token.ThrowIfCancellationRequested();
                long offset = File.Exists(partial) ? new FileInfo(partial).Length : 0;
                if (offset > item.Size) { File.Delete(partial); offset = 0; }
                try
                {
                    if (offset < item.Size)
                    {
                        report(ItemState.Downloading, offset, retry);
                        await FetchAsync(item, partial, offset, token, report, received).ConfigureAwait(false);
                    }
                    report(ItemState.Verifying, item.Size, null);
                    if (!Integrity.IsValidFile(partial, item.Size, item.Sha256, token))
                    {
                        File.Delete(partial);
                        throw new InvalidDataException(item.Name + " failed its SHA-256 check.");
                    }
                    token.ThrowIfCancellationRequested();
                    Integrity.Promote(partial, destination, token);
                    report(ItemState.Done, item.Size, null);
                    return;
                }
                catch (Exception error)
                {
                    token.ThrowIfCancellationRequested();
                    // Preserve short prefixes for the next request, including across setup runs.
                    // Invalid ranges, oversized bodies and digest mismatches require a fresh GET.
                    if (error is InvalidDataException) File.Delete(partial);
                    if (attempt >= 3 || !(error is InvalidDataException || error is HttpRequestException
                        || error is IOException || error is TimeoutException || error is OperationCanceledException)
                        || (error.HResult & 0xffff) == 112) throw;
                    retry = "Retrying " + item.Name + " (" + (attempt + 1) + "/3). " + Describe(error);
                }
                await Task.Delay(500 * attempt, token).ConfigureAwait(false);
            }
        }

        private async Task FetchAsync(DownloadItem item, string partial, long offset, CancellationToken token,
                                      Action<ItemState, long, string> report, Action<int> received)
        {
            Uri origin = new Uri(item.Url, UriKind.Absolute);
            Uri current = origin;
            HashSet<string> visited = new HashSet<string>(StringComparer.OrdinalIgnoreCase) { origin.AbsoluteUri };
            int redirects = 0;
            using (var timeout = CancellationTokenSource.CreateLinkedTokenSource(token))
            {
                timeout.CancelAfter(IdleTimeoutMs);
                try
                {
                    while (true)
                    {
                        using (var request = new HttpRequestMessage(HttpMethod.Get, current))
                        {
                            if (offset > 0) request.Headers.Range = new RangeHeaderValue(offset, null);
                            using (HttpResponseMessage response = await publicClient.SendAsync(request,
                                HttpCompletionOption.ResponseHeadersRead, timeout.Token).ConfigureAwait(false))
                            using (timeout.Token.Register(response.Dispose))
                            {
                                int code = (int)response.StatusCode;
                                if (code == 301 || code == 302 || code == 303 || code == 307 || code == 308)
                                {
                                    Uri target = response.Headers.Location;
                                    if (redirects >= 8 || target == null)
                                        throw new WebException("The download returned an invalid or excessive redirect chain.");
                                    if (!target.IsAbsoluteUri) target = new Uri(current, target);
                                    if (!IsAllowedRedirect(target) || !visited.Add(target.AbsoluteUri))
                                        throw new WebException("The download redirected to an untrusted URL.");
                                    current = target;
                                    redirects++;
                                    timeout.CancelAfter(IdleTimeoutMs);
                                    continue;
                                }

                                if (response.StatusCode == HttpStatusCode.PartialContent)
                                {
                                    ContentRangeHeaderValue range = response.Content.Headers.ContentRange;
                                    if (range == null || range.Unit != "bytes" || range.From != offset
                                        || range.To != item.Size - 1 || range.Length != item.Size)
                                        throw new InvalidDataException("Invalid byte range for " + item.Name + ".");
                                }
                                else if (response.StatusCode == HttpStatusCode.OK)
                                {
                                    // Some hosts ignore Range and send the complete payload.
                                    if (offset != 0) report(ItemState.Downloading, 0, "Restarting " + item.Name + " from the beginning.");
                                    offset = 0;
                                }
                                else
                                {
                                    string message = item.Name + " download failed (HTTP " + code + ").";
                                    if (code == 407) throw new WebException(item.Name + " download was refused by the network proxy (HTTP 407). "
                                        + "Check the proxy settings in Windows, then try again.");
                                    if (code == 416) throw new InvalidDataException(message);
                                    if (code == 408 || code == 429 || code >= 500) throw new HttpRequestException(message);
                                    throw new WebException(message);
                                }
                                if (response.Content.Headers.ContentLength > item.Size - offset)
                                    throw new InvalidDataException(item.Name + " exceeds its expected size.");
                                using (Stream input = await response.Content.ReadAsStreamAsync().ConfigureAwait(false))
                                using (FileStream output = new FileStream(partial, offset == 0 ? FileMode.Create : FileMode.Append,
                                    FileAccess.Write, FileShare.None, 256 * 1024, FileOptions.SequentialScan))
                                {
                                    if (output.Length != offset) throw new IOException("Partial file changed while downloading " + item.Name + ".");
                                    byte[] buffer = new byte[256 * 1024];
                                    long copied = offset;
                                    while (true)
                                    {
                                        timeout.CancelAfter(IdleTimeoutMs);
                                        int count = await input.ReadAsync(buffer, 0, buffer.Length, timeout.Token).ConfigureAwait(false);
                                        timeout.CancelAfter(Timeout.Infinite);
                                        token.ThrowIfCancellationRequested();
                                        if (count == 0) break;
                                        copied += count;
                                        if (copied > item.Size) throw new InvalidDataException(item.Name + " exceeds its expected size.");
                                        await output.WriteAsync(buffer, 0, count, token).ConfigureAwait(false);
                                        received(count);
                                    }
                                    if (copied != item.Size) throw new IOException(item.Name + " ended before all bytes arrived.");
                                    output.Flush(true);
                                }
                                return;
                            }
                        }
                    }
                }
                catch (Exception)
                {
                    token.ThrowIfCancellationRequested();
                    if (timeout.IsCancellationRequested) throw new TimeoutException("Download stalled for " + item.Name + ".");
                    throw;
                }
            }
        }

        // The hosts behind a download change by region and over time, and SHA-256 decides what is accepted.
        private static bool IsAllowedRedirect(Uri target)
        {
            return target.Scheme == Uri.UriSchemeHttps && String.IsNullOrEmpty(target.UserInfo);
        }

        // The outer message of an HttpRequestException is generic ("An error occurred while sending the request.");
        // the DNS or socket cause sits in the inner exceptions.
        internal static string Describe(Exception error)
        {
            if (error.InnerException == null) return error.Message;
            string root = error.GetBaseException().Message;
            return String.IsNullOrWhiteSpace(root) ? error.Message : error.Message + " " + root;
        }

        private static HttpClient CreatePublicClient()
        {
            // Windows-integrated proxies (NTLM, Kerberos) answer 407 until the signed-in user's credentials are offered.
            HttpClientHandler handler = new HttpClientHandler {
                AllowAutoRedirect = false, MaxConnectionsPerServer = 8,
                DefaultProxyCredentials = CredentialCache.DefaultCredentials
            };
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
            cancellationToken.ThrowIfCancellationRequested();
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

                Exception callbackError = null;
                Action<string> forward = delegate(string line)
                {
                    lock (sync)
                    {
                        if (onOutputLine == null || callbackError != null) return;
                        try { onOutputLine(line); }
                        catch (Exception error) { callbackError = error; }
                    }
                };
                // Framework pipe handles can block a ReadLineAsync caller before the second
                // reader starts. Give each stream its own pump and bound the EOF wait too
                // (a child can outlive the process while holding its pipe handles open).
                Task readOut = Drain(process.StandardOutput, stdout, forward);
                Task readErr = Drain(process.StandardError, stderr, forward);
                Task drained = Task.WhenAll(readOut, readErr);
                // A grandchild can keep a pipe alive beyond the timeout. Suppress
                // further callback delivery once this run has returned.
                try
                {
                    Stopwatch clock = Stopwatch.StartNew();
                    await Task.Run(delegate
                    {
                        while (!process.WaitForExit(100))
                        {
                            if (cancellationToken.IsCancellationRequested || (timeoutMs >= 0 && clock.ElapsedMilliseconds >= timeoutMs))
                            {
                                KillTree(process);
                                cancellationToken.ThrowIfCancellationRequested();
                                throw new TimeoutException(Path.GetFileName(fileName) + " timed out.");
                            }
                        }
                    }).ConfigureAwait(false);
                    int remaining = timeoutMs < 0 ? 5000 : (int)Math.Max(0, Math.Min(5000, timeoutMs - clock.ElapsedMilliseconds));
                    if (await Task.WhenAny(drained, Task.Delay(remaining, cancellationToken)).ConfigureAwait(false) != drained)
                    {
                        cancellationToken.ThrowIfCancellationRequested();
                        throw new TimeoutException("Timed out reading output from " + Path.GetFileName(fileName) + ".");
                    }
                    await drained.ConfigureAwait(false);
                    if (callbackError != null) throw new IOException("Failed to report process output.", callbackError);
                    cancellationToken.ThrowIfCancellationRequested();
                    return new ProcessRunResult {
                        ExitCode = process.ExitCode,
                        StandardOutput = stdout.ToString(),
                        StandardError = stderr.ToString()
                    };
                }
                finally { lock (sync) onOutputLine = null; }
            }
        }

        private static Task Drain(StreamReader reader, StringBuilder buffer, Action<string> forward)
        {
            return Task.Factory.StartNew(delegate
            {
                string line;
                while ((line = reader.ReadLine()) != null)
                {
                    buffer.AppendLine(line);
                    // Keep the tail, where uv and Python put the cause of a failure.
                    if (buffer.Length > 128 * 1024) buffer.Remove(0, buffer.Length - 96 * 1024);
                    if (!String.IsNullOrWhiteSpace(line)) forward(line);
                }
            }, CancellationToken.None, TaskCreationOptions.LongRunning, TaskScheduler.Default);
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
                    ProcessStartInfo killer = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "taskkill.exe"),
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

    public enum ItemState { Queued, Downloading, Verifying, Done, Failed, Skipped }

    public sealed class ItemProgress
    {
        public string Id;
        public string DisplayName;
        public string Kind;
        public long ReceivedBytes;
        public long TotalBytes;
        public double BytesPerSecond;
        public ItemState State;
        public string Error;

        internal ItemProgress Snapshot() { return (ItemProgress)MemberwiseClone(); }
    }

    public sealed class StageInfo
    {
        public string Id;
        public string Title;
    }

    public sealed class SetupStatus
    {
        public int Percent { get; set; }
        public string Message { get; set; }
        public string StageId;
        public int StagePercent = -1;
        public ItemProgress Item;
        public double BytesPerSecond;
        public long DownloadedBytes;
        public long DownloadTotalBytes;
        public long EtaSeconds = -1;
        public string LogLine;
    }

    public sealed class InstallOptions
    {
        public string Version { get; set; }
        public string AppDir { get; set; }
        public string TempRoot { get; set; }
        public string ModelsDir { get; set; }
        public string[] OptionalModelKeys { get; set; }
        public bool DesktopShortcut { get; set; }
    }

    // uv redirects a pair of lines per wheel ("Downloading torch (2.4GiB)",
    // " Downloaded torch"). The sizes are rounded and there is no byte stream.
    // Sample host traffic only during these intervals. Never assign that traffic
    // to an individual wheel, include it in verified file totals or predict an ETA.
    internal sealed class AdapterTraffic
    {
        private readonly Dictionary<string, long> counters = new Dictionary<string, long>();

        internal long ReadDelta()
        {
            long bytes = 0;
            try
            {
                foreach (NetworkInterface adapter in NetworkInterface.GetAllNetworkInterfaces())
                {
                    if (adapter.OperationalStatus != OperationalStatus.Up ||
                        adapter.NetworkInterfaceType == NetworkInterfaceType.Loopback ||
                        adapter.NetworkInterfaceType == NetworkInterfaceType.Tunnel) continue;
                    long value = adapter.GetIPStatistics().BytesReceived;
                    long previous;
                    if (counters.TryGetValue(adapter.Id, out previous) && value > previous)
                        bytes += value - previous;
                    counters[adapter.Id] = value;
                }
            }
            catch (System.ComponentModel.Win32Exception) { counters.Clear(); }
            catch (NotSupportedException) { counters.Clear(); }
            return bytes;
        }
    }

    internal sealed class InstallProgress : IProgress<DownloadProgress>
    {
        private readonly IProgress<SetupStatus> sink;
        private readonly TextWriter log;
        private readonly Dictionary<string, ItemProgress> items;
        private readonly IList<StageInfo> stages = OnlineInstallEngine.Stages;
        private readonly object sync = new object();
        private readonly Stopwatch clock = Stopwatch.StartNew();
        private readonly long downloadTotal;
        private readonly long runtimeEstimate;
        private readonly long verifyWeight;
        private long downloaded;
        private long prepared;
        private double completedBudget;
        private double stageBudget;
        private long adapterBytes;
        private long activeSize;
        private TransferRate rate;
        internal Func<long> ReadTraffic;
        private string stage;
        private int stageIndex;
        private string message;
        private double fraction;
        private int percent;
        private const long LocalStep = 16L * 1024 * 1024;

        internal InstallProgress(IEnumerable<ItemProgress> plan, long estimatedBytes, IProgress<SetupStatus> sink, TextWriter log)
        {
            this.sink = sink;
            this.log = log;
            items = plan.ToDictionary(item => item.Id, StringComparer.OrdinalIgnoreCase);
            downloadTotal = items.Values.Sum(item => item.TotalBytes);
            runtimeEstimate = estimatedBytes;
            // Hashing local files costs much less time per byte than network transfers.
            verifyWeight = downloadTotal / 16;
        }

        internal void Begin(string id, string text)
        {
            lock (sync)
            {
                // Divide the runtime estimate by the relative sizes of the Python,
                // CUDA, library and TensorRT payloads. These weights never count
                // as received bytes or contribute to the network speed.
                double share = id == "python" ? 0.03 : id == "pytorch" ? 0.78 :
                    id == "libraries" ? 0.12 : id == "tensorrt" ? 0.07 : 0;
                stageBudget = runtimeEstimate * share;
                prepared = 0;
                stage = id;
                stageIndex = stages.ToList().FindIndex(info => info.Id == id);
                message = text;
                fraction = -1;
                Publish(null, text);
            }
        }

        internal void Local(double part, string text)
        {
            lock (sync)
            {
                message = text;
                fraction = part;
                Publish(null, null);
            }
        }

        internal void Line(string line)
        {
            lock (sync) Publish(null, line);
        }

        public void Report(DownloadProgress update)
        {
            lock (sync)
            {
                ItemProgress item = items[update.Name];
                bool changed = item.State != update.State;
                item.State = update.State;
                item.ReceivedBytes = update.Received;
                item.BytesPerSecond = update.BytesPerSecond;
                item.Error = update.Error;
                downloaded = items.Values.Where(i => i.Kind != "runtime").Sum(i => i.ReceivedBytes);
                fraction = downloadTotal == 0 ? 1 : (double)downloaded / downloadTotal;
                message = item.State == ItemState.Downloading ? "Downloading " + item.DisplayName :
                    item.State == ItemState.Verifying ? "Checking SHA-256 for " + item.DisplayName :
                    item.DisplayName + " - " + item.State;
                Publish(item, update.Retry ?? (changed ? message + (item.Error == null ? "" : " - " + item.Error) : null));
            }
        }

        internal static ItemProgress Package(string stage, string spec)
        {
            string name = Regex.Match(spec, @"^[\w.-]+").Value.ToLowerInvariant().Replace('_', '-');
            if (stage == "python") name = "python";
            string title = name == "torch" ? "PyTorch" : name == "python" ? "Python" :
                name == "numpy" ? "NumPy" : name.Replace("tensorrt-rtx", "TensorRT RTX");
            return new ItemProgress { Kind = "runtime", Id = stage + "/" + name, DisplayName = title };
        }

        private static readonly Regex UvDownload = new Regex(
            @"^\s*(Downloading|Downloaded|Fetching|Fetched)\s+([\w.-]+)(?:\s+\(download\))?(?:\s+\(([\d.]+)\s*([KMGT]?i?B)\))?",
            RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

        private static readonly Regex UvInstalled = new Regex(@"^\s*[+~]\s+([\w.-]+)==\S+", RegexOptions.CultureInvariant);

        internal void UvLine(string line)
        {
            lock (sync)
            {
                // uv also lists installations without a transfer (small or cached wheels).
                Match installed = UvInstalled.Match(line);
                if (installed.Success)
                {
                    ItemProgress nextPackage = Package(stage, installed.Groups[1].Value);
                    ItemProgress package;
                    if (!items.TryGetValue(nextPackage.Id, out package)) items.Add(nextPackage.Id, package = nextPackage);
                    package.State = ItemState.Done;
                    package.ReceivedBytes = package.TotalBytes;
                    Publish(package, line);
                    return;
                }
                Match match = UvDownload.Match(line);
                if (!match.Success)
                {
                    Publish(null, line);
                    return;
                }
                string name = match.Groups[2].Value;
                if (name.EndsWith(".whl", StringComparison.OrdinalIgnoreCase)) name = name.Split('-')[0];
                ItemProgress next = Package(stage, name);
                ItemProgress item;
                if (!items.TryGetValue(next.Id, out item)) items.Add(next.Id, item = next);
                bool done = match.Groups[1].Value.EndsWith("ed", StringComparison.OrdinalIgnoreCase);
                ItemState state = done ? ItemState.Verifying : ItemState.Downloading;
                if (item.State == state) { Publish(null, line); return; }

                if (!done && rate == null)
                {
                    if (ReadTraffic == null) ReadTraffic = new AdapterTraffic().ReadDelta;
                    ReadTraffic();
                    rate = new TransferRate(clock.Elapsed.TotalSeconds);
                    adapterBytes = 0;
                }
                // Use uv sizes for work weighting and the completed size label. Keep bars
                // indeterminate until uv has actually completed the wheel download.
                double value;
                if (Double.TryParse(match.Groups[3].Value, NumberStyles.Float, CultureInfo.InvariantCulture, out value))
                {
                    string unit = match.Groups[4].Value.ToUpperInvariant();
                    int power = "BKMGT".IndexOf(unit[0]);
                    item.TotalBytes = (long)(value * Math.Pow(unit.Contains("I") ? 1024 : 1000, power));
                }
                item.State = state;
                if (done)
                {
                    item.ReceivedBytes = item.TotalBytes;
                    prepared += item.TotalBytes;
                    adapterBytes = Math.Max(0, adapterBytes - item.TotalBytes);
                }
                activeSize = items.Values.Where(i => i.State == ItemState.Downloading).Sum(i => i.TotalBytes);
                if (done && !items.Values.Any(i => i.State == ItemState.Downloading))
                {
                    rate = null;
                    adapterBytes = 0;
                }
                Publish(item, line);
            }
        }

        internal void SampleTraffic()
        {
            lock (sync)
            {
                if (rate == null || !rate.Ready(clock.Elapsed.TotalSeconds)) return;
                long delta = ReadTraffic();
                rate.Sample(delta, clock.Elapsed.TotalSeconds);
                adapterBytes += delta;
                Publish(null, null);
            }
        }

        internal void FinishPackages(string error)
        {
            lock (sync)
            {
                rate = null;
                adapterBytes = activeSize = 0;
                if (error == null)
                {
                    completedBudget += stageBudget;
                    stageBudget = 0;
                    fraction = 1;
                }
                foreach (ItemProgress item in items.Values.Where(i => i.Kind == "runtime" &&
                    i.Id.StartsWith(stage + "/", StringComparison.Ordinal)))
                {
                    if (item.State == ItemState.Done || (error != null && item.State == ItemState.Queued)) continue;
                    if (error == null && item.State == ItemState.Downloading)
                    {
                        item.ReceivedBytes = item.TotalBytes;
                        prepared += item.TotalBytes;
                    }
                    item.State = error != null ? ItemState.Failed :
                        item.State == ItemState.Queued ? ItemState.Skipped : ItemState.Done;
                    item.Error = error;
                    Publish(item, null);
                }
                if (error == null) Publish(null, null);
            }
        }

        internal void Finish(string text)
        {
            lock (sync)
            {
                fraction = 1;
                percent = 100;
                message = text;
                Publish(null, text);
            }
        }

        private void Publish(ItemProgress item, string line)
        {
            // One small checkpoint per local operation, plus manifest byte budgets.
            // Runtime work is estimated from uv's announced sizes. Cap live adapter
            // traffic at the aggregate announced size. Only success can reach 100%.
            double local = Math.Max(0, fraction);
            double runtime = completedBudget;
            if (stageBudget > 0)
                runtime += stageBudget * (prepared + Math.Min(activeSize, adapterBytes))
                    / Math.Max(stageBudget, prepared + activeSize);
            double verified = stage == "cleanup" ? verifyWeight : stage == "verify" ? local * verifyWeight : 0;
            double work = downloaded + runtime + verified + (stageIndex + local) * LocalStep;
            double total = downloadTotal + runtimeEstimate + verifyWeight + stages.Count * LocalStep;
            percent = Math.Max(percent, Math.Min(99, (int)(100 * work / total)));
            double speed = stage == "downloads" ? items.Values.Sum(i => i.BytesPerSecond) : rate == null ? 0 : rate.Value;
            if (line != null)
            {
                log.WriteLine("[{0:yyyy-MM-dd HH:mm:ss}] [{1}] {2}", DateTime.Now, stage, line);
                log.Flush();
            }
            if (sink == null) return;
            ItemProgress snapshot = item == null ? null : item.Snapshot();
            sink.Report(new SetupStatus {
                StageId = stage, Percent = percent,
                Message = rate == null ? message : stages[stageIndex].Title + " - receiving data (PC network speed)",
                StagePercent = fraction < 0 ? -1 : (int)(100 * fraction),
                DownloadedBytes = downloaded, DownloadTotalBytes = downloadTotal,
                BytesPerSecond = speed,
                EtaSeconds = stage == "downloads" && speed > 0 && downloaded < downloadTotal ?
                    (long)Math.Ceiling((downloadTotal - downloaded) / speed) : -1,
                Item = snapshot, LogLine = line
            });
        }
    }

    internal sealed class DriveNeed
    {
        internal string Root;
        internal string Uses;
        internal long Needed;
        internal long Free;
        internal long Total;

        internal void ReadSpace()
        {
            long free;
            if (!GetDiskFreeSpaceEx(Root.TrimEnd('\\') + "\\", out Free, out Total, out free))
            {
                Free = -1;
                Total = 0;
            }
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool GetDiskFreeSpaceEx(string path, out long available, out long total, out long free);
    }

    internal sealed class ModelSpace
    {
        internal long DownloadBytes;
        internal long OutputBytes;
        internal long Required { get { return checked(DownloadBytes + OutputBytes); } }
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
        private readonly Func<Stream> openEmbeddedAppInputs;
        internal Func<string, string, string, bool, Action<string>, CancellationToken, Task> AppInstaller = RunEmbeddedAppInstallerAsync;

        public OnlineInstallEngine(RuntimeManifest runtimeManifest, ModelSelection modelCatalog, Func<Stream> openEmbeddedAppSetup)
            : this(runtimeManifest, modelCatalog, openEmbeddedAppSetup, null)
        {
        }

        public OnlineInstallEngine(RuntimeManifest runtimeManifest, ModelSelection modelCatalog,
            Func<Stream> openEmbeddedAppSetup, Func<Stream> openEmbeddedAppInputs)
        {
            if (runtimeManifest == null) throw new ArgumentNullException("runtimeManifest");
            if (modelCatalog == null) throw new ArgumentNullException("modelCatalog");
            if (openEmbeddedAppSetup == null) throw new ArgumentNullException("openEmbeddedAppSetup");
            this.runtimeManifest = runtimeManifest;
            this.modelCatalog = modelCatalog;
            this.openEmbeddedAppSetup = openEmbeddedAppSetup;
            this.openEmbeddedAppInputs = openEmbeddedAppInputs;
        }

        public static IList<StageInfo> Stages
        {
            get
            {
                return new[] {
                    new StageInfo { Id = "downloads", Title = "Tools and models" },
                    new StageInfo { Id = "extract", Title = "Extract tools" },
                    new StageInfo { Id = "python", Title = "Python" },
                    new StageInfo { Id = "pytorch", Title = "PyTorch and CUDA" },
                    new StageInfo { Id = "libraries", Title = "Recast libraries" },
                    new StageInfo { Id = "tensorrt", Title = "TensorRT RTX" },
                    new StageInfo { Id = "app", Title = "Recast app" },
                    new StageInfo { Id = "verify", Title = "Offline checks" },
                    new StageInfo { Id = "cleanup", Title = "Clean up" }
                };
            }
        }

        public IList<ItemProgress> PlanItems(InstallOptions options)
        {
            if (options == null) throw new ArgumentNullException("options");
            IList<ItemProgress> plan = BuildPlan(options);
            // The window requests its initial rows before its first repaint. A full
            // plan on a worker can include verified skips. On a UI context defer
            // that disk pass to InstallAsync, which publishes the same skips.
            if (SynchronizationContext.Current == null && !String.IsNullOrWhiteSpace(options.ModelsDir)
                && Directory.Exists(options.ModelsDir))
            {
                var prepared = PreparedInputs(options.ModelsDir, CancellationToken.None);
                foreach (ItemProgress item in plan.Where(i => prepared.Contains(i.Id)))
                {
                    item.State = ItemState.Skipped;
                    item.ReceivedBytes = item.TotalBytes;
                }
            }
            return plan;
        }

        private IList<ItemProgress> BuildPlan(InstallOptions options)
        {
            List<ItemProgress> plan = new List<ItemProgress> {
                new ItemProgress { Id = runtimeManifest.Uv.Name, DisplayName = "uv", Kind = "tool", TotalBytes = runtimeManifest.Uv.Bytes },
                new ItemProgress { Id = runtimeManifest.Ffmpeg.Name, DisplayName = "FFmpeg", Kind = "tool", TotalBytes = runtimeManifest.Ffmpeg.Bytes }
            };
            foreach (ModelAsset asset in modelCatalog.Select(options.OptionalModelKeys))
            {
                string name = Path.GetFileNameWithoutExtension(asset.Path).Replace('_', ' ')
                    .Replace("hyperswap", "HyperSwap").Replace("inswapper", "InSwapper")
                    .Replace("buffalo l", "Buffalo L").Replace("scrfd", "SCRFD");
                plan.Add(new ItemProgress { Id = asset.Path, DisplayName = name, Kind = "model", TotalBytes = asset.Bytes });
            }
            plan.Add(InstallProgress.Package("python", "python"));
            foreach (string spec in runtimeManifest.TorchPackages) plan.Add(InstallProgress.Package("pytorch", spec));
            foreach (string spec in runtimeManifest.TensorrtPackages) plan.Add(InstallProgress.Package("tensorrt", spec));
            return plan;
        }

        // Where setup.log goes. The tests point it away from the real one.
        internal static string LogDirectory = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Recast", "data", "logs");

        public Task RunAsync(InstallOptions options, IProgress<SetupStatus> progress, CancellationToken cancellationToken)
        {
            // Keep hashing, archive extraction and filesystem checks off the UI thread.
            return Task.Run(async delegate
            {
                cancellationToken.ThrowIfCancellationRequested();
                string logDir = LogDirectory;
                Directory.CreateDirectory(logDir);
                using (var log = new StreamWriter(Path.Combine(logDir, "setup.log"), true, new UTF8Encoding(false)))
                {
                    var status = new InstallProgress(BuildPlan(options), runtimeManifest.EstimatedRuntimeBytes, progress, log);
                    status.Begin("downloads", "Preparing Recast v" + options.Version + "...");
                    try { await InstallAsync(options, status, cancellationToken).ConfigureAwait(false); }
                    catch (Exception error)
                    {
                        status.FinishPackages(DownloadCoordinator.Describe(error));
                        status.Line(cancellationToken.IsCancellationRequested ? "Setup cancelled." : "Setup failed. " + DownloadCoordinator.Describe(error));
                        throw;
                    }
                }
            }, cancellationToken);
        }

        private async Task InstallAsync(InstallOptions options, InstallProgress status, CancellationToken cancellationToken)
        {
            if (String.IsNullOrWhiteSpace(options.AppDir) || String.IsNullOrWhiteSpace(options.TempRoot)
                || String.IsNullOrWhiteSpace(options.ModelsDir))
                throw new InvalidDataException("Choose application, temporary and model folders.");
            string appDir = PathPolicy.Folder(options.AppDir);
            string tempRoot = PathPolicy.Folder(options.TempRoot);
            string modelsDir = PathPolicy.Folder(options.ModelsDir);
            string stagingDir = ValidateFolders(appDir, tempRoot, modelsDir, options.Version);
            List<ModelAsset> selectedModels = modelCatalog.Select(options.OptionalModelKeys);
            CheckRunningApp(appDir);
            HashSet<string> prepared = PreparedInputs(modelsDir, cancellationToken);
            CheckSpace(appDir, stagingDir, modelsDir, selectedModels, prepared, cancellationToken);
            PrepareStaging(stagingDir);

            status.Begin("downloads", "Downloading runtime tools and selected AI models...");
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
                if (prepared.Contains(asset.Path))
                {
                    status.Report(new DownloadProgress { Name = asset.Path, State = ItemState.Skipped, Received = asset.Bytes });
                    continue;
                }
                downloads.Add(new DownloadItem(asset.Path, asset.Url,
                    PathPolicy.ResolveUnder(modelsDir, asset.Path), asset.Bytes, asset.Sha256));
            }

            using (DownloadCoordinator downloader = new DownloadCoordinator())
                await downloader.DownloadFilesAsync(downloads, 4, cancellationToken, status).ConfigureAwait(false);

            status.Begin("extract", "Extracting uv and FFmpeg...");
            string toolsDir = Path.Combine(stagingDir, "tools");
            Dictionary<string, string> uvFiles = SafeZipExtractor.ExtractLeafFiles(
                uvZipPath, toolsDir, runtimeManifest.Uv.ExtractFiles, cancellationToken);
            string uvExe = uvFiles["uv.exe"];

            string stagedBinDir = Path.Combine(stagingDir, "bin");
            status.Local(1.0 / 3, "Extracting FFmpeg...");
            SafeZipExtractor.ExtractLeafFiles(ffmpegZipPath, stagedBinDir, runtimeManifest.Ffmpeg.ExtractFiles, cancellationToken);
            status.Local(2.0 / 3, "Checking FFmpeg...");
            await VerifyFfmpegAsync(stagedBinDir, status.Line, cancellationToken).ConfigureAwait(false);

            status.Begin("python", "Preparing Python " + runtimeManifest.PythonVersion + "...");
            string uvPythonDir = Path.Combine(stagingDir, "uv-python");
            string uvCacheDir = Path.Combine(stagingDir, "uv-cache");
            Directory.CreateDirectory(uvPythonDir);
            Directory.CreateDirectory(uvCacheDir);

            Dictionary<string, string> uvEnv = BuildUvEnvironment(uvPythonDir, uvCacheDir);
            string[] pythonEnvRemovals = PythonEnvironmentRemovals();

            string runtimeRoot = Path.Combine(appDir, "runtime", "python");
            string runtimePython = Path.Combine(runtimeRoot, "python.exe");

            if (!await IsHealthyPython312Async(runtimeRoot, status.Line, cancellationToken).ConfigureAwait(false))
            {
                await RunCheckedUvAsync(uvExe,
                    new string[] { "python", "install", "--no-bin", "--no-registry", runtimeManifest.PythonVersion },
                    stagingDir, uvEnv, pythonEnvRemovals, status, cancellationToken).ConfigureAwait(false);
                ProcessRunResult findResult = await RunCheckedUvAsync(uvExe,
                    new string[] { "python", "find", runtimeManifest.PythonVersion },
                    stagingDir, uvEnv, pythonEnvRemovals, status, cancellationToken).ConfigureAwait(false);

                string foundPython = (findResult.StandardOutput ?? "")
                    .Split(new char[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries)
                    .Select(s => s.Trim())
                    .FirstOrDefault(s => !String.IsNullOrWhiteSpace(s));
                if (String.IsNullOrWhiteSpace(foundPython) || !File.Exists(foundPython))
                    throw new IOException("uv did not return a standalone Python " + runtimeManifest.PythonVersion + " interpreter.");

                string pythonSourceRoot = Path.GetDirectoryName(foundPython);
                status.Local(-1, "Setting up embedded Python runtime...");
                CheckRunningApp(appDir);
                InstallPythonTree(pythonSourceRoot, runtimeRoot, cancellationToken);
                string externallyManaged = Path.Combine(runtimeRoot, "Lib", "EXTERNALLY-MANAGED");
                if (File.Exists(externallyManaged)) File.Delete(externallyManaged);
            }

            if (!await IsHealthyPython312Async(runtimeRoot, status.Line, cancellationToken).ConfigureAwait(false))
                throw new IOException("The installed Python " + runtimeManifest.PythonVersion + " runtime failed its health check.");

            status.FinishPackages(null);
            CheckRunningApp(appDir);
            status.Begin("pytorch", "Downloading and installing PyTorch with CUDA...");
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
                status, cancellationToken, 2400000).ConfigureAwait(false);
            status.FinishPackages(null);

            status.Begin("libraries", "Downloading and installing ONNX Runtime GPU and Recast libraries...");
            string inputsRoot = ExtractEmbeddedAppInputs(stagingDir, cancellationToken) ?? appDir;
            string insightfaceWheelPath = PathPolicy.ResolveUnder(inputsRoot, runtimeManifest.InsightfaceWheel);
            string engineReqPath = PathPolicy.ResolveUnder(inputsRoot, runtimeManifest.EngineRequirements);
            string serverReqPath = PathPolicy.ResolveUnder(inputsRoot, runtimeManifest.ServerRequirements);
            if (!File.Exists(insightfaceWheelPath))
                throw new FileNotFoundException("The bundled InsightFace wheel is missing from the Recast app.", insightfaceWheelPath);
            if (!File.Exists(engineReqPath) || !File.Exists(serverReqPath))
                throw new FileNotFoundException("Recast's Python requirement files are missing from the app folder.");

            List<string> depsArgs = new List<string> {
                "pip", "install", "--python", runtimePython, "--system", "--break-system-packages", "--link-mode=copy",
                "--index-url", runtimeManifest.PypiIndexUrl,
                insightfaceWheelPath, "numpy>=1.26,<2.0", "-r", engineReqPath, "-r", serverReqPath
            };
            await RunCheckedUvAsync(uvExe, depsArgs, inputsRoot, uvEnv, pythonEnvRemovals,
                status, cancellationToken, 1800000).ConfigureAwait(false);
            status.FinishPackages(null);

            status.Begin("tensorrt", "Checking TensorRT RTX acceleration libraries...");
            string trtTarget = Path.Combine(appDir, "app", "optional", "tensorrt-rtx");
            string trtProbeRoot = File.Exists(Path.Combine(inputsRoot, "server", "setup.py")) ? inputsRoot : appDir;
            CheckRunningApp(appDir);
            await EnsureTensorRtAsync(trtTarget,
                folder => TensorRtSatisfiedAsync(trtProbeRoot, runtimePython, folder, status.Line, cancellationToken),
                async delegate(string pending)
                {
                    status.Local(-1, "Downloading and installing TensorRT RTX acceleration libraries...");
                    List<string> trtArgs = new List<string> {
                        "pip", "install", "--python", runtimePython, "--target", pending,
                        "--index-url", runtimeManifest.PypiIndexUrl,
                        "--no-deps", "--only-binary=:all:", "--link-mode=copy"
                    };
                    trtArgs.AddRange(runtimeManifest.TensorrtPackages);
                    await RunCheckedUvAsync(uvExe, trtArgs, inputsRoot, uvEnv, pythonEnvRemovals,
                        status, cancellationToken, 1200000).ConfigureAwait(false);
                    CheckRunningApp(appDir);
                }, status.Line, cancellationToken).ConfigureAwait(false);
            status.FinishPackages(null);

            // Install and register the app (shortcuts, Uninstall entry, models.path)
            // only after tools, models, Python, PyTorch, libraries and TensorRT succeed.
            status.Begin("app", "Installing Recast v" + options.Version + "...");
            CheckRunningApp(appDir);
            string embeddedSetupPath = ExtractEmbeddedAppSetup(stagingDir, options.Version, cancellationToken);
            await AppInstaller(embeddedSetupPath, appDir, modelsDir, options.DesktopShortcut, status.Line, cancellationToken).ConfigureAwait(false);
            cancellationToken.ThrowIfCancellationRequested();
            string binDir = Path.Combine(appDir, "bin");
            foreach (string fileName in runtimeManifest.Ffmpeg.ExtractFiles)
                PromoteFile(Path.Combine(stagedBinDir, fileName), Path.Combine(binDir, fileName), cancellationToken);

            status.Begin("verify", "Verifying Python, PyTorch, ONNX Runtime, and TensorRT...");
            EnsureMsvcRuntimeDlls(runtimeRoot);
            await VerifyRuntimeAndWriteMarkerAsync(appDir, runtimePython, trtTarget, status.Line, cancellationToken).ConfigureAwait(false);

            status.Line("Checking the standard workflow and AI models offline...");
            if (!prepared.Contains(BuffaloArchive))
            {
                // pre_check only tests presence and can leave a corrupt or incomplete
                // existing Buffalo folder untouched. Restore it from the verified zip.
                SafeZipExtractor.ExtractLeafFiles(Path.Combine(modelsDir, BuffaloArchive), Path.Combine(modelsDir, "buffalo_l"),
                    BuffaloFiles().Select(a => Path.GetFileName(a.Path)), cancellationToken);
            }
            await RunOfflinePreflightAsync(appDir, modelsDir, status.Line, cancellationToken).ConfigureAwait(false);
            VerifyOfflineModels(modelsDir, selectedModels, status, cancellationToken);
            if (!prepared.Contains(BuffaloArchive)) File.Delete(Path.Combine(modelsDir, BuffaloArchive));

            status.Begin("cleanup", "Cleaning up temporary setup files...");
            await CleanupStagingAsync(stagingDir, uvExe, uvEnv, status.Line, cancellationToken).ConfigureAwait(false);
            cancellationToken.ThrowIfCancellationRequested();
            status.Finish("Recast v" + options.Version + " is installed and ready.");
        }

        private string ExtractEmbeddedAppInputs(string stagingDir, CancellationToken token)
        {
            if (openEmbeddedAppInputs == null) return null;
            using (Stream input = openEmbeddedAppInputs())
            {
                if (input == null) return null;
                string inputsDir = Path.Combine(stagingDir, "app-inputs");
                if (Directory.Exists(inputsDir)) Directory.Delete(inputsDir, true);
                Directory.CreateDirectory(inputsDir);
                using (ZipArchive archive = new ZipArchive(input, ZipArchiveMode.Read))
                {
                    foreach (ZipArchiveEntry entry in archive.Entries)
                    {
                        if (String.IsNullOrEmpty(entry.Name)) continue;
                        string destination = PathPolicy.ResolveUnder(inputsDir, entry.FullName);
                        Directory.CreateDirectory(Path.GetDirectoryName(destination));
                        string partial = destination + ".part";
                        if (File.Exists(partial)) File.Delete(partial);
                        try
                        {
                            using (Stream entryStream = entry.Open())
                            using (FileStream output = new FileStream(partial, FileMode.CreateNew, FileAccess.Write, FileShare.None,
                                                                      256 * 1024, FileOptions.SequentialScan))
                            {
                                SafeZipExtractor.CopyStream(entryStream, output, token);
                                output.Flush(true);
                            }
                            Integrity.Promote(partial, destination, token);
                        }
                        finally
                        {
                            if (File.Exists(partial)) File.Delete(partial);
                        }
                    }
                }
                return inputsDir;
            }
        }

        private static void PromoteFile(string source, string destination, CancellationToken token)
        {
            Directory.CreateDirectory(Path.GetDirectoryName(destination));
            string partial = destination + ".part";
            if (File.Exists(partial)) File.Delete(partial);
            try
            {
                using (FileStream input = new FileStream(source, FileMode.Open, FileAccess.Read, FileShare.Read,
                                                         256 * 1024, FileOptions.SequentialScan))
                using (FileStream output = new FileStream(partial, FileMode.CreateNew, FileAccess.Write, FileShare.None,
                                                          256 * 1024, FileOptions.SequentialScan))
                {
                    SafeZipExtractor.CopyStream(input, output, token);
                    output.Flush(true);
                }
                Integrity.Promote(partial, destination, token);
            }
            finally
            {
                if (File.Exists(partial)) File.Delete(partial);
            }
        }

        private string ExtractEmbeddedAppSetup(string stagingDir, string version, CancellationToken token)
        {
            PrepareStaging(stagingDir);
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
                        SafeZipExtractor.CopyStream(input, output, token);
                        output.Flush(true);
                    }
                }
                Integrity.Promote(partial, destination, token);
            }
            finally
            {
                if (File.Exists(partial)) File.Delete(partial);
            }
            return destination;
        }

        internal static string[] SetupArguments(string appDir, string modelsDir, bool desktopShortcut, string setupLog)
        {
            return new string[] {
                "/VERYSILENT",
                "/SUPPRESSMSGBOXES",
                "/NORESTART",
                "/SP-",
                "/BOOTSTRAP=1",
                "/LOG=" + setupLog,
                "/TASKS=" + (desktopShortcut ? "desktopicon" : ""),
                "/DIR=" + PathPolicy.Folder(appDir),
                "/MODELDIR=" + PathPolicy.Folder(modelsDir)
            };
        }

        internal static async Task RunEmbeddedAppInstallerAsync(string installerExe, string appDir, string modelsDir,
            bool desktopShortcut, Action<string> onLine, CancellationToken cancellationToken)
        {
            string setupLog = Path.Combine(Path.GetDirectoryName(installerExe), "inno-setup.log");
            if (File.Exists(setupLog)) File.Delete(setupLog);
            string[] args = SetupArguments(appDir, modelsDir, desktopShortcut, setupLog);
            ProcessRunResult result = await ProcessRunner.RunAsync(
                installerExe, args, Path.GetDirectoryName(installerExe), null, null, onLine, cancellationToken, 600000)
                .ConfigureAwait(false);
            if (result.ExitCode != 0)
            {
                string tail = File.Exists(setupLog) ? Tail(File.ReadAllText(setupLog)) : "";
                if (tail.Length > 0) onLine(tail);
                throw new IOException("Recast app installation stopped with installer code "
                    + result.ExitCode.ToString(CultureInfo.InvariantCulture) + ". " + tail);
            }

            if (!File.Exists(Path.Combine(appDir, "Recast.exe")))
                throw new IOException("Recast app installation finished without Recast.exe.");

            string dataDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Recast", "data");
            Directory.CreateDirectory(dataDir);
            File.WriteAllText(Path.Combine(dataDir, "models.path"), modelsDir + Environment.NewLine, new UTF8Encoding(false));
            File.WriteAllText(Path.Combine(appDir, "allow-model-downloads.marker"), "1" + Environment.NewLine, new UTF8Encoding(false));
            string oldPicks = Path.Combine(dataDir, "initial-model-picks.txt");
            if (File.Exists(oldPicks)) File.Delete(oldPicks);
        }

        private static async Task VerifyFfmpegAsync(string binDir, Action<string> onLine, CancellationToken cancellationToken)
        {
            string ffmpeg = Path.Combine(binDir, "ffmpeg.exe");
            string ffprobe = Path.Combine(binDir, "ffprobe.exe");
            if (!File.Exists(ffmpeg) || !File.Exists(ffprobe))
                throw new IOException("FFmpeg binaries were not extracted cleanly.");
            ProcessRunResult result = await ProcessRunner.RunAsync(
                ffmpeg, new string[] { "-version" }, binDir, null, null, onLine, cancellationToken, 60000)
                .ConfigureAwait(false);
            if (result.ExitCode != 0)
                throw new IOException("FFmpeg failed its startup check: " + Tail(result.StandardOutput + "\n" + result.StandardError));
        }

        internal static string[] PythonEnvironmentRemovals()
        {
            return Environment.GetEnvironmentVariables().Keys.Cast<string>()
                .Where(k => k.StartsWith("UV_", StringComparison.OrdinalIgnoreCase)
                    || k.StartsWith("PIP_", StringComparison.OrdinalIgnoreCase)
                    || k.StartsWith("PYTHON", StringComparison.OrdinalIgnoreCase)
                    || k.Equals("VIRTUAL_ENV", StringComparison.OrdinalIgnoreCase)
                    || k.Equals("CONDA_PREFIX", StringComparison.OrdinalIgnoreCase))
                .ToArray();
        }

        internal static bool IsAppProcess(string appDir, string executable)
        {
            string root = Path.GetFullPath(appDir).TrimEnd('\\', '/') + "\\";
            return Path.GetFullPath(executable).StartsWith(root, StringComparison.OrdinalIgnoreCase);
        }

        // The ids of the Recast processes that run from this folder, with their names.
        private static List<Process> AppProcesses(string appDir)
        {
            var running = new List<Process>();
            foreach (string name in new[] { "Recast", "python", "pythonw" })
            {
                foreach (Process process in Process.GetProcessesByName(name))
                {
                    string path = null;
                    try { path = process.MainModule.FileName; }
                    catch (System.ComponentModel.Win32Exception) { }
                    catch (InvalidOperationException) { }
                    if (path != null && IsAppProcess(appDir, path)) running.Add(process);
                    else process.Dispose();
                }
            }
            return running;
        }

        private static void CheckRunningApp(string appDir)
        {
            List<Process> running = AppProcesses(appDir);
            foreach (Process process in running) process.Dispose();
            if (running.Count > 0) throw new IOException("Close Recast and its background process before running setup again.");
        }

        // For an update: asks Recast to close, as its close button does, and waits until its server has left too.
        // Nothing is killed; false means something is still running and setup says what to do.
        internal static bool CloseRunningApp(string appDir, TimeSpan wait, CancellationToken token)
        {
            var asked = new HashSet<int>();
            Stopwatch waited = Stopwatch.StartNew();
            while (true)
            {
                List<Process> running = AppProcesses(appDir);
                foreach (Process process in running)
                    using (process)
                    {
                        try
                        {
                            if (process.ProcessName.Equals("Recast", StringComparison.OrdinalIgnoreCase)
                                && !asked.Contains(process.Id) && process.CloseMainWindow())
                                asked.Add(process.Id);
                        }
                        catch (InvalidOperationException) { } // it left while being asked
                    }
                if (running.Count == 0) return true;
                if (waited.Elapsed >= wait) return false;
                token.WaitHandle.WaitOne(200);
                token.ThrowIfCancellationRequested();
            }
        }

        internal static Dictionary<string, string> BuildUvEnvironment(string uvPythonDir, string uvCacheDir)
        {
            return new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase) {
                { "UV_NO_CONFIG", "1" },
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
            InstallProgress status,
            CancellationToken cancellationToken,
            int timeoutMs = 1200000)
        {
            Task<ProcessRunResult> run = ProcessRunner.RunAsync(
                uvExe, args, workingDirectory, env, envRemovals, status.UvLine, cancellationToken, timeoutMs);
            while (await Task.WhenAny(run, Task.Delay(500)).ConfigureAwait(false) != run)
                status.SampleTraffic();
            ProcessRunResult result = await run.ConfigureAwait(false);
            if (result.ExitCode != 0)
                throw new IOException("Runtime installation step failed (exit code "
                    + result.ExitCode.ToString(CultureInfo.InvariantCulture) + "): "
                    + Tail(result.StandardOutput + "\n" + result.StandardError));
            return result;
        }

        internal async Task<bool> IsHealthyPython312Async(string runtimeRoot, Action<string> onLine, CancellationToken cancellationToken)
        {
            string python = Path.Combine(runtimeRoot, "python.exe");
            cancellationToken.ThrowIfCancellationRequested();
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
                    PythonEnvironmentRemovals(), onLine, cancellationToken, 60000)
                    .ConfigureAwait(false);
                return result.ExitCode == 0;
            }
            catch (OperationCanceledException) { throw; }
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

        internal string[] RuntimeVersions()
        {
            string torch = runtimeManifest.TorchPackages.SingleOrDefault(p => p.StartsWith("torch==", StringComparison.OrdinalIgnoreCase));
            string wheel = Path.GetFileName(runtimeManifest.InsightfaceWheel);
            Match version = Regex.Match(wheel, @"^insightface-([^-]+)-", RegexOptions.IgnoreCase);
            if (torch == null || !version.Success) throw new InvalidDataException("Missing runtime package version.");
            return new[] { torch.Substring("torch==".Length), version.Groups[1].Value };
        }

        private static async Task<bool> TensorRtSatisfiedAsync(string appDir, string python, string folder,
                                                               Action<string> log, CancellationToken token)
        {
            const string probe = "import sys\n" +
                "from server.setup import tensorrt_satisfied\n" +
                "try:\n" +
                "    valid = tensorrt_satisfied(sys.argv[1])\n" +
                "except (FileNotFoundError, ValueError, KeyError, TypeError) as error:\n" +
                "    print('Incomplete TensorRT package metadata:', error)\n" +
                "    valid = False\n" +
                "sys.exit(0 if valid else 2)";
            var result = await ProcessRunner.RunAsync(python, new[] { "-B", "-s", "-c", probe, folder },
                appDir, null, PythonEnvironmentRemovals(), log, token, 60000).ConfigureAwait(false);
            if (result.ExitCode == 2) return false;
            if (result.ExitCode != 0)
                throw new IOException("TensorRT check failed. " + Tail(result.StandardOutput + "\n" + result.StandardError));
            return true;
        }

        // Keep the update on the same volume as the live installation. If Windows
        // interrupts either rename, the next run can finish restoring the old cache.
        internal static async Task EnsureTensorRtAsync(string target, Func<string, Task<bool>> satisfied,
            Func<string, Task> install, Action<string> log, CancellationToken token)
        {
            string update = target + ".recast-update";
            string previous = Path.Combine(update, "previous");
            string pending = Path.Combine(update, "next");
            token.ThrowIfCancellationRequested();
            if (Directory.Exists(update))
            {
                PrepareStaging(update);
                if (Directory.Exists(previous))
                {
                    if (!Directory.Exists(target)) Directory.Move(previous, target);
                    else
                    {
                        RestoreTensorRtCache(previous, target);
                        Directory.Delete(previous, true);
                    }
                }
                if (Directory.Exists(pending)) Directory.Delete(pending, true);
            }
            if (Directory.Exists(target) && await satisfied(target).ConfigureAwait(false))
            {
                if (Directory.Exists(update)) CleanupOwnedDirectory(update, log, token);
                log("TensorRT RTX already matches the required versions.");
                return;
            }
            PrepareStaging(update);
            Directory.CreateDirectory(pending);
            bool committed = false;
            try
            {
                await install(pending).ConfigureAwait(false);
                if (!await satisfied(pending).ConfigureAwait(false))
                    throw new InvalidDataException("The downloaded TensorRT RTX packages failed verification.");
                token.ThrowIfCancellationRequested();
                if (Directory.Exists(target)) Directory.Move(target, previous);
                try
                {
                    Directory.Move(pending, target);
                    RestoreTensorRtCache(previous, target);
                    committed = true;
                }
                catch
                {
                    if (!Directory.Exists(pending) && Directory.Exists(target)) Directory.Move(target, pending);
                    if (Directory.Exists(previous)) Directory.Move(previous, target);
                    throw;
                }
            }
            finally
            {
                // Never clean a backup if rollback failed with files still in use.
                if (committed || !Directory.Exists(previous))
                    CleanupOwnedDirectory(update, log, CancellationToken.None);
            }
        }

        private static void RestoreTensorRtCache(string previous, string target)
        {
            string cache = Path.Combine(previous, "cache");
            if (Directory.Exists(cache)) Directory.Move(cache, Path.Combine(target, "cache"));
        }

        private async Task VerifyRuntimeAndWriteMarkerAsync(string appDir, string runtimePython, string trtTarget, Action<string> onLine, CancellationToken cancellationToken)
        {
            string verifyScript =
                "import json, pathlib, sys\n" +
                "root = pathlib.Path(sys.argv[1])\n" +
                "target = pathlib.Path(sys.argv[2])\n" +
                "sys.path.insert(0, str(root))\n" +
                "import torch, numpy, insightface, onnxruntime, cv2, fastapi, uvicorn, tkinter\n" +
                "from server.setup import TENSORRT_PACKAGES, fingerprint, python_version, tensorrt_satisfied\n" +
                "if torch.__version__ != sys.argv[3]:\n" +
                "    raise RuntimeError('Unexpected torch version: ' + torch.__version__)\n" +
                "if not torch.version.cuda:\n" +
                "    raise RuntimeError('PyTorch was installed without CUDA support: ' + torch.__version__)\n" +
                "if not numpy.__version__.startswith('1.'):\n" +
                "    raise RuntimeError('Unexpected numpy version: ' + numpy.__version__)\n" +
                "if insightface.__version__ != sys.argv[4]:\n" +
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
                { "PYTHONUNBUFFERED", "1" },
                { "NO_ALBUMENTATIONS_UPDATE", "1" }
            };
            string tempScript = Path.Combine(Path.GetTempPath(), "recast-verify-" + Guid.NewGuid().ToString("N") + ".py");
            File.WriteAllText(tempScript, verifyScript, new UTF8Encoding(false));
            try
            {
                ProcessRunResult result = await ProcessRunner.RunAsync(
                    runtimePython, new string[] { "-B", tempScript, appDir, trtTarget }.Concat(RuntimeVersions()), appDir, env,
                    PythonEnvironmentRemovals(), onLine, cancellationToken, 300000)
                    .ConfigureAwait(false);
                if (result.ExitCode != 0)
                    throw new IOException("Runtime verification failed: " + Tail(result.StandardOutput + "\n" + result.StandardError));
            }
            finally
            {
                try { if (File.Exists(tempScript)) File.Delete(tempScript); } catch { }
            }
        }

        private static async Task RunOfflinePreflightAsync(string appDir, string modelsDir, Action<string> onLine, CancellationToken cancellationToken)
        {
            string python = Path.Combine(appDir, "runtime", "python", "python.exe");
            string appCode = Path.Combine(appDir, "app");
            string bin = Path.Combine(appDir, "bin");
            string dataDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Recast", "data");

            Dictionary<string, string> env = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase) {
                { "PYTHONNOUSERSITE", "1" },
                { "PYTHONDONTWRITEBYTECODE", "1" },
                { "PYTHONUTF8", "1" },
                { "PYTHONUNBUFFERED", "1" },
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
                new string[] { "-B", "-c",
                    "import os, pathlib\n" +
                    "from roop.core import pre_check\n" +
                    "from roop.utilities import resolve_relative_path\n" +
                    "pack = pathlib.Path(resolve_relative_path('../models/buffalo_l'))\n" +
                    "expected = pathlib.Path(os.environ['RECAST_MODELS_DIR']) / 'buffalo_l'\n" +
                    "if not pack.is_dir() or not pack.samefile(expected):\n" +
                    "    raise RuntimeError('Face analysis cannot use the selected Buffalo L folder: ' + str(pack))\n" +
                    "print('Face analysis models:', pack)\n" +
                    "raise SystemExit(0 if pre_check() else 1)" },
                appDir, env, PythonEnvironmentRemovals(), onLine, cancellationToken, 600000)
                .ConfigureAwait(false);
            if (result.ExitCode != 0)
                throw new IOException("Recast's standard model check failed while offline. "
                    + Tail(result.StandardOutput + Environment.NewLine + result.StandardError));
        }

        internal static string ValidateFolders(string appDir, string tempRoot, string modelsDir, string version)
        {
            if (String.IsNullOrWhiteSpace(version) || version.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0)
                throw new InvalidDataException("Invalid Recast version.");
            string staging = Path.Combine(tempRoot, "RecastOnlineSetup-v" + version);
            string[] folders = new[] { appDir, modelsDir, staging }
                .Select(path => Path.GetFullPath(path).TrimEnd('\\', '/') + "\\").ToArray();
            for (int i = 0; i < folders.Length; i++)
                for (int j = 0; j < folders.Length; j++)
                    if (i != j && folders[i].StartsWith(folders[j], StringComparison.OrdinalIgnoreCase)
                        && !(i == 1 && j == 0 && PathPolicy.IsLegacyModels(appDir, modelsDir)))
                        throw new IOException("Choose separate application, model and temporary setup folders.");
            if (Directory.Exists(staging)) CheckStaging(staging);
            return staging;
        }

        private static void CheckStaging(string path)
        {
            if ((File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0)
                throw new IOException("The setup folder cannot be a link or junction. Choose another folder.");
            if (!File.Exists(Path.Combine(path, ".recast-bootstrapper-cache")) &&
                Directory.EnumerateFileSystemEntries(path).Any())
                throw new IOException("The temporary setup folder is already in use. Choose another temporary folder.");
        }

        internal static void PrepareStaging(string path)
        {
            Directory.CreateDirectory(path);
            CheckStaging(path);
            string marker = Path.Combine(path, ".recast-bootstrapper-cache");
            if (!File.Exists(marker))
            {
                using (var stream = new FileStream(marker, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                using (var writer = new StreamWriter(stream, Encoding.ASCII))
                    writer.WriteLine("Recast online setup cache");
            }
        }

        private IEnumerable<ModelAsset> BuffaloFiles()
        {
            return modelCatalog.PostInstall.Where(a => a.Path.StartsWith("buffalo_l/", StringComparison.OrdinalIgnoreCase));
        }

        internal HashSet<string> PreparedInputs(string modelsDir, CancellationToken token)
        {
            return PreparedInputs(modelCatalog, a => Integrity.IsValidFile(PathPolicy.ResolveUnder(modelsDir, a.Path),
                a.Bytes, a.Sha256, token));
        }

        private static HashSet<string> PreparedInputs(ModelSelection catalog, Func<ModelAsset, bool> valid)
        {
            var consumed = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            var buffalo = catalog.PostInstall.Where(a => a.Path.StartsWith("buffalo_l/", StringComparison.OrdinalIgnoreCase));
            if (buffalo.Any() && buffalo.All(valid)) consumed.Add(BuffaloArchive);
            if (catalog.PostInstall.Any(a => a.Path == "hyperswap_zero_256.onnx" && valid(a)))
            {
                consumed.Add(HyperSwapPartB);
                consumed.Add(HyperSwapPartC);
            }
            return consumed;
        }

        internal static long MissingBytes(string file, long size)
        {
            FileInfo partial = new FileInfo(file + ".part");
            return partial.Exists && partial.Length <= size ? size - partial.Length : size;
        }

        internal static long FreeBytes(string root)
        {
            var drive = new DriveNeed { Root = root };
            drive.ReadSpace();
            if (drive.Free < 0) throw new IOException("Could not check free space on " + root);
            return drive.Free;
        }

        internal static List<DriveNeed> VolumeNeeds(string app, string staging, string models, long modelBytes)
        {
            var needs = new List<DriveNeed>();
            Action<string, string, long> reserve = delegate(string folder, string uses, long bytes)
            {
                string volume = Path.GetPathRoot(Path.GetFullPath(folder));
                var drive = needs.FirstOrDefault(d => String.Equals(d.Root, volume, StringComparison.OrdinalIgnoreCase));
                if (drive == null) needs.Add(new DriveNeed { Root = volume, Uses = uses, Needed = bytes });
                else { drive.Uses += ", " + uses; drive.Needed = checked(drive.Needed + bytes); }
            };
            reserve(app, "the app and AI engine", MinimumAppFreeBytes);
            reserve(staging, "temporary files", MinimumTempFreeBytes);
            reserve(models, "models", checked(modelBytes + 64L * 1024 * 1024));
            return needs;
        }

        internal static void CheckVolumes(string app, string staging, string models, long modelBytes, Func<string, long> free)
        {
            foreach (DriveNeed drive in VolumeNeeds(app, staging, models, modelBytes))
            {
                long available = free(drive.Root);
                if (available < drive.Needed)
                    throw new IOException("Setup needs about " + FormatBytes(drive.Needed) + " free on " + drive.Root
                        + " but only " + FormatBytes(available) + " is available.");
            }
        }

        // Same calculation for the options screen and the actual install. The preview
        // checks file sizes. The engine can substitute SHA-256 checks for existing files.
        internal static ModelSpace CalculateModelSpace(string models, ModelSelection catalog, List<ModelAsset> assets,
            HashSet<string> prepared = null, Func<ModelAsset, bool> present = null)
        {
            if (present == null) present = delegate(ModelAsset asset)
            {
                var file = new FileInfo(PathPolicy.ResolveUnder(models, asset.Path));
                return file.Exists && file.Length == asset.Bytes;
            };
            if (prepared == null) prepared = PreparedInputs(catalog, present);
            var space = new ModelSpace();
            space.OutputBytes = catalog.PostInstall.Where(a => a.Path.StartsWith("buffalo_l/", StringComparison.OrdinalIgnoreCase) ?
                !prepared.Contains(BuffaloArchive) : !prepared.Contains(HyperSwapPartB)).Sum(a => a.Bytes);
            foreach (ModelAsset asset in assets)
            {
                if (prepared.Contains(asset.Path) || present(asset)) continue;
                space.DownloadBytes += MissingBytes(PathPolicy.ResolveUnder(models, asset.Path), asset.Bytes);
            }
            return space;
        }

        private void CheckSpace(string app, string staging, string models, List<ModelAsset> assets,
                                HashSet<string> prepared, CancellationToken token)
        {
            token.ThrowIfCancellationRequested();
            // If even a full replacement fits, the downloader can be the only one
            // hashing existing assets. Recheck only when existing files must be credited.
            var upper = CalculateModelSpace(models, modelCatalog, assets, prepared, a => false);
            try { CheckVolumes(app, staging, models, upper.Required, FreeBytes); }
            catch (IOException)
            {
                var actual = CalculateModelSpace(models, modelCatalog, assets, prepared,
                    a => Integrity.IsValidFile(PathPolicy.ResolveUnder(models, a.Path), a.Bytes, a.Sha256, token));
                CheckVolumes(app, staging, models, actual.Required, FreeBytes);
            }
        }

        private void VerifyOfflineModels(string modelsDir, List<ModelAsset> selected, InstallProgress status, CancellationToken token)
        {
            var checks = modelCatalog.PostInstall.Concat(selected.Where(a =>
                a.Path != BuffaloArchive && a.Path != HyperSwapPartB && a.Path != HyperSwapPartC)).ToList();
            long total = checks.Sum(a => a.Bytes);
            long verified = 0;
            Stopwatch clock = Stopwatch.StartNew();
            foreach (ModelAsset asset in checks)
            {
                string text = "Checking SHA-256 for " + asset.Path;
                status.Line(text);
                string path = PathPolicy.ResolveUnder(modelsDir, asset.Path);
                if (!Integrity.IsValidFile(path, asset.Bytes, asset.Sha256, token, delegate(long count)
                {
                    if (clock.ElapsedMilliseconds < 250) return;
                    status.Local((double)(verified + count) / total, text);
                    clock.Restart();
                })) throw new InvalidDataException("Offline SHA-256 check failed for " + asset.Path + ".");
                verified += asset.Bytes;
            }
            status.Local(1, "Offline checks passed.");
        }

        internal static async Task CleanupStagingAsync(string stagingDir, string uvExe, Dictionary<string, string> uvEnv,
                                                       Action<string> onLine, CancellationToken token)
        {
            try
            {
                if (File.Exists(uvExe))
                    await ProcessRunner.RunAsync(uvExe, new string[] { "cache", "clean" },
                        Path.GetTempPath(), uvEnv, PythonEnvironmentRemovals(), onLine, token, 120000).ConfigureAwait(false);
            }
            catch (OperationCanceledException) { throw; }
            catch (Exception error) { onLine("Cache cleanup warning. " + error.Message); }
            CleanupOwnedDirectory(stagingDir, onLine, token);
        }

        private static void CleanupOwnedDirectory(string stagingDir, Action<string> onLine, CancellationToken token)
        {
            token.ThrowIfCancellationRequested();
            try
            {
                string marker = Path.Combine(stagingDir, ".recast-bootstrapper-cache");
                if (!File.Exists(marker) || (File.GetAttributes(stagingDir) & FileAttributes.ReparsePoint) != 0)
                    throw new IOException("Setup cache ownership could not be confirmed.");
                // Remove the marker last so an interrupted cleanup remains retryable.
                foreach (string dir in Directory.GetDirectories(stagingDir))
                {
                    token.ThrowIfCancellationRequested();
                    Directory.Delete(dir, true);
                }
                foreach (string file in Directory.GetFiles(stagingDir))
                    if (!String.Equals(file, marker, StringComparison.OrdinalIgnoreCase)) File.Delete(file);
                File.Delete(marker);
                Directory.Delete(stagingDir);
            }
            catch (OperationCanceledException) { throw; }
            catch (Exception error) { onLine("Temporary files retained. " + error.Message); }
        }

        internal static void InstallPythonTree(string source, string destination, CancellationToken token)
        {
            string pending = destination + ".installing";
            string backup = destination + ".previous";
            token.ThrowIfCancellationRequested();
            if (!Directory.Exists(destination) && Directory.Exists(backup))
                Directory.Move(backup, destination);
            if (Directory.Exists(pending)) Directory.Delete(pending, true);
            CopyDirectoryRecursive(source, pending, token);
            token.ThrowIfCancellationRequested();
            bool movedOld = false;
            if (Directory.Exists(destination))
            {
                if (Directory.Exists(backup)) Directory.Delete(backup, true);
                Directory.Move(destination, backup);
                movedOld = true;
            }
            try
            {
                Directory.Move(pending, destination);
            }
            catch
            {
                if (movedOld && !Directory.Exists(destination) && Directory.Exists(backup))
                    Directory.Move(backup, destination);
                throw;
            }
            if (movedOld && Directory.Exists(backup))
            {
                try { Directory.Delete(backup, true); } catch { }
            }
        }

        private static void CopyDirectoryRecursive(string sourceDir, string destinationDir, CancellationToken token)
        {
            token.ThrowIfCancellationRequested();
            Directory.CreateDirectory(destinationDir);
            foreach (string file in Directory.GetFiles(sourceDir))
            {
                token.ThrowIfCancellationRequested();
                File.Copy(file, Path.Combine(destinationDir, Path.GetFileName(file)), true);
            }
            foreach (string dir in Directory.GetDirectories(sourceDir))
                CopyDirectoryRecursive(dir, Path.Combine(destinationDir, Path.GetFileName(dir)), token);
        }

        public static string FormatBytes(long bytes)
        {
            string[] units = new string[] { "B", "KiB", "MiB", "GiB", "TiB" };
            double value = Math.Max(0, bytes);
            int index = 0;
            while (value >= 1024 && index < units.Length - 1) { value /= 1024; index++; }
            return value.ToString(index == 0 ? "N0" : "N1", CultureInfo.InvariantCulture) + " " + units[index];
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
