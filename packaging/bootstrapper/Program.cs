using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Net;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Win32;

namespace RecastBootstrapper
{
    internal static class Program
    {
        private const string EmbeddedModelManifest = "RecastBootstrapper.model-assets.json";
        private const string EmbeddedRuntimeManifest = "RecastBootstrapper.runtime-assets.json";
        private const string EmbeddedAppVersion = "RecastBootstrapper.app-version.txt";
        private const string EmbeddedAppSetup = "RecastBootstrapper.Recast-App-Setup.exe";

        [STAThread]
        private static int Main(string[] args)
        {
            ServicePointManager.SecurityProtocol = (SecurityProtocolType)3072; // TLS 1.2 on .NET Framework 4.x
            if (args != null && args.Any(arg => String.Equals(arg, "--unattended", StringComparison.OrdinalIgnoreCase)))
                return RunUnattended(args);

            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new BootstrapperForm());
            return 0;
        }

        internal static string ReadEmbeddedText(string resourceName)
        {
            using (Stream input = typeof(Program).Assembly.GetManifestResourceStream(resourceName))
            {
                if (input == null) throw new InvalidDataException("Missing embedded resource: " + resourceName);
                using (StreamReader reader = new StreamReader(input, Encoding.UTF8)) return reader.ReadToEnd();
            }
        }

        internal static Stream OpenEmbeddedAppSetup()
        {
            return typeof(Program).Assembly.GetManifestResourceStream(EmbeddedAppSetup);
        }

        internal static long EmbeddedAppSetupBytes()
        {
            using (Stream input = OpenEmbeddedAppSetup())
                return input == null ? 0 : input.Length;
        }

        internal static string AppVersion()
        {
            return ReadEmbeddedText(EmbeddedAppVersion).Trim();
        }

        internal static ModelSelection LoadModelCatalog()
        {
            return ModelCatalog.Parse(ReadEmbeddedText(EmbeddedModelManifest));
        }

        internal static RuntimeManifest LoadRuntimeManifest()
        {
            return RuntimeCatalog.Parse(ReadEmbeddedText(EmbeddedRuntimeManifest));
        }

        private static int RunUnattended(string[] args)
        {
            string logPath = null;
            try
            {
                string version = AppVersion();
                RuntimeManifest runtime = LoadRuntimeManifest();
                ModelSelection models = LoadModelCatalog();

                string appDir = GetArg(args, "--app-dir")
                    ?? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Programs", "Recast");
                string tempDir = GetArg(args, "--temp-dir")
                    ?? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Recast", "SetupCache");
                string modelDir = GetArg(args, "--model-dir")
                    ?? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Recast", "data", "models");
                string optionalArg = GetArg(args, "--optional") ?? "";
                logPath = GetArg(args, "--log");
                bool noLaunch = args.Any(a => String.Equals(a, "--no-launch", StringComparison.OrdinalIgnoreCase));

                string[] optionalKeys = optionalArg
                    .Split(new char[] { ',' }, StringSplitOptions.RemoveEmptyEntries)
                    .Select(s => s.Trim())
                    .Where(s => !String.IsNullOrWhiteSpace(s))
                    .ToArray();

                Action<string> writeLog = delegate(string line)
                {
                    string stamped = "[" + DateTime.Now.ToString("HH:mm:ss") + "] " + line;
                    Console.WriteLine(stamped);
                    if (!String.IsNullOrWhiteSpace(logPath))
                    {
                        try
                        {
                            Directory.CreateDirectory(Path.GetDirectoryName(Path.GetFullPath(logPath)));
                            File.AppendAllText(logPath, stamped + Environment.NewLine, new UTF8Encoding(false));
                        }
                        catch { }
                    }
                };

                writeLog("Starting Recast v" + version + " online install (unattended)");
                OnlineInstallEngine engine = new OnlineInstallEngine(runtime, models, OpenEmbeddedAppSetup);
                InstallOptions options = new InstallOptions {
                    Version = version,
                    AppDir = appDir,
                    TempRoot = tempDir,
                    ModelsDir = modelDir,
                    OptionalModelKeys = optionalKeys
                };
                int lastPercent = -1;
                string lastMessage = null;
                IProgress<SetupStatus> progress = new Progress<SetupStatus>(delegate(SetupStatus status)
                {
                    if (status == null) return;
                    bool isDownloadTick = status.Message != null && status.Message.StartsWith("Downloading ", StringComparison.Ordinal);
                    if (isDownloadTick && status.Percent == lastPercent) return;
                    if (status.Message == lastMessage && status.Percent == lastPercent) return;
                    lastPercent = status.Percent;
                    lastMessage = status.Message;
                    writeLog(status.Percent + "% - " + status.Message);
                });
                engine.RunAsync(options, progress, CancellationToken.None).GetAwaiter().GetResult();
                writeLog("SUCCESS: Recast v" + version + " installed cleanly.");

                if (!noLaunch)
                {
                    string exe = Path.Combine(appDir, "Recast.exe");
                    if (File.Exists(exe)) Process.Start(new ProcessStartInfo(exe) { WorkingDirectory = appDir });
                }
                return 0;
            }
            catch (Exception error)
            {
                string message = "FAILED: " + error.GetBaseException().Message;
                Console.Error.WriteLine(message);
                if (!String.IsNullOrWhiteSpace(logPath))
                {
                    try { File.AppendAllText(logPath, message + Environment.NewLine, new UTF8Encoding(false)); } catch { }
                }
                return 1;
            }
        }

        private static string GetArg(string[] args, string prefix)
        {
            string key = prefix + "=";
            foreach (string arg in args)
            {
                if (arg.StartsWith(key, StringComparison.OrdinalIgnoreCase))
                    return arg.Substring(key.Length);
            }
            return null;
        }
    }

    internal sealed class BootstrapperForm : Form
    {
        private readonly string appVersion;
        private readonly long embeddedAppBytes;
        private readonly RuntimeManifest runtimeManifest;
        private readonly ModelSelection modelCatalog;
        private readonly RadioButton recommendedRadio;
        private readonly RadioButton customRadio;
        private readonly FlowLayoutPanel customChoices;
        private readonly Dictionary<string, CheckBox> optionalChecks;
        private readonly TextBox installPathBox;
        private readonly TextBox tempPathBox;
        private readonly TextBox modelPathBox;
        private readonly Label sizeSummary;
        private readonly Label progressStatus;
        private readonly ProgressBar progressBar;
        private readonly Button installButton;
        private readonly Button cancelButton;
        private readonly CheckBox launchAfterInstall;

        private CancellationTokenSource cancellation;
        private bool busy;

        public BootstrapperForm()
        {
            appVersion = Program.AppVersion();
            embeddedAppBytes = Program.EmbeddedAppSetupBytes();
            runtimeManifest = Program.LoadRuntimeManifest();
            modelCatalog = Program.LoadModelCatalog();
            optionalChecks = new Dictionary<string, CheckBox>(StringComparer.Ordinal);

            Text = "Recast v" + appVersion + " Setup";
            Icon = LoadIcon();
            StartPosition = FormStartPosition.CenterScreen;
            MinimumSize = new Size(760, 640);
            ClientSize = new Size(780, 680);
            Font = new Font("Segoe UI", 9F, FontStyle.Regular, GraphicsUnit.Point);
            BackColor = Color.FromArgb(246, 247, 249);

            TableLayoutPanel shell = new TableLayoutPanel {
                Dock = DockStyle.Fill, Padding = new Padding(18), ColumnCount = 1, RowCount = 2,
                BackColor = BackColor
            };
            shell.RowStyles.Add(new RowStyle(SizeType.Percent, 100F));
            shell.RowStyles.Add(new RowStyle(SizeType.Absolute, 62F));
            Controls.Add(shell);

            FlowLayoutPanel content = new FlowLayoutPanel {
                Dock = DockStyle.Fill, FlowDirection = FlowDirection.TopDown,
                WrapContents = false, AutoScroll = true, BackColor = BackColor,
                Padding = new Padding(0, 0, 14, 6)
            };
            shell.Controls.Add(content, 0, 0);

            Label title = new Label {
                Text = "Install Recast v" + appVersion, AutoSize = true,
                Font = new Font("Segoe UI Semibold", 21F, FontStyle.Bold), ForeColor = Color.FromArgb(22, 28, 38),
                Margin = new Padding(0, 0, 0, 2)
            };
            content.Controls.Add(title);

            Label description = new Label {
                Text = "Installs Recast and downloads the required AI runtime (Python " + runtimeManifest.PythonVersion
                    + ", PyTorch CUDA, ONNX Runtime GPU, TensorRT RTX, FFmpeg) plus your chosen models directly from official sources. No account or login required.",
                AutoSize = false, Width = 700, Height = 44, ForeColor = Color.FromArgb(70, 78, 90),
                Margin = new Padding(0, 0, 0, 10)
            };
            content.Controls.Add(description);

            GroupBox modelGroup = NewGroup("Model setup", 700, 270);
            recommendedRadio = new RadioButton {
                Text = "Recommended — default Recast models, ready for offline use",
                Location = new Point(14, 24), Size = new Size(660, 24), Checked = true
            };
            customRadio = new RadioButton {
                Text = "Custom — install the recommended models plus selected optional models",
                Location = new Point(14, 52), Size = new Size(660, 24)
            };
            recommendedRadio.CheckedChanged += delegate { RefreshModelChoices(); };
            customRadio.CheckedChanged += delegate { RefreshModelChoices(); };
            modelGroup.Controls.Add(recommendedRadio);
            modelGroup.Controls.Add(customRadio);

            customChoices = new FlowLayoutPanel {
                Location = new Point(14, 80), Size = new Size(660, 150),
                FlowDirection = FlowDirection.TopDown, WrapContents = false, AutoScroll = true,
                BorderStyle = BorderStyle.FixedSingle, BackColor = Color.White, Visible = false
            };
            AddOptionalChoice("swappers/inswapper", "InSwapper");
            AddOptionalChoice("swappers/alphaface", "AlphaFace");
            AddOptionalChoice("enhancers/gpen", "GPEN 512");
            AddOptionalChoice("enhancers/gfpgan", "GFPGAN");
            AddOptionalChoice("enhancers/codeformer", "CodeFormer");
            AddOptionalChoice("enhancers/restoreformer", "RestoreFormer++");
            AddOptionalChoice("enhancers/dmdnet", "DMDNet");
            AddOptionalChoice("masks/clip", "CLIP text mask (includes its base model)");
            modelGroup.Controls.Add(customChoices);

            Label modelNote = new Label {
                Text = "HyperSwap is included with Recommended. Models you skip remain available inside Recast whenever you are online.",
                Location = new Point(14, 235), Size = new Size(665, 25), ForeColor = Color.FromArgb(83, 91, 103)
            };
            modelGroup.Controls.Add(modelNote);
            content.Controls.Add(modelGroup);

            GroupBox pathGroup = NewGroup("Choose folders", 700, 205);
            AddPathRow(pathGroup, "Application folder", installPathBox = NewPathBox(
                LoadExistingInstallPath(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Programs", "Recast"))), 23);
            AddPathRow(pathGroup, "Temporary downloads", tempPathBox = NewPathBox(
                Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Recast", "SetupCache")), 77);
            AddPathRow(pathGroup, "Model folder (kept for offline use)", modelPathBox = NewPathBox(
                LoadSavedModelPath(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Recast", "data", "models"))), 131);
            content.Controls.Add(pathGroup);

            sizeSummary = new Label {
                AutoSize = false, Width = 700, Height = 46, ForeColor = Color.FromArgb(70, 78, 90),
                Margin = new Padding(0, 4, 0, 4)
            };
            content.Controls.Add(sizeSummary);

            progressStatus = new Label {
                Text = "Ready to install Recast v" + appVersion + ".", AutoSize = false, Width = 700, Height = 22,
                ForeColor = Color.FromArgb(58, 67, 79), Margin = new Padding(0, 2, 0, 0)
            };
            content.Controls.Add(progressStatus);

            progressBar = new ProgressBar { Width = 700, Height = 17, Minimum = 0, Maximum = 1000, Value = 0, Style = ProgressBarStyle.Continuous };
            content.Controls.Add(progressBar);

            launchAfterInstall = new CheckBox { Text = "Open Recast when setup is complete", Checked = true, AutoSize = true, Margin = new Padding(0, 8, 0, 2) };
            content.Controls.Add(launchAfterInstall);

            FlowLayoutPanel footer = new FlowLayoutPanel {
                Dock = DockStyle.Fill, FlowDirection = FlowDirection.RightToLeft,
                WrapContents = false, Padding = new Padding(0, 12, 0, 0), BackColor = BackColor
            };
            shell.Controls.Add(footer, 0, 1);

            installButton = new Button { Text = "Download and install", Size = new Size(165, 34), Enabled = true };
            installButton.Click += async delegate { await InstallAsync(); };
            cancelButton = new Button { Text = "Cancel", Size = new Size(100, 34), Visible = false, Margin = new Padding(8, 0, 0, 0) };
            cancelButton.Click += delegate { if (cancellation != null) cancellation.Cancel(); };
            Button closeButton = new Button { Text = "Close", Size = new Size(90, 34) };
            closeButton.Click += delegate { Close(); };
            footer.Controls.Add(installButton);
            footer.Controls.Add(cancelButton);
            footer.Controls.Add(closeButton);

            RefreshModelChoices();
            FormClosing += OnFormClosing;
        }

        private void AddOptionalChoice(string key, string label)
        {
            List<string> files;
            if (!modelCatalog.Optional.TryGetValue(key, out files))
                throw new InvalidDataException("The installer model manifest is missing " + key + ".");
            CheckBox check = new CheckBox {
                Text = label + "  ·  " + OnlineInstallEngine.FormatBytes(files.Sum(file => modelCatalog.Assets[file].Bytes)),
                AutoSize = true, Margin = new Padding(7, 5, 3, 3)
            };
            check.CheckedChanged += delegate { RefreshEstimate(); };
            optionalChecks.Add(key, check);
            customChoices.Controls.Add(check);
        }

        private static GroupBox NewGroup(string title, int width, int height)
        {
            return new GroupBox {
                Text = title, Width = width, Height = height, Padding = new Padding(8),
                ForeColor = Color.FromArgb(31, 39, 51), BackColor = Color.FromArgb(250, 251, 252),
                Margin = new Padding(0, 0, 0, 7)
            };
        }

        private static TextBox NewPathBox(string value)
        {
            return new TextBox { Text = value, ReadOnly = true, Location = new Point(190, 0), Size = new Size(420, 26), Anchor = AnchorStyles.Left | AnchorStyles.Right | AnchorStyles.Top };
        }

        private void AddPathRow(GroupBox group, string label, TextBox box, int top)
        {
            Label caption = new Label { Text = label, Location = new Point(14, top + 4), Size = new Size(170, 22), ForeColor = ForeColor };
            box.Location = new Point(190, top);
            box.Size = new Size(420, 26);
            Button browse = new Button { Text = "Browse...", Location = new Point(617, top - 1), Size = new Size(70, 29) };
            browse.Click += delegate
            {
                using (FolderBrowserDialog dialog = new FolderBrowserDialog())
                {
                    dialog.Description = "Choose the " + label.ToLowerInvariant() + ".";
                    dialog.ShowNewFolderButton = true;
                    dialog.SelectedPath = box.Text;
                    if (dialog.ShowDialog(this) == DialogResult.OK) box.Text = dialog.SelectedPath;
                }
                RefreshEstimate();
            };
            group.Controls.Add(caption);
            group.Controls.Add(box);
            group.Controls.Add(browse);
        }

        private void RefreshModelChoices()
        {
            if (customChoices == null) return;
            customChoices.Visible = customRadio != null && customRadio.Checked;
            RefreshEstimate();
        }

        private string[] SelectedOptionalKeys()
        {
            if (!customRadio.Checked) return new string[0];
            return optionalChecks.Where(pair => pair.Value.Checked).Select(pair => pair.Key).ToArray();
        }

        private void RefreshEstimate()
        {
            if (sizeSummary == null) return;
            List<ModelAsset> selected;
            try { selected = modelCatalog.Select(SelectedOptionalKeys()); }
            catch { return; }
            long modelBytes = selected.Sum(asset => asset.Bytes);
            sizeSummary.Text = "Included app: " + OnlineInstallEngine.FormatBytes(embeddedAppBytes)
                + "   ·   AI runtime download: about " + OnlineInstallEngine.FormatBytes(runtimeManifest.EstimatedRuntimeBytes)
                + "   ·   selected models: about " + OnlineInstallEngine.FormatBytes(modelBytes)
                + Environment.NewLine + "Allow at least 12 GiB free on the application drive for Python, PyTorch CUDA, ONNX, TensorRT, and FFmpeg.";
        }

        private async Task InstallAsync()
        {
            if (busy) return;
            string appDir = Path.GetFullPath(installPathBox.Text.Trim());
            string tempRoot = Path.GetFullPath(tempPathBox.Text.Trim());
            string modelsDir = Path.GetFullPath(modelPathBox.Text.Trim());
            string stagingDir = Path.Combine(tempRoot, "RecastOnlineSetup-v" + appVersion);
            if (!ValidateDirectories(appDir, tempRoot, modelsDir, stagingDir)) return;

            List<ModelAsset> selectedModels = modelCatalog.Select(SelectedOptionalKeys());
            long modelNeeded = selectedModels
                .Where(asset => !Integrity.IsValidFile(PathPolicy.ResolveUnder(modelsDir, asset.Path), asset.Bytes, asset.Sha256))
                .Sum(asset => asset.Bytes);

            if (!HasSpace("temporary download folder", tempRoot, OnlineInstallEngine.MinimumTempFreeBytes)) return;
            if (!HasSpace("model folder", modelsDir, modelNeeded + OnlineInstallEngine.HyperSwapOutputBytes + 64L * 1024 * 1024)) return;
            if (!HasSpace("application folder", appDir, OnlineInstallEngine.MinimumAppFreeBytes)) return;
            if (!PrepareStaging(stagingDir)) return;

            cancellation = new CancellationTokenSource();
            SetBusy(true);
            progressBar.Value = 0;
            progressStatus.Text = "Preparing installation...";

            try
            {
                OnlineInstallEngine engine = new OnlineInstallEngine(runtimeManifest, modelCatalog, Program.OpenEmbeddedAppSetup);
                InstallOptions options = new InstallOptions {
                    Version = appVersion,
                    AppDir = appDir,
                    TempRoot = tempRoot,
                    ModelsDir = modelsDir,
                    OptionalModelKeys = SelectedOptionalKeys()
                };
                IProgress<SetupStatus> progress = new Progress<SetupStatus>(UpdateProgress);
                await engine.RunAsync(options, progress, cancellation.Token);

                progressBar.Value = 1000;
                progressStatus.Text = "Recast v" + appVersion + " is installed. Temporary setup files were cleaned up.";
                MessageBox.Show(this,
                    "Recast v" + appVersion + " is installed with its AI runtime and selected models. Offline startup check passed.",
                    "Recast setup complete", MessageBoxButtons.OK, MessageBoxIcon.Information);
                if (launchAfterInstall.Checked)
                {
                    string executable = Path.Combine(appDir, "Recast.exe");
                    if (File.Exists(executable)) Process.Start(new ProcessStartInfo(executable) { WorkingDirectory = appDir });
                }
            }
            catch (OperationCanceledException)
            {
                progressStatus.Text = "Setup cancelled. Verified downloads are kept for retry.";
                MessageBox.Show(this, "Setup cancelled. Run setup again to continue; completed verified downloads will be reused.",
                    "Recast setup", MessageBoxButtons.OK, MessageBoxIcon.Information);
            }
            catch (Exception error)
            {
                string detail = SafeMessage(error);
                progressStatus.Text = "Setup stopped: " + (detail.Length > 115 ? detail.Substring(0, 115) : detail);
                MessageBox.Show(this, detail + Environment.NewLine + Environment.NewLine
                    + "Completed verified downloads remain in the temporary and model folders for retry.",
                    "Recast setup could not finish", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
            finally
            {
                if (cancellation != null) cancellation.Dispose();
                cancellation = null;
                SetBusy(false);
            }
        }

        private bool ValidateDirectories(string appDir, string tempRoot, string modelsDir, string stagingDir)
        {
            if (String.IsNullOrWhiteSpace(appDir) || String.IsNullOrWhiteSpace(tempRoot) || String.IsNullOrWhiteSpace(modelsDir))
            {
                MessageBox.Show(this, "Choose all three folders before installing.", "Choose folders", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return false;
            }
            if (IsSameOrBelow(modelsDir, appDir) || IsSameOrBelow(appDir, modelsDir))
            {
                MessageBox.Show(this, "Keep the model folder separate from the application folder so models stay in place during upgrades or removal.",
                    "Choose separate folders", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return false;
            }
            if (IsSameOrBelow(stagingDir, appDir) || IsSameOrBelow(stagingDir, modelsDir))
            {
                MessageBox.Show(this, "Choose a temporary downloads folder outside the application and model folders.",
                    "Choose a separate temporary folder", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return false;
            }
            try
            {
                Directory.CreateDirectory(appDir);
                Directory.CreateDirectory(tempRoot);
                Directory.CreateDirectory(modelsDir);
                ProbeWritable(appDir);
                ProbeWritable(tempRoot);
                ProbeWritable(modelsDir);
                return true;
            }
            catch (Exception error)
            {
                MessageBox.Show(this, "One of the chosen folders cannot be written to: " + SafeMessage(error),
                    "Choose writable folders", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return false;
            }
        }

        private bool PrepareStaging(string directory)
        {
            try
            {
                if (Directory.Exists(directory))
                {
                    string marker = Path.Combine(directory, ".recast-bootstrapper-cache");
                    if (!File.Exists(marker) && Directory.GetFileSystemEntries(directory).Length > 0)
                    {
                        MessageBox.Show(this, "The temporary version folder already contains files not created by Recast Setup. Choose another temporary folder.",
                            "Temporary folder is in use", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                        return false;
                    }
                }
                Directory.CreateDirectory(directory);
                string markerPath = Path.Combine(directory, ".recast-bootstrapper-cache");
                if (!File.Exists(markerPath)) File.WriteAllText(markerPath, "Recast online setup cache\r\n", Encoding.ASCII);
                return true;
            }
            catch (Exception error)
            {
                MessageBox.Show(this, "Could not prepare the temporary downloads folder: " + SafeMessage(error),
                    "Setup cannot use that folder", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return false;
            }
        }

        private static void ProbeWritable(string directory)
        {
            string probe = Path.Combine(directory, ".recast-write-check-" + Guid.NewGuid().ToString("N"));
            using (FileStream output = new FileStream(probe, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                output.WriteByte(1);
            File.Delete(probe);
        }

        private bool HasSpace(string label, string path, long needed)
        {
            try
            {
                DriveInfo drive = new DriveInfo(Path.GetPathRoot(Path.GetFullPath(path)));
                long free = drive.AvailableFreeSpace;
                if (free >= needed) return true;
                MessageBox.Show(this, "The " + label + " needs about " + OnlineInstallEngine.FormatBytes(needed)
                    + " free; this drive has " + OnlineInstallEngine.FormatBytes(free) + ". Choose another folder or free up space.",
                    "Not enough free space", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return false;
            }
            catch (Exception error)
            {
                MessageBox.Show(this, "Could not check free space for the " + label + ": " + SafeMessage(error),
                    "Could not check storage", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return false;
            }
        }

        private void UpdateProgress(SetupStatus update)
        {
            if (update == null || IsDisposed) return;
            progressBar.Value = Math.Max(0, Math.Min(1000, update.Percent * 10));
            if (!String.IsNullOrWhiteSpace(update.Message))
                progressStatus.Text = update.Message;
        }

        private void SetBusy(bool value)
        {
            busy = value;
            installButton.Enabled = !value;
            cancelButton.Visible = value;
            cancelButton.Enabled = value;
            recommendedRadio.Enabled = !value;
            customRadio.Enabled = !value;
            foreach (CheckBox check in optionalChecks.Values) check.Enabled = !value;
            installPathBox.Enabled = !value;
            tempPathBox.Enabled = !value;
            modelPathBox.Enabled = !value;
            Cursor = value ? Cursors.WaitCursor : Cursors.Default;
        }

        private void OnFormClosing(object sender, FormClosingEventArgs e)
        {
            if (!busy) return;
            if (cancellation != null)
            {
                if (MessageBox.Show(this, "Cancel the Recast installation and close setup?", "Cancel Recast setup",
                    MessageBoxButtons.YesNo, MessageBoxIcon.Question) != DialogResult.Yes)
                {
                    e.Cancel = true;
                    return;
                }
                cancellation.Cancel();
                e.Cancel = true;
            }
        }

        private static string LoadSavedModelPath(string fallback)
        {
            string dataDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Recast", "data");
            string settings = Path.Combine(dataDir, "models.path");
            try
            {
                if (!File.Exists(settings)) return fallback;
                string saved = File.ReadAllText(settings, Encoding.UTF8).Trim();
                return Path.IsPathRooted(saved) ? Path.GetFullPath(saved) : fallback;
            }
            catch { return fallback; }
        }

        private static string LoadExistingInstallPath(string fallback)
        {
            const string uninstallKey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\{B4F43AE6-7FD5-4F59-8CA8-1D91DFF19B7E}_is1";
            RegistryKey[] roots = new RegistryKey[] { Registry.CurrentUser, Registry.LocalMachine };
            foreach (RegistryKey root in roots)
            {
                try
                {
                    using (RegistryKey key = root.OpenSubKey(uninstallKey, false))
                    {
                        string location = key == null ? null : key.GetValue("InstallLocation") as string;
                        if (!String.IsNullOrWhiteSpace(location) && Path.IsPathRooted(location)
                            && File.Exists(Path.Combine(location, "Recast.exe")))
                            return Path.GetFullPath(location);
                    }
                }
                catch { }
            }
            return fallback;
        }

        private static Icon LoadIcon()
        {
            string iconPath = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "recast-bootstrapper.ico");
            try { return File.Exists(iconPath) ? new Icon(iconPath) : SystemIcons.Application; }
            catch { return SystemIcons.Application; }
        }

        private static bool IsSameOrBelow(string candidate, string root)
        {
            string fullCandidate = Path.GetFullPath(candidate).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            string fullRoot = Path.GetFullPath(root).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            return String.Equals(fullCandidate, fullRoot, StringComparison.OrdinalIgnoreCase)
                || fullCandidate.StartsWith(fullRoot + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase);
        }

        private static string SafeMessage(Exception error)
        {
            if (error == null) return "An unknown error occurred.";
            string message = error.GetBaseException().Message;
            return String.IsNullOrWhiteSpace(message) ? "An unknown error occurred." : message;
        }
    }
}
